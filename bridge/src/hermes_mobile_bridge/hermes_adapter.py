"""Remote canonical owner client: no agent, database, native grant or retries.

Token MUST be a configured provider-issued remote access token. Upstream accepts
it in the WS query, not Authorization; connection URLs/exceptions must not be
logged. TLS is mandatory except explicit loopback. Notifications are consumed,
not trusted as state: public reads always fetch a fresh canonical snapshot.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import deque
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import uuid4

from websockets.asyncio.client import connect

from .backend_features import BackendFeatures

# Isolated logger: never propagate WS handshake URLs or conversation payloads.
_WIRE_LOG = logging.Logger("hermes_mobile_bridge.canonical_wire", level=logging.CRITICAL)
_WIRE_LOG.disabled = True


class _NoRedirectConnect(connect):
    def process_redirect(self, exc):
        # Query credentials are not stripped by generic cross-origin redirect logic.
        return exc


class BackendUnavailable(RuntimeError):
    """No authenticated authority, unknown transport outcome or refused operation."""


class ViewRefreshRequired(BackendUnavailable):
    """Only the producer's safe stale-view signal; no automatic refresh."""


class HermesBackend(BackendFeatures):
    def __init__(self, url: str = "", token: str = "", profile: str = "default", *, token_provider=None):
        self._url, self._token, self._profile = url, token, profile
        self._token_provider = token_provider
        self._timeout = 10.0
        self._lock = asyncio.Lock()
        self._ws = None
        self._frames = deque()
        self._closed = False
        self._description = None
        # Bound by create_app to the bridge-owned durable Store, never Core state.
        self._metadata_store = None

    def bind_metadata_store(self, store):
        if store.profile != self._profile:
            raise ValueError('metadata store profile mismatch')
        if self._metadata_store is not None and self._metadata_store is not store:
            raise ValueError('metadata store already bound')
        self._metadata_store = store

    def metadata_recovery(self, session_id, operation, payload, request_id, expected_revision,
                          *, intent_scope=None, authorize=None):
        self.validate_metadata(session_id, operation, payload, request_id, expected_revision)
        if (self._metadata_store is None or not isinstance(intent_scope, tuple) or
                len(intent_scope) != 2 or intent_scope[0] != self._profile or
                not isinstance(intent_scope[1], str) or not intent_scope[1]):
            raise BackendUnavailable('durable metadata caller scope unavailable')
        fingerprint = json.dumps([operation, payload, expected_revision],
                                 sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        try:
            return self._metadata_store.metadata_intent(intent_scope[1], session_id,
                request_id, fingerprint, authorize=authorize)
        except PermissionError:
            raise
        except ValueError:
            raise BackendUnavailable('request_conflict') from None
        except Exception:
            raise BackendUnavailable('metadata ledger unavailable') from None

    def _connection_url(self):
        if not self._url or not self._token or not self._profile:
            raise BackendUnavailable("BLOCKED_AUTH: remote URL/token/profile required")
        try:
            p = urlsplit(self._url)
            valid = (
                p.scheme in {"ws", "wss"}
                and p.hostname
                and not p.username
                and not p.password
                and not p.query
                and not p.fragment
            )
            if p.scheme == "ws" and p.hostname not in {"127.0.0.1", "::1", "localhost"}:
                valid = False
            if not valid:
                raise ValueError
            return urlunsplit((p.scheme, p.netloc, p.path, urlencode({"token": self._token}), ""))
        except ValueError:
            raise BackendUnavailable("BLOCKED_AUTH: unsafe remote URL") from None

    async def _drop(self):
        ws, self._ws = self._ws, None
        self._description = None
        self._frames.clear()
        if ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(), timeout=2)

    async def _frame(self):
        while not self._frames:
            raw = await self._ws.recv()
            if not isinstance(raw, str):
                raise BackendUnavailable("invalid canonical frame")
            for line in raw.splitlines():
                if line.strip():
                    obj = json.loads(line)
                    if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
                        raise BackendUnavailable("invalid canonical envelope")
                    self._frames.append(obj)
        return self._frames.popleft()

    async def _rpc(self, method, params):
        authorize = getattr(self, '_caller_authorize', None)
        if authorize is not None:
            authorize()
        rid = uuid4().hex
        # runtime.describe has an empty strict params contract, unlike routed session verbs.
        wire_params = (
            params if method == "runtime.describe" else {**params, "profile": self._profile}
        )
        await self._ws.send(
            json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": wire_params})
            + "\n"
        )
        while True:
            frame = await self._frame()
            if "method" in frame:
                # Never answer owner→client secret/sudo/clarify requests implicitly.
                continue
            if frame.get("id") != rid:
                continue
            if "error" in frame:
                error = frame["error"]
                reason = (
                    (error.get("data") or {}).get("reason") if isinstance(error, dict) else None
                )
                if method == 'session.view.page' and reason == 'refresh_required':
                    raise ViewRefreshRequired('refresh_required')
                safe = {
                    "permission_denied",
                    "profile_mismatch",
                    "stale_generation",
                    "generation_mismatch",
                    "stale_execution",
                    "not_found",
                    "invalid_params",
                    "already_resolved",
                    "runtime_draining",
                    "admission_conflict",
                    "queue_full",
                    "revision_conflict",
                    "request_conflict",
                    "title_conflict",
                    "invalid_title",
                }
                raise BackendUnavailable(reason if reason in safe else "canonical RPC refused")
            result = frame.get("result")
            if not isinstance(result, dict):
                raise BackendUnavailable("invalid canonical result")
            return result

    async def _ensure(self):
        if self._closed:
            raise BackendUnavailable("backend closed")
        if self._ws is not None:
            return
        if self._token_provider is not None:
            # Refresh before handshake only. Never retry an RPC/mutating dispatch.
            self._token = await asyncio.to_thread(self._token_provider)
        self._ws = await _NoRedirectConnect(
            self._connection_url(),
            open_timeout=self._timeout,
            close_timeout=2,
            max_size=8 * 1024 * 1024,
            max_queue=16,
            proxy=None,
            logger=_WIRE_LOG,
        )
        while True:
            frame = await self._frame()
            params = frame.get("params") or {}
            if frame.get("method") == "event" and params.get("type") == "gateway.ready":
                if (params.get("payload") or {}).get("session_authority") is not True:
                    raise BackendUnavailable("canonical SessionAuthority unavailable")
                break
        description = await self._rpc("runtime.describe", {})
        if not (
            description.get("instance_id")
            and description.get("profile_id")
            and type(description.get("authority_epoch")) is int
            and "durable-admission-v1" in description.get("capabilities", [])
        ):
            raise BackendUnavailable("canonical owner contract unavailable")
        # ping proves a nonempty authenticated capability set, not read permission.
        # Probe the requested profile separately: runtime.describe cannot be profile-routed.
        await self._rpc("session.list", {"scope": "stored", "limit": 1})
        self._description = description

    async def _operation(self, fn):
        try:
            # Whole operation includes owner preflight, lock wait and postflight.
            # Each native mutation RPC still has its separate self._timeout ACK
            # deadline; extending this envelope never retries or extends that RPC.
            async with asyncio.timeout(self._timeout * 2.5):
                async with self._lock:
                    try:
                        await self._ensure()
                        return await fn()
                    except BaseException:
                        await self._drop()
                        raise
        except (BackendUnavailable, PermissionError):
            raise
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- transport failures must not expose token-bearing URLs
            # A submit may already be admitted: never retry or label it rejected.
            raise BackendUnavailable("transport unavailable; operation outcome unknown") from None

    async def capabilities(self) -> dict:
        async def describe():
            # No cached 'connected' claim after an idle socket loses auth/transport.
            await self._rpc("session.list", {"scope": "stored", "limit": 1})
            return {
                "configured": True,
                "connected": True,
                "session_authority": True,
                "profile": self._profile,
                "profile_id": self._description["profile_id"],
                "instance_id": self._description["instance_id"],
                "authority_epoch": self._description["authority_epoch"],
                "canonical_capabilities": list(self._description["capabilities"]),
                "attachments": False,
                "secret_response": False,
                "clarify_response": False,
            }

        try:
            return await self._operation(describe)
        except BackendUnavailable:
            return {
                "configured": bool(self._url and (self._token or self._token_provider) and self._profile),
                "connected": False,
                "session_authority": False,
                "attachments": False,
                "secret_response": False,
                "clarify_response": False,
                "blocker": "BLOCKED_AUTH_OR_AUTHORITY",
            }

    @staticmethod
    def _state(raw):
        if raw.get("execution_state") in {"idle", "running", "waiting", "unknown", "terminal"}:
            return raw["execution_state"]
        # Inventory 'running' can mean a live session, not an executing turn.
        return "unknown"

    @staticmethod
    def _presentation(value):
        unavailable = {"schema_version": 1, "available": False}
        if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1 or value.get("available") is not True:
            return unavailable
        buckets = {"needs-input": "needs-input", "working": "working", "stalled": "working", "background": "working", "unread": "unread", "draft": "draft", "idle": "idle"}
        dot = value.get("dot_state")
        if not isinstance(dot, str) or dot not in buckets or value.get("status_bucket") != buckets[dot] or type(value.get("running_arc")) is not bool or value["running_arc"] != (dot in {"working", "stalled"}) or type(value.get("is_archived")) is not bool:
            return unavailable
        for key in ("project_id", "project_name", "project_color"):
            if key not in value:
                return unavailable
            item = value[key]
            if item is not None and (not isinstance(item, str) or len(item) > 512 or any(ord(c) < 32 for c in item)):
                return unavailable
        # V1 gained independent optional availability fields without changing its
        # version. A valid older status DTO remains usable; absence is not a new
        # grant, an inferred pin/color or a reason to hide its real dot state.
        bools = ('has_live_turn', 'pinned', 'effective_color_available', 'project_available', 'project_color_available')
        if any(key in value and type(value[key]) is not bool for key in bools):
            return unavailable
        if 'has_live_turn' in value and value['has_live_turn'] != (dot in {'working', 'stalled', 'needs-input'}):
            return unavailable
        if (value.get('project_available') is not False and value['project_id'] is None
                and (value['project_name'] is not None or value['project_color'] is not None)):
            return unavailable
        if 'pin_id' in value:
            pin_id = value['pin_id']
            if not isinstance(pin_id, str) or not pin_id or len(pin_id) > 4096 or any(ord(c) < 32 for c in pin_id):
                return unavailable
        for key in ('pin_index', 'manual_order_index'):
            if key in value and value[key] is not None and (type(value[key]) is not int or value[key] < 0):
                return unavailable
        for key in ('color_override', 'effective_color'):
            if key in value and value[key] is not None and (not isinstance(value[key], str)
                    or len(value[key]) > 512 or any(ord(c) < 32 for c in value[key])):
                return unavailable
        return {key: value[key] for key in ('schema_version', 'available', 'project_id', 'project_name',
            'project_color', 'dot_state', 'status_bucket', 'running_arc', 'is_archived', *bools,
            'pin_id', 'pin_index', 'manual_order_index', 'color_override', 'effective_color') if key in value}

    async def list_sessions(self) -> list[dict]:
        async def call():
            rows = []
            for scope in ("live", "stored"):
                raw = await self._rpc("session.list", {"scope": scope, "limit": 200})
                inventory = raw.get("sessions")
                if not isinstance(inventory, list):
                    raise BackendUnavailable("invalid session inventory")
                source = raw.get("desktop_presentation_source")
                source = source if isinstance(source, dict) else {}
                source_available = self._profile == "default" and type(source.get("schema_version")) is int and source["schema_version"] == 1 and source.get("available") is True and source.get("coverage") == "loaded-inventory" and type(source.get("has_more")) is bool
                coverage = {"schema_version": 1, "available": source_available, "coverage": "loaded-inventory" if source_available else "unavailable", "has_more": source.get("has_more") is not False or raw.get("has_more") is not False or len(inventory) >= 200}
                rows.extend({**row, "desktop_presentation_source": coverage} for row in inventory[:200] if isinstance(row, dict) and isinstance(row.get("session_id"), str) and row["session_id"] and row.get("profile", "default") == "default")
            # First exact ID wins: live metadata and ordering take precedence.
            unique = {}
            for row in rows:
                unique.setdefault(row["session_id"], row)
            return [
                {
                    "session_id": row["session_id"],
                    "title": row.get("title"),
                    "state": self._state(row),
                    "desktop_presentation": self._presentation(row.get("desktop_presentation")) if self._profile == "default" and row["desktop_presentation_source"]["available"] else {"schema_version": 1, "available": False},
                    "desktop_presentation_source": {**row["desktop_presentation_source"], "has_more": row["desktop_presentation_source"]["has_more"] or len(unique) > 200},
                    **{
                        key: row[key]
                        for key in ("started_at", "last_active", "input_tokens", "output_tokens",
                                    "actual_cost_usd", "estimated_cost_usd")
                        if type(row.get(key)) in (int, float)
                        and 0 <= row[key] < float("inf")
                    },
                    **{key: row[key] for key in ("pinned", "unread")
                       if type(row.get(key)) is bool},
                }
                for row in list(unique.values())[:200]
            ]

        return await self._operation(call)

    def _snapshot(self, raw, expected=None, *, display_required=False):
        from .transcript import project_message

        sid = raw.get("session_id")
        if not isinstance(sid, str) or (expected is not None and sid != expected):
            raise BackendUnavailable("snapshot session mismatch")
        if not isinstance(raw.get("messages"), list) or not isinstance(raw.get("prompts"), list):
            raise BackendUnavailable("incomplete canonical snapshot")
        if "display_messages" in raw:
            display = raw["display_messages"]
            if not isinstance(display, list):
                raise BackendUnavailable("invalid canonical display projection")
        elif display_required:
            raise BackendUnavailable("canonical display projection unavailable")
        else:
            # Create has no display flag; its raw rows still participate in empty proof.
            display = raw["messages"]
        raw_count = len(raw["messages"])
        if "message_count" in raw:
            count = raw["message_count"]
            raw_count = max(raw_count, count) if type(count) is int and count >= 0 else None
        admissions = raw.get("pending")
        info = raw.get("info") or {}
        coverage = raw.get('history_coverage')
        valid_coverage = (isinstance(coverage, dict)
            and coverage.get('coverage') == 'owner-display-history-snapshot'
            and coverage.get('atomic') is False
            and type(coverage.get('archived_omitted')) is bool
            and type(coverage.get('complete')) is bool
            and all(type(coverage.get(key)) is int and coverage[key] >= 0
                    for key in ('source_returned', 'display_returned')))
        history_coverage = ({key: coverage[key] for key in ('coverage', 'atomic',
            'source_returned', 'display_returned', 'archived_omitted', 'complete')}
            if valid_coverage else {'coverage': 'canonical-resume-snapshot',
                'atomic': False, 'complete': None})
        if valid_coverage and history_coverage['complete'] is False and raw_count == 0:
            # An empty bounded/omitted archive is not proof of fresh-empty raw
            # history. Do not turn a producer's explicit incompleteness into 0.
            raw_count = None
        result = {
            "session_id": sid,
            "title": info.get("title"),
            "cwd": info.get("cwd"),
            "messages": [
                projected
                for m in display
                if (projected := project_message(m)) is not None
            ],
            "pending": [dict(p) for p in raw["prompts"]],
            "state": self._state(raw),
            "execution_generation": raw.get("execution_generation"),
            "pending_admissions": admissions,
            "raw_message_count": raw_count,
            "raw_pending_admission_count": len(admissions) if isinstance(admissions, list) else None,
            "authority_epoch": raw.get("authority_epoch"),
            "revision": raw.get("revision"),
            # Resume has bounded archive/guard paths; no count proves completeness.
            "history_coverage": history_coverage,
            "history_complete": history_coverage['complete'],
            "history_has_more": None,
            "history_archive_truncated": (history_coverage.get('archived_omitted') is True
                or any(isinstance(row, dict) and row.get('archived_truncated') is True
                       for row in raw['messages'])),
        }
        if 'display_messages' in raw:
            result['legacy_messages'] = [projected for row in raw['messages']
                if (projected := project_message(row)) is not None]
        return result

    async def _resume(self, session_id):
        return self._snapshot(
            await self._rpc("session.resume", {"session_id": session_id, "display_projection": True}),
            session_id, display_required=True
        )

    @staticmethod
    def validate_metadata(session_id, operation, payload, request_id, expected_revision):
        from .feature_contracts import literal_id, metadata_payload
        try:
            literal_id(session_id)
            literal_id(request_id)
            metadata_payload(operation, payload)
            if operation not in {'rename', 'sidebar', 'archive', 'delete', 'workspace', 'branch', 'appearance'}:
                raise ValueError('unsupported operation')
        except ValueError:
            raise BackendUnavailable('invalid_params') from None
        if not (len(request_id) <= 128 and
                type(expected_revision) is int and 0 <= expected_revision <= 9007199254740991):
            raise BackendUnavailable('invalid_params')

    @staticmethod
    def _metadata_rejected(error):
        return str(error) in {'invalid_params', 'revision_conflict', 'request_conflict',
            'permission_denied', 'not_found', 'stale_generation', 'runtime_draining',
            'session_busy', 'title_conflict', 'invalid_title'}

    def _binding(self):
        description = self._description or {}
        return (self._profile, *(description.get(k) for k in
                ('instance_id', 'profile_id', 'authority_epoch')))

    async def _caller_operation(self, fn, authorize):
        async def guarded():
            self._caller_authorize = authorize
            try:
                if authorize is not None:
                    authorize()
                return await fn()
            finally:
                self._caller_authorize = None
        return await self._operation(guarded)

    def _metadata_guard(self, binding, authorize=None):
        if authorize is not None:
            authorize()
        if self._binding() != binding:
            raise BackendUnavailable('canonical owner changed; operation outcome unknown')
        check = getattr(self, '_check_connection', None)
        if check is not None:
            check()

    async def _mutate_metadata(self, session_id, operation, payload, request_id, expected_revision,
                               *, authorize=None):
        binding = self._binding()
        def guard():
            self._metadata_guard(binding, authorize)
        guard()
        result = {'session_id': session_id, 'operation': operation, 'request_id': request_id,
                  'status': 'unknown', 'revision': None}
        params = dict(session_id=session_id, operation=operation, payload=payload,
                      request_id=request_id, expected_revision=expected_revision)
        dispatched = False
        received = False
        try:
            if operation in {'sidebar', 'archive'}:
                available = await self._rpc('session.metadata.read', {'session_id': session_id})
                guard()
                if available.get('session_id') != session_id or available.get('verdict') != 'present':
                    return {**result, 'status': 'rejected'}
                if any(available.get(key + '_available') is not True or
                       type(available.get(key)) is not bool for key in payload):
                    return {**result, 'status': 'rejected'}
            if operation in {'delete', 'workspace', 'branch', 'appearance'}:
                before = await self._resume(session_id)
                guard()
                generation = before.get('execution_generation')
                if (before.get('revision') != expected_revision or
                        type(generation) is not int or generation < 0):
                    return {**result, 'status': 'rejected'}
                if operation != 'appearance':
                    params['expected_generation'] = generation
            dispatched = True
            receipt = await self._rpc('session.mutate', params)
            received = True
            guard()
            if operation == 'appearance' and receipt.get('status') != 'applied':
                return result
            revision = receipt.get('revision')
            if (receipt.get('session_id') != session_id or receipt.get('operation') != operation or
                    type(revision) is not int or revision < expected_revision or
                    (operation != 'appearance' and revision == expected_revision)):
                return result
            result['revision'] = revision
            if operation == 'delete':
                # Do not resume a deleted target: that can import history. This narrow
                # channel read must prove exact retirement, not truncated-list absence.
                proof = await self._rpc('session.metadata.read', {'session_id': session_id})
                guard()
                if (proof.get('session_id') == session_id and proof.get('deleted') is True
                        and session_id in receipt.get('deleted_ids', [])):
                    result['status'] = 'applied'
                return result
            snapshot = await self._resume(session_id)
            guard()
            if type(snapshot.get('revision')) is not int or snapshot['revision'] < revision:
                return result
            if operation == 'rename':
                if (receipt.get('title') != payload['title'] or
                        snapshot['title'] != payload['title']):
                    return result
            elif operation == 'workspace':
                if receipt.get('cwd') != payload['cwd'] or snapshot.get('cwd') != payload['cwd']:
                    return result
            elif operation == 'branch':
                child = receipt.get('branched_session_id')
                if not isinstance(child, str) or not child or child == session_id:
                    return result
                result['branched_session_id'] = child
                branched = await self._resume(child)
                guard()
                if branched.get('session_id') != child:
                    return result
                return {**result, 'status': 'applied', 'snapshot': snapshot,
                        'branched_snapshot': branched}
            elif operation == 'appearance':
                proof = await self._rpc('session.metadata.read', {'session_id': session_id})
                guard()
                if (proof.get('session_id') != session_id or proof.get('color_available') is not True
                        or proof.get('color') != payload['color'] or receipt.get('color') != payload['color']):
                    return result
                snapshot.update(color=proof['color'], color_available=True,
                                color_storage_scope=proof.get('color_storage_scope'))
            else:
                proof = await self._rpc('session.metadata.read', {'session_id': session_id})
                guard()
                if proof.get('session_id') != session_id or any(
                        type(proof.get(key)) is not bool or proof[key] != value or
                        type(receipt.get(key)) is not bool or receipt[key] != value
                        for key, value in payload.items()):
                    return result
                snapshot.update({key: proof[key] for key in payload})
            return {**result, 'status': 'applied', 'snapshot': snapshot}
        except BackendUnavailable as error:
            if dispatched and not received and self._metadata_rejected(error):
                result['status'] = 'rejected'
            return result

    async def _recover_metadata(self, previous, payload, authorize):
        binding = previous['binding']
        result = dict(previous['result'])
        result.update(source='bridge_metadata_intent', intent_binding=list(binding))
        if self._binding() != binding:
            return {**result, 'status': 'unknown', 'authority_verified': False}
        self._metadata_guard(binding, authorize)
        result['authority_verified'] = True
        if result['status'] != 'applied' or result['operation'] == 'delete':
            return result
        # Transcript is never persisted. Rehydrate exact ID under original binding;
        # recovery never resends a mutation or substitutes a fresh CAS.
        try:
            snapshot = await self._resume(result['session_id'])
            self._metadata_guard(binding, authorize)
            if (type(snapshot.get('revision')) is not int or
                    type(result.get('revision')) is not int or
                    snapshot['revision'] < result['revision']):
                raise BackendUnavailable('metadata readback unconfirmed')
            if result['operation'] == 'rename':
                if snapshot.get('title') != payload['title']:
                    raise BackendUnavailable('metadata readback changed')
            elif result['operation'] == 'branch':
                child = result.get('branched_session_id')
                if not isinstance(child, str) or not child or child == result['session_id']:
                    raise BackendUnavailable('branch identity unavailable')
                branched = await self._resume(child)
                self._metadata_guard(binding, authorize)
                return {**result, 'snapshot': snapshot, 'branched_snapshot': branched,
                        'source': 'canonical_metadata_readback'}
            elif result['operation'] == 'workspace':
                if snapshot.get('cwd') != payload['cwd']:
                    raise BackendUnavailable('workspace readback changed')
            elif result['operation'] == 'appearance':
                proof = await self._rpc('session.metadata.read', {'session_id': result['session_id']})
                self._metadata_guard(binding, authorize)
                if (proof.get('session_id') != result['session_id'] or proof.get('color_available') is not True
                        or proof.get('color') != payload['color']):
                    raise BackendUnavailable('appearance readback unavailable')
                snapshot.update(color=proof['color'], color_available=True,
                                color_storage_scope=proof.get('color_storage_scope'))
            else:
                proof = await self._rpc('session.metadata.read', {'session_id': result['session_id']})
                self._metadata_guard(binding, authorize)
                if proof.get('session_id') != result['session_id'] or any(
                        type(proof.get(key)) is not bool or proof[key] != value
                        for key, value in payload.items()):
                    raise BackendUnavailable('metadata readback changed')
                snapshot.update(payload)
            return {**result, 'snapshot': snapshot, 'source': 'canonical_metadata_readback'}
        except BackendUnavailable:
            return {**result, 'status': 'unknown', 'authority_verified': False}

    async def _metadata_once(self, session_id, operation, payload, request_id, expected_revision,
                             *, authorize, intent_scope):
        previous = self.metadata_recovery(session_id, operation, payload, request_id,
            expected_revision, intent_scope=intent_scope, authorize=authorize)
        if previous is not None:
            return await self._recover_metadata(previous, payload, authorize)
        binding = self._binding()
        self._metadata_guard(binding, authorize)
        unknown = {'session_id': session_id, 'operation': operation, 'request_id': request_id,
                   'status': 'unknown', 'revision': None, 'source': 'bridge_metadata_intent',
                   'intent_binding': list(binding), 'authority_verified': False}
        fingerprint = json.dumps([operation, payload, expected_revision], sort_keys=True,
                                 ensure_ascii=False, separators=(',', ':'))
        try:
            previous = self._metadata_store.metadata_intent(intent_scope[1], session_id,
                request_id, fingerprint, binding=binding, unknown=unknown, authorize=authorize)
        except PermissionError:
            raise
        except Exception:
            raise BackendUnavailable('metadata ledger reservation unavailable') from None
        if previous is not None:
            return await self._recover_metadata(previous, payload, authorize)
        try:
            result = await self._mutate_metadata(session_id, operation, payload, request_id,
                expected_revision, authorize=authorize)
            result.update(source='canonical_metadata_readback' if result['status'] == 'applied'
                          else 'bridge_metadata_intent', intent_binding=list(binding),
                          authority_verified=result['status'] != 'unknown' and self._binding() == binding)
            self._metadata_store.finish_metadata_intent(intent_scope[1], session_id,
                request_id, fingerprint, binding, result)
            return result
        except PermissionError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            # On failed terminal persistence, the committed reservation stays unknown.
            return unknown

    async def metadata(self, session_id, operation, payload, request_id, expected_revision, *,
                       authorize=None, intent_scope=None):
        self.validate_metadata(session_id, operation, payload, request_id, expected_revision)
        payload = dict(payload)
        previous = self.metadata_recovery(session_id, operation, payload, request_id,
            expected_revision, intent_scope=intent_scope, authorize=authorize)
        if previous is not None and previous['result']['status'] == 'unknown':
            # Exact-caller unknown recovery works offline; it is not canonical proof.
            return {**previous['result'], 'source': 'bridge_metadata_intent',
                    'intent_binding': list(previous['binding']), 'authority_verified': False}
        async def call():
            return await self._metadata_once(session_id, operation, payload, request_id,
                expected_revision, authorize=authorize, intent_scope=intent_scope)
        try:
            return await self._caller_operation(call, authorize)
        except BackendUnavailable:
            previous = self.metadata_recovery(session_id, operation, payload, request_id,
                expected_revision, intent_scope=intent_scope, authorize=authorize)
            if previous is None:
                raise
            return {**previous['result'], 'status': 'unknown',
                    'source': 'bridge_metadata_intent',
                    'intent_binding': list(previous['binding']), 'authority_verified': False}

    async def session_create_receipt(self, request_id, *, authorize, intent_scope=None):
        """Passive bridge-ledger read, without canonical operation/ensure/RPC."""
        authorize()
        caller = self._feature_scope(intent_scope)
        if self._metadata_store.profile != self._profile:
            raise BackendUnavailable('durable caller scope changed')
        try:
            return self._metadata_store.read_session_create_receipt(caller, request_id, authorize=authorize)
        finally:
            authorize()

    async def create_session(self, title: str = "", *, cwd=None, request_id=None,
                             authorize=None, authorize_provenance=None, intent_scope=None) -> dict:
        if not isinstance(title, str):
            raise BackendUnavailable('invalid_params')
        def historical_caller_guard():
            # Historical ID/original binding is not new owner authority. The
            # HTTP seam supplies a fresh bearer-only check, distinct from its
            # original owner fence. Revocation must still win with no disclosure.
            callback = authorize_provenance if authorize_provenance is not None else authorize
            if callback is not None:
                callback()
        from .feature_contracts import literal_id, validate_intent
        from .store import digest
        request_id = request_id if request_id is not None else uuid4().hex
        payload = {'title': title, **({'cwd': cwd} if cwd is not None else {})}
        try:
            literal_id(request_id)
            if len(request_id) > 128:
                raise ValueError('request ID too long')
            validate_intent('session_create', payload)
        except ValueError:
            raise BackendUnavailable('invalid_params') from None
        caller = self._feature_scope(intent_scope)
        fingerprint = digest(json.dumps(['session_create', payload], sort_keys=True, ensure_ascii=False))
        target = '@mobile-profile-session-create'
        previous = self._metadata_store.metadata_intent(caller, target, request_id, fingerprint, authorize=authorize)
        if previous is not None and not previous['result'].get('known_created_session_id'):
            historical_caller_guard()
            return {**previous['result'], 'authority_verified': False, 'creation_authority_unverified': True}
        created = None
        binding = None
        authority_unverified = False
        async def call():
            nonlocal created, binding, authority_unverified
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            if previous is not None:
                known = previous['result']
                sid = known['known_created_session_id']
                created = {'session_id': sid, 'naming_status': known.get('naming_status', 'unknown'),
                    **{k: known[k] for k in ('naming_request_id', 'naming_expected_revision') if k in known}}
                binding = previous['binding']
                self._metadata_guard(binding, authorize)
                return {**await self._resume(sid), **{k: known[k] for k in
                    ('naming_status', 'naming_request_id', 'naming_expected_revision') if k in known},
                    'create_replayed': True}
            unknown = {'session_id': None, 'operation': 'session_create', 'request_id': request_id,
                       'status': 'unknown', 'source': 'bridge_metadata_intent',
                       'creation_binding': list(binding), 'authority_verified': False}
            old = self._metadata_store.metadata_intent(caller, target, request_id, fingerprint,
                binding=binding, unknown=unknown, authorize=authorize,
                operation='session_create', payload=payload)
            if old is not None:
                raise BackendUnavailable('create reservation already exists; refresh exact request')
            # Never pass the title selector: create exactly one fresh canonical ID.
            raw_created = await self._rpc('session.create',
                {'source': 'gui', 'request_id': request_id,
                 **({'cwd': cwd} if cwd is not None else {})})
            sid = raw_created.get('session_id')
            if not isinstance(sid, str) or not sid:
                raise BackendUnavailable('created session ID unconfirmed')
            # Keep the exact ID even if projection validation later fails.
            created = {'session_id': sid, 'title': None, 'naming_status': 'unknown'}
            created = self._snapshot(raw_created)
            if cwd is not None and created.get('cwd') != cwd:
                raise BackendUnavailable('created workspace readback differs from original intent')
            created = {**created, 'naming_status': 'not_requested' if not title else 'unknown'}
            self._metadata_guard(binding, authorize)
            if not title:
                return created
            try:
                self.validate_metadata(created['session_id'], 'rename', {'title': title}, 'validation', 0)
            except BackendUnavailable:
                return {**created, 'naming_status': 'rejected'}
            revision = created.get('revision')
            if type(revision) is not int or revision < 0:
                return created
            naming_id = uuid4().hex
            created.update(naming_request_id=naming_id, naming_expected_revision=revision)
            named = await self._metadata_once(created['session_id'], 'rename', {'title': title},
                naming_id, revision, authorize=authorize, intent_scope=intent_scope)
            self._metadata_guard(binding, authorize)
            authority_unverified = named.get('authority_verified') is not True
            if named['status'] == 'applied':
                return {**named['snapshot'], 'naming_status': 'applied',
                        'naming_request_id': naming_id, 'naming_expected_revision': revision}
            return {**created, 'naming_status': named['status']}
        try:
            result = await self._caller_operation(call, authorize)
        except Exception as error:
            if isinstance(error, PermissionError):
                raise
            historical_caller_guard()
            if created is None:
                sid = getattr(error, 'known_created_session_id', None)
                historical = getattr(error, 'creation_binding', None)
                if (isinstance(sid, str) and sid and isinstance(historical, (tuple, list))
                        and len(historical) == 4 and historical[0] == self._profile
                        and getattr(error, 'authority_verified', None) is False):
                    created = {'session_id': sid, 'naming_status': 'unknown'}
                    binding = tuple(historical)
                else:
                    if not isinstance(error, BackendUnavailable):
                        raise
                    reserved = self._metadata_store.metadata_intent(caller, target, request_id,
                        fingerprint, authorize=authorize)
                    if reserved is None:
                        raise
                    binding = reserved['binding']
                    # An exact-caller reservation can outlive the current SDK
                    # connection/owner guard. Preserve only historical proof.
                    known = reserved['result']
                    created = {'session_id': known.get('known_created_session_id'),
                        'naming_status': 'unknown', **{k: known[k] for k in
                            ('naming_request_id', 'naming_expected_revision') if k in known}}
            authority_unverified = True
            result = {**created, 'naming_status': 'unknown'}
        # A known-created fallback is a historical observation, not a claim that
        # a changed owner/profile remains authorized or currently verified.
        historical_caller_guard()
        if created is not None:
            changed = self._binding() != binding
            result = {**result, 'creation_binding': list(binding),
                      'known_created_session_id': created['session_id'],
                      'authority_verified': not changed and not authority_unverified,
                      'creation_authority_changed': changed,
                      'creation_authority_unverified': changed or authority_unverified}
            if changed or authority_unverified:
                # Historical provenance only: never return the former owner's
                # transcript/snapshot as a currently authorized session.
                result = {key: value for key, value in result.items() if key in {
                    'session_id', 'known_created_session_id', 'creation_binding',
                    'naming_request_id', 'naming_expected_revision',
                    'authority_verified', 'creation_authority_changed', 'creation_authority_unverified'}}
                result.update(title=None, naming_status='unknown')
        result['request_id'] = request_id
        if previous is None:
            persisted = {**result, 'operation': 'session_create',
                         'status': 'applied' if result.get('authority_verified') is True else 'unknown'}
            try:
                self._metadata_store.finish_metadata_intent(caller, target, request_id,
                    fingerprint, binding, persisted)
            except Exception:
                result = {k: v for k, v in result.items() if k in {
                    'session_id', 'known_created_session_id', 'creation_binding', 'request_id',
                    'naming_request_id', 'naming_expected_revision'}}
                result.update(creation_authority_unverified=True, authority_verified=False,
                              naming_status='unknown', title=None)
        historical_caller_guard()
        return result

    async def session_view(self, session_id, *, limit=15, cursor=None,
                           authorize=None, intent_scope=None):
        """Passive exact-target proof, not legacy info/resume or a write intent."""
        from .mobile_view import parse_session_view_page, ViewPageInvalid
        from .session_metadata_gate import valid_channel_params
        params = {'profile': self._profile, 'session_id': session_id, 'limit': limit}
        if cursor is not None:
            params['cursor'] = cursor
        if not valid_channel_params('session.view.page', params):
            raise BackendUnavailable('invalid passive view request')
        if intent_scope is not None and (not isinstance(intent_scope, tuple)
                or len(intent_scope) != 2 or intent_scope[0] != self._profile
                or not isinstance(intent_scope[1], str) or not intent_scope[1]):
            raise BackendUnavailable('passive caller scope unavailable')

        refresh_required = object()
        def require_support(description=None):
            if description is None:
                description = self._description or {}
            if ('mobile-view-page-v1' not in description.get('capabilities', [])
                    or hasattr(self, '_broker') and (description.get('mobile_view_available') is not True
                    or self._broker._channel_gates.get('history') is not True
                    or description.get('mobile_channel_gates', {}).get('history') is not True)):
                raise BackendUnavailable('passive view unavailable')

        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            require_support()
            error = None
            try:
                raw = await self._rpc('session.view.page', {key: value for key, value in params.items()
                                                          if key != 'profile'})
            except Exception as exc:
                error = exc
            finally:
                self._metadata_guard(binding, authorize)
            owner = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), binding[1:]))
            # Even a refused/lost page is an await. Re-prove the same passive
            # owner/capability before classifying it; never info/resume the target.
            try:
                description = await self._rpc('runtime.describe', {})
            finally:
                self._metadata_guard(binding, authorize)
            if (not isinstance(description, dict) or any(description.get(key) != value
                    for key, value in owner.items()) or type(description.get('authority_epoch')) is not int):
                raise BackendUnavailable('passive owner changed')
            require_support(description)
            require_support()
            if isinstance(error, ViewRefreshRequired):
                # Carry a proved read refusal OUTSIDE the transport operation;
                # a stale cursor must not close a healthy authenticated channel.
                return refresh_required
            if error is not None:
                raise error
            try:
                return parse_session_view_page(raw, session_id=session_id, owner=owner,
                                               limit=limit, cursor=cursor)
            except ViewPageInvalid:
                raise BackendUnavailable('passive access proof unavailable') from None
        try:
            if authorize is not None:
                authorize()
            result = await self._caller_operation(call, authorize)
            require_support()
            if result is refresh_required:
                raise ViewRefreshRequired('refresh_required')
            return result
        finally:
            if authorize is not None:
                authorize()

    async def snapshot(self, session_id: str, *, authorize=None) -> dict:
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            result = await self._resume(session_id)
            self._metadata_guard(binding, authorize)
            return result
        return await self._caller_operation(call, authorize)

    async def submit(
        self, session_id: str, submission_id: str, text: str, attachments: list | None = None,
        *, reply_to=None, authorize=None
    ) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise BackendUnavailable("BLOCKED_PARAMS: nonempty text required")
        if attachments is not None and not isinstance(attachments, list):
            raise BackendUnavailable("BLOCKED_PARAMS: attachments must be a list")
        async def call():
            from .documents import document_params, staged_ref, verify_admitted_documents
            from .images import attached_ref, image_params

            if attachments and len(attachments) != 1:
                raise BackendUnavailable("BLOCKED_FILES: attachment count exceeded")
            documents = any(ref.get('mime') == 'application/pdf' for ref in (attachments or []))
            if documents:
                if (not getattr(self, '_documents_enabled', False)
                        or 'local-pdf-admission-v1' not in (self._description or {}).get('capabilities', [])
                        or (self._description or {}).get('mobile_document_admission_available') is not True):
                    raise BackendUnavailable('BLOCKED_FILES: immutable PDF admission unavailable')
                from .documents import MAX_DOCUMENT_BYTES
                cap = (self._description or {}).get('max_document_bytes', MAX_DOCUMENT_BYTES)
                if type(cap) is not int or cap <= 0 or any(type(ref.get('size')) is not int
                        or ref['size'] > min(cap, MAX_DOCUMENT_BYTES) for ref in attachments):
                    raise BackendUnavailable('BLOCKED_FILES: PDF exceeds canonical limit')
            elif attachments and not getattr(self, '_images_enabled', False):
                raise BackendUnavailable("BLOCKED_FILES: image gate disabled")
            # Validate private bytes before any native mutation; resume this exact session.
            prepared = [(document_params if ref.get('mime') == 'application/pdf' else image_params)(ref, session_id)
                        for ref in (attachments or [])]
            binding = self._binding()
            snapshot = await self._resume(session_id)
            self._metadata_guard(binding, authorize)
            from .feature_contracts import canonical_reply
            try:
                admitted_text = canonical_reply(snapshot, reply_to, text)
            except ValueError:
                raise BackendUnavailable('invalid reply target') from None
            native = []
            for ref, params in zip(attachments or [], prepared, strict=True):
                if ref.get('mime') == 'application/pdf':
                    native.append(staged_ref(await self._rpc('document.attach_bytes', params), ref, session_id))
                else:
                    native.append(attached_ref(await self._rpc('image.attach_bytes', params), ref))
            self._metadata_guard(binding, authorize)
            params = {"session_id": session_id, "submission_id": submission_id, "text": admitted_text}
            if native:
                params['attachments'] = native
            raw = await self._rpc("prompt.submit", params)
            if not raw.get("admission_id") or raw.get("status") not in {
                "queued",
                "started",
                "unknown",
                "terminal",
            }:
                raise BackendUnavailable("admission unconfirmed; outcome unknown")
            ref = raw.get("ref") or {}
            if ref.get("session_id") != session_id:
                raise BackendUnavailable("admission session mismatch; outcome unknown")
            from .receipts import project_native

            try:
                # Keep an actually returned exact admission ID recoverable even
                # if PDF evidence is malformed; only readback may promote it.
                initial = {k: v for k, v in raw.items() if k != 'documents'} if documents else raw
                projected = project_native(initial, session_id)
            except ValueError:
                raise BackendUnavailable('invalid admission; outcome unknown') from None
            if documents:
                # Canonical exact receipt, NOT a staging ACK or mutable file path.
                try:
                    proof = await self._rpc('prompt.receipt', {'session_id': session_id,
                        'admission_id': raw['admission_id'], 'include_result': False})
                    self._metadata_guard(binding, authorize)
                    correlated = project_native(proof, session_id, raw['admission_id'])
                    verify_admitted_documents(proof, attachments)
                    projected = correlated
                except PermissionError:
                    raise
                except Exception:
                    # Known admission remains recoverable; never invent PDF admission.
                    projected = {**projected, 'status': 'unknown', 'outcome': None}
                    projected.pop('documents', None)
            projected.pop('final_response', None)
            self._metadata_guard(binding, authorize)
            return {**projected, "submission_id": submission_id}

        return await self._caller_operation(call, authorize)

    async def receipt(self, session_id: str, admission_id: str, *, authorize=None) -> dict:
        from .receipts import project_native

        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            raw = await self._rpc('prompt.receipt', {
                'session_id': session_id, 'admission_id': admission_id, 'include_result': True,
            })
            self._metadata_guard(binding, authorize)
            try:
                return project_native(raw, session_id, admission_id)
            except ValueError:
                raise BackendUnavailable('invalid correlated receipt') from None

        return await self._caller_operation(call, authorize)

    async def pending(self, session_id: str) -> list[dict]:
        return (await self.snapshot(session_id))["pending"]

    async def decide(self, session_id: str, generation: int, prompt_id: str, choice: str, *, authorize=None) -> dict:
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            snap = await self._resume(session_id)
            if type(generation) is not int or snap["execution_generation"] != generation:
                raise BackendUnavailable("stale_generation")
            prompt = next((p for p in snap["pending"] if p.get("prompt_id") == prompt_id), None)
            if (
                not prompt
                or prompt.get("kind") != "approval"
                or prompt.get("execution_generation") != generation
                or choice not in {"once", "deny"}
                or choice not in prompt.get("choices", [])
            ):
                raise BackendUnavailable("approval unavailable; clarify/secret require separate UI")
            self._metadata_guard(binding, authorize)
            raw = await self._rpc(
                "approval.respond",
                {
                    "session_id": session_id,
                    "execution_generation": generation,
                    "prompt_id": prompt_id,
                    "choice": choice,
                },
            )
            if raw.get("prompt_id") != prompt_id or raw.get("status") not in {
                "resolved",
                "already_resolved",
            }:
                raise BackendUnavailable("approval response unconfirmed")
            self._metadata_guard(binding, authorize)
            return raw

        return await self._caller_operation(call, authorize)

    async def interrupt(self, session_id: str, generation: int, *, authorize=None) -> dict:
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            snap = await self._resume(session_id)
            if type(generation) is not int or snap["execution_generation"] != generation:
                raise BackendUnavailable("stale_generation")
            self._metadata_guard(binding, authorize)
            result = await self._rpc(
                "session.interrupt", {"session_id": session_id, "execution_generation": generation}
            )
            self._metadata_guard(binding, authorize)
            return result

        return await self._caller_operation(call, authorize)

    async def close(self) -> None:
        self._closed = True
        await self._drop()
