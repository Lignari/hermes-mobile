"""C3 foreground delivery. No native attach, poller, history or provider dispatch.

The P1 buffer is the ONLY candidate/qualification/tombstone storage. A waiter is
one Event per visible device; it carries no queued frame copies. HTTP recovery is
client-driven: its forwarded remaining deadline is never renewed by this module.
"""
import asyncio
from contextlib import suppress
import json
import re
import secrets

from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect
from .hermes_adapter import BackendUnavailable
from .signal_contract import MAX_BYTES, encode_hint, parse_subscribe, reference

PROTOCOL = 'hermes-mobile-events.v1'
VIEW_HINT_HEADER = 'x-hermes-mobile-view-hints'


def failure(status, code):
    return HTTPException(status, {'code': code})


def default_timeout_for_request(request, *, fallback_s: float = 20.0) -> float:
    """Route-aware server deadline so roaming uploads, compression, controls, and media downloads aren't clipped at 15s."""
    path = getattr(getattr(request, 'url', None), 'path', '') or ''
    method = (getattr(request, 'method', '') or 'GET').upper()
    if (
        path == '/mobile/v1/uploads'
        or path in ('/mobile/v1/app-update/apk', '/mobile/v1/bootstrap-apk')
        or path.startswith('/mobile/v1/reply-media/')
        or path.startswith('/mobile/v1/artifacts/')
        or (method == 'POST' and '/voice/' in path and not path.endswith('/review'))
    ):
        return 120.0
    if (
        path.endswith(('/submissions', '/compact', '/compress', '/controls', '/operations'))
        or '/speech/' in path
    ):
        return 60.0
    return fallback_s


def read_deadline(request, *, required=False, default_timeout_s: float | None = None):
    """Start before body/auth/mutex, keep the smaller original deadline."""
    old = getattr(request.state, 'mobile_read_deadline', None)
    if old is not None:
        return old
    values = request.headers.getlist('x-hermes-mobile-read-budget-ms')
    if not values and not required:
        timeout_s = default_timeout_for_request(request) if default_timeout_s is None else float(default_timeout_s)
        request.state.mobile_read_deadline = asyncio.get_running_loop().time() + timeout_s
        return request.state.mobile_read_deadline
    value = values[0] if values else '4900'
    max_ms = 4900 if required else 30000
    pattern = r'[0-9]{1,4}' if required else r'[0-9]{1,5}'
    if (len(values) > 1 or re.fullmatch(pattern, value) is None
            or not 1 <= int(value) <= max_ms):
        raise failure(422, 'SIGNALS_REF_INVALID')
    request.state.mobile_read_deadline = asyncio.get_running_loop().time() + int(value) / 1000
    return request.state.mobile_read_deadline


async def bounded(call, deadline, current):
    current()
    try:
        async with asyncio.timeout_at(deadline):
            return await call()
    finally:
        # Exceptions and CancelledError do not turn a revoked grant into 503/data.
        current()


class SignalUnwatchNotDispatched(BackendUnavailable):
    """Local busy proof only; never used for an uncertain dispatched unwatch."""
    def __init__(self, pending):
        super().__init__('signal cleanup waiting for local pending RPC')
        self.pending = pending


class MobileDelivery:
    def __init__(self, store, backend, initialize, fence, invoke):
        self.store, self.backend = store, backend
        self.initialize, self.fence, self.invoke = initialize, fence, invoke
        self.visible = {}
        self.retirements = {}
        self._closed = False
        setter = getattr(backend, 'set_signal_consumer', None)
        if callable(setter):
            setter(self.wake)

    @property
    def available(self):
        return bool(getattr(self.backend, 'signals_available', False))

    def retire(self, scope):
        if self._closed:
            return None  # lifespan closes the transport before stopping this service
        ref = scope['ref']
        if ref not in self.retirements:
            async def cleanup():
                try:
                    while True:
                        try:
                            await self.backend.signals_unwatch(ref, scope['sid'], buffers=scope['buffers'])
                            return
                        except SignalUnwatchNotDispatched as deferred:
                            # No dispatch occurred. Wait for its owner; never cancel
                            # the shared future or retry an UNKNOWN remote operation.
                            with suppress(Exception):
                                await asyncio.shield(deferred.pending)
                            await asyncio.sleep(0)
                except Exception:
                    pass  # P1 owns post-dispatch retirement; no uncertain replay
                finally:
                    self.retirements.pop(ref, None)
            self.retirements[ref] = asyncio.create_task(cleanup())
        return self.retirements[ref]

    async def close(self):
        """Called only after backend.close has retired the transport generation."""
        self._closed = True
        tasks = tuple(self.retirements.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.retirements.clear()

    def wake(self):
        # Called only after accepted P1 frames or transport cleanup. No new SDK
        # listener, tasks per event, timer, or response/_pending interaction.
        for scope in self.visible.values():
            scope['wake'].set()

    def entries(self, scope):
        state = scope['buffers'].scopes.get(scope['ref'])
        if state is None:
            raise failure(403, 'SIGNALS_SCOPE_CHANGED')
        return state

    def eligible(self, submission, scope):
        with self.store.lock:
            row = self.store.db.execute('SELECT session,result FROM receipts WHERE profile=? AND id=? AND device=?',
                (scope['binding'][0], submission, scope['device'])).fetchone()
        if row is None:
            raise failure(404, 'SIGNALS_REF_UNAVAILABLE')
        cached = json.loads(row['result'])
        if type(cached.get('signals_version')) is not int or cached['signals_version'] != 1:
            raise failure(404, 'SIGNALS_REF_UNAVAILABLE')
        if tuple(cached.get('owner_binding') or ()) != scope['binding']:
            raise failure(409, 'SIGNALS_OWNER_CHANGED')
        if row['session'] != scope['sid']:
            raise failure(409, 'SIGNALS_CORRELATION')
        return cached

    def require_scope(self, request, device, sid):
        versions = request.headers.getlist('x-hermes-mobile-signals')
        refs = request.headers.getlist('x-hermes-mobile-signal-scope')
        if not versions and not refs:
            return None
        if not self.available:
            raise HTTPException(503, {'code':'SIGNALS_UNAVAILABLE','upstream_attempted':False})
        scope = self.visible.get(device)
        if (versions != ['1'] or len(refs) != 1 or not reference(refs[0])
                or scope is None or scope['ref'] != refs[0] or not scope['subscribed']
                or scope['sid'] != sid or self.entries(scope)['halted']):
            raise HTTPException(409, {'code':'SIGNALS_SCOPE','upstream_attempted':False})
        scope['current']()
        return scope

    def qualify(self, scope, submission, *, pending=False):
        if scope is None:
            return
        scope['current']()
        state = self.entries(scope)
        key = ('submission', submission, None)
        if key in state['entries']:
            return
        count = sum(k[0] == 'submission' for k in state['entries'])
        if count >= 4 or len(state['entries']) >= 31 or scope['buffers'].count >= 128:
            self.halt(scope)
            raise HTTPException(409, {'code':'SIGNALS_SCOPE','upstream_attempted':False})
        # These entries share P1's physical 31+1/128 accounting. Never a second
        # side map of admissions/candidates. P1 semantic and transport keys stay intact.
        state['entries'][key] = [None, {'submission_id':submission,'pending':pending}, True]

    def finished(self, scope, submission):
        if scope is None or self.visible.get(scope['device']) is not scope:
            return
        state = scope['buffers'].scopes.get(scope['ref'])
        item = state and state['entries'].get(('submission',submission,None))
        if item:
            item[1]['pending'] = False
        scope['wake'].set()

    def terminal(self, device, submission):
        scope = self.visible.get(device)
        if scope is not None:
            state = scope['buffers'].scopes.get(scope['ref'])
            if state is not None:
                state['entries'].pop(('submission',submission,None),None)

    def halt(self, scope):
        state = self.entries(scope)
        state['entries'].clear()
        state['halted'] = True
        state['control'] = {'event':'resync_required'}
        scope['wake'].set()

    def authorize_reference(self, device, ref):
        scope = self.visible.get(device)
        if scope is None:
            raise failure(404, 'SIGNALS_REF_UNAVAILABLE')
        scope['current']()
        state = self.entries(scope)
        if state['halted'] or not any(v[1].get('_mobile_ref') == ref for v in state['entries'].values()):
            raise failure(404, 'SIGNALS_REF_UNAVAILABLE')
        return scope['current']

    async def send(self, ws, scope, kind, ref):
        current = scope['current']
        # ASGI backpressure is bounded too. A stalled send is not silent success.
        try:
            await bounded(lambda: ws.send_text(encode_hint(kind,ref)),
                          asyncio.get_running_loop().time()+4.9, current)
        except (HTTPException,PermissionError,WebSocketDisconnect):
            raise
        except Exception:
            raise failure(1013,'BACKPRESSURE') from None

    async def flush(self, ws, scope):
        current = scope['current']; current()
        state = self.entries(scope)
        if state['control'] is not None and not state['control_sent']:
            state['control_sent'] = True
            await self.send(ws,scope,'resync_required',scope['ref'])
            return
        if state['halted']:
            return
        stored_view_due = state['view_dirty']
        state['view_dirty'] = False
        view_sent = False
        # Only keys are copied, bounded by the SAME physical buffer. Frames stay
        # in their original slot. A pre-ACK frame is never assigned by timing/SID.
        for key in list(state['entries']):
            current()
            item = state['entries'].get(key)
            if item is None or item[2] or key[0] != 'message.complete':
                continue
            frame = item[1]
            qualifications = [v[1] for k,v in state['entries'].items() if k[0] == 'submission']
            match = None
            for q in qualifications:
                cached = self.eligible(q['submission_id'],scope)
                if cached.get('admission_id') == frame['admission_id']:
                    if any(cached.get(k) is not None and cached[k] != frame[k]
                           for k in ('execution_generation','authority_epoch')):
                        self.halt(scope); return
                    match = q['submission_id']; break
            if match is None:
                if not any(q['pending'] for q in qualifications):
                    # Keep bounded dedupe keys, not orphan candidate data after POST.
                    item[1] = {}; item[2] = True
                    if scope.get('view_hints') and scope['subscribed']:
                        # Scope-only invalidation, not a receipt or a commit witness.
                        # Never consume a candidate while its ACK can still match.
                        await self.send(ws, scope, 'view.changed', scope['ref'])
                        view_sent = True
                continue
            from .notifications import request_reference
            ref = request_reference(scope['binding'][0],scope['sid'],'admission:'+frame['admission_id'],
                frame['execution_generation'],binding=scope['binding'],device=scope['device'])
            current()
            self.store.push_reference(ref,scope['sid'],frame['execution_generation'],binding=scope['binding'],
                admission_id=frame['admission_id'],device=scope['device'],submission_id=match)
            current()
            item[1]['_mobile_ref'] = ref
            item[2] = True  # at-most-once; exceptions never cause replay of send
            await self.send(ws,scope,'admission.changed',ref)

        # A stored-view tick is not an ACK. Keep it pending until local pre-ACK
        # work has an outcome, just like the completion-only path above.
        if stored_view_due and not view_sent and not state['halted']:
            if any(key[0] == 'submission' and item[1]['pending']
                   for key, item in state['entries'].items()):
                state['view_dirty'] = True
            elif scope['view_hints'] and scope['subscribed']:
                await self.send(ws, scope, 'view.changed', scope['ref'])

    async def endpoint(self, ws):
        scope = None; accepted = False; receiving = waking = None
        current = lambda: None
        code = 4403
        try:
            deadline = read_deadline(ws,required=True)
            if (ws.url.scheme != 'wss' or ws.scope.get('query_string')
                    or ws.scope.get('subprotocols') != [PROTOCOL]
                    or len(ws.headers.getlist('authorization')) != 1):
                raise failure(403,'SIGNALS_SCOPE_CHANGED')
            device = self.initialize(ws, strict=True)
            current, _ = self.fence(ws,device)
            current()
            if not self.available:
                raise failure(503,'SIGNALS_UNAVAILABLE')
            previous = self.visible.get(device)
            if previous is not None:
                try:
                    previous['current']()
                except PermissionError:
                    # An expired or rotated bearer has no live delivery authority. Let
                    # its watcher retire before admitting the new credential.
                    previous['wake'].set()
                    await bounded(previous['retired'].wait, deadline, current)
            # An undischarged P1 unwatch refusal is not permission to replace its
            # scope. Remain unavailable without retries or altering the pending RPC.
            if device not in self.visible and any(s['device'] == device
                    for s in self.backend.signal_buffers.scopes.values()):
                raise failure(503,'SIGNALS_UNAVAILABLE')
            # Non-awaiting reservation stops simultaneous upgrades for this device.
            if device in self.visible:
                await bounded(lambda: ws.accept(subprotocol=PROTOCOL),deadline,current)
                accepted=True; code=4409
                return
            pending = sum(s['ref'] not in s['buffers'].scopes for s in self.visible.values())
            if self.backend.signal_buffers.count + pending >= 128:
                raise failure(1013,'BACKPRESSURE')
            view_hints = ws.headers.getlist(VIEW_HINT_HEADER) == ['1']
            scope = dict(ref=secrets.token_hex(32),device=device,sid=None,subscribed=False,view_hints=view_hints,
                binding=(self.store.profile,*self.backend._expected_runtime),
                buffers=self.backend.signal_buffers, wake=asyncio.Event(), retired=asyncio.Event())
            base = current
            def current():
                base()
                if self.visible.get(device) is not scope or self.backend.signal_buffers is not scope['buffers']:
                    raise failure(403,'SIGNALS_SCOPE_CHANGED')
            scope['current']=current
            self.visible[device]=scope
            # Old bridges omit the echo; both generations retain the exact v1 subscribe.
            headers = [(VIEW_HINT_HEADER.encode('ascii'), b'1')] if view_hints else []
            await bounded(lambda: ws.accept(subprotocol=PROTOCOL, headers=headers),deadline,current)
            accepted=True
            async def receive():
                try:
                    message=await ws.receive()
                    if message['type']=='websocket.disconnect':raise WebSocketDisconnect(message.get('code',1000))
                    if message.get('bytes') is not None:raise failure(1003,'BINARY')
                    raw=message.get('text','')
                    if len(raw.encode('utf-8'))>MAX_BYTES:raise failure(1009,'FRAME_SIZE')
                    return raw
                finally:current()
            raw=await bounded(receive,deadline,current)
            try:sub=parse_subscribe(raw)
            except ValueError:raise failure(4400,'SCHEMA') from None
            scope['sid']=sub['session_id']
            for submission in sub['submission_ids']:self.eligible(submission,scope)
            acl=await bounded(lambda:self.invoke('exact_session_access',ws,device,current,scope['sid']),deadline,current)
            if acl.get('session_id')!=scope['sid']:raise failure(403,'SIGNALS_SCOPE_CHANGED')
            view_options = {'view_hints': True} if view_hints and scope['buffers'].stored_view else {}
            await bounded(lambda:self.backend.signals_watch(scope['ref'],scope['sid'],device=device,
                owner=scope['binding'][1:],authorize=current,**view_options),deadline,current)
            for submission in sub['submission_ids']:self.qualify(scope,submission)
            scope['subscribed']=True
            await bounded(lambda:ws.send_text(encode_hint('subscribed',scope['ref'])),deadline,current)
            receiving=asyncio.create_task(receive())
            while True:
                scope['wake'].clear()
                await self.flush(ws,scope)
                waking=asyncio.create_task(scope['wake'].wait())
                try:
                    done, _ = await asyncio.wait((receiving, waking), timeout=1, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    current()  # Also detects PC administration through another Store process.
                if not done:
                    waking.cancel()
                    with suppress(asyncio.CancelledError):
                        await waking
                    waking = None
                    continue
                if receiving in done:
                    await receiving  # disconnect/error; no second subscribe/RPC allowed
                    raise failure(4400,'SCHEMA')
                await waking
                waking=None
        except WebSocketDisconnect:
            code=1000
        except PermissionError:
            code=4401
        except HTTPException as exc:
            code=exc.status_code if exc.status_code in {1003,1009,1013,4400} else (
                4401 if exc.status_code==401 else 4410 if exc.status_code==503 else 4403)
        except asyncio.CancelledError:
            code=1000
            raise
        except TimeoutError:
            code=1013 if accepted and scope and scope['subscribed'] else 4410
        except Exception:
            code=4410
        finally:
            # Always fence even when an awaited receive/RPC/send was cancelled.
            try:current()
            except PermissionError:code=4401
            except HTTPException:code=4403
            for task in (receiving,waking):
                if task is not None:
                    task.cancel()
                    with suppress(BaseException):await task
            closed = accepted and code == 4401
            if closed:
                with suppress(Exception):
                    await ws.close(code=code, reason='SIGNALS_CLOSED')
            if scope is not None:
                try:
                    if self.backend.signal_buffers is scope['buffers'] and scope['ref'] in scope['buffers'].scopes:
                        async with asyncio.timeout(4.9):
                            retirement = self.retire(scope)
                            if retirement is not None:
                                # Socket cancellation/budget does not own cleanup
                                # waiting behind a legal longer SDK operation.
                                await asyncio.shield(retirement)
                except BaseException:
                    # Preserve scope until tracked cleanup obtains a remote result
                    # or P1 retires the original transport. Never replay UNKNOWN.
                    if self.backend.signal_buffers is not scope['buffers']:
                        scope['buffers'].remove(scope['ref'])
                    code=4410
                finally:
                    try:current()
                    except PermissionError:code=4401
                    except HTTPException:code=4403
                    if self.visible.get(scope['device']) is scope:self.visible.pop(scope['device'])
                    scope['retired'].set()
            if not closed:
                with suppress(Exception):
                    await ws.close(code=code, reason='SIGNALS_CLOSED')
