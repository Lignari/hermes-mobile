"""End-to-end integration tests for Phase H2 StockHermesBackend through FastAPI create_app.

Spins up a real loopback mock of stock Hermes (REST + WebSocket on 127.0.0.1:<ephemeral>)
and verifies the complete Android -> Bridge -> Stock Hermes flow with zero Core patches.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket

from hermes_mobile_bridge.cli import stock_application
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.stock_control import canonical_hermes_home, stock_pc_identity
from hermes_mobile_bridge.store import Store


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


class _FakeStockHermes:
    """In-process loopback mock matching stock Hermes HEAD 2ae74bfc9b REST + WS contracts."""

    def __init__(self, home: Path):
        self.home = Path(canonical_hermes_home(home))
        self.work_home = self.home / 'profiles' / 'work'
        self.instance_id = 'stock-gw-1'
        self.authority_epoch = 1
        self.port = _free_port()
        self.origin_headers_seen: list[str] = []
        self.ws_connections: list[WebSocket] = []
        self.revision = 4
        self.conflict_once = True
        self.messages: list[dict] = [
            {'id': i + 1, 'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'Stock msg {i + 1}', 'timestamp': 1700000000 + i}
            for i in range(20)
        ]
        self.sessions: dict[str, dict] = {
            'sess-1': {
                'id': 'sess-1',
                'title': 'Alpha Chat',
                'pinned': False,
                'archived': False,
                'unread': True,
                'started_at': 1700000000,
                'last_active': 1700000100,
            }
        }
        self.valid_http_tickets: set[str] = set()
        self.valid_ws_tickets: set[str] = set()
        self.rpc_log: list[tuple[str, dict]] = []
        self.app = self._build_app()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def control_transport(self, _home: Path, req: dict, _timeout: float) -> dict:
        if req['verb'] == 'identify':
            return {
                'ok': True,
                'protocol': 1,
                'id': 1,
                'result': {
                    'instance_id': self.instance_id,
                    'runtime_protocol': 1,
                    'authority_epoch': self.authority_epoch,
                    'state': 'ready',
                    'api_origin': f'http://127.0.0.1:{self.port}',
                    'served_profiles': [
                        {'profile_id': str(self.home), 'home': str(self.home), 'name': 'default'},
                        {'profile_id': str(self.work_home), 'home': str(self.work_home), 'name': 'work'},
                    ],
                    'capabilities': ['durable-admission-v1'],
                },
            }
        if req['verb'] == 'session-ticket':
            p = req['params']
            if p['instance_id'] != self.instance_id:
                return {'ok': False, 'protocol': 1, 'error': 'stale_instance'}
            tk = f"tk-{p['purpose']}-{len(self.valid_http_tickets) + len(self.valid_ws_tickets) + 1}"
            if p['purpose'] == 'native-http':
                self.valid_http_tickets.add(tk)
            else:
                self.valid_ws_tickets.add(tk)
            return {'ok': True, 'protocol': 1, 'id': 1, 'result': {'ticket': tk, 'expires_in_seconds': 30}}
        return {'ok': False, 'protocol': 1}

    def _check_http_auth(self, request: Request) -> None:
        if 'origin' in request.headers:
            self.origin_headers_seen.append(request.headers['origin'])
            raise HTTPException(403, 'origin header forbidden')
        tk = request.headers.get('x-hermes-gateway-ticket', '')
        if tk not in self.valid_http_tickets:
            raise HTTPException(401, 'invalid ticket')

    def _build_app(self) -> FastAPI:
        app = FastAPI()

        @app.get('/api/profiles')
        async def get_profiles(request: Request):
            self._check_http_auth(request)
            return {
                'profiles': [
                    {'name': 'default', 'path': str(self.home), 'display_name': 'Default Hermes', 'is_default': True},
                    {'name': 'work', 'path': str(self.work_home), 'display_name': 'Work Profile', 'is_default': False},
                ]
            }

        @app.get('/api/sessions')
        async def get_sessions(request: Request, profile: str = 'default', limit: int = 20, offset: int = 0):
            self._check_http_auth(request)
            rows = list(self.sessions.values())[offset:offset + limit]
            return {'sessions': rows, 'total': len(self.sessions), 'limit': limit, 'offset': offset}

        @app.get('/api/profiles/projects/tree')
        async def get_projects_tree(request: Request, profile: str = 'default'):
            self._check_http_auth(request)
            return {
                'projects': [
                    {'id': 'proj-hermes', 'name': 'Hermes Mobile', 'sessions': [{'id': 'sess-1'}]},
                ],
                'active_id': None,
                'scoped_session_ids': ['sess-1'],
                'errors': [],
            }

        @app.get('/api/sessions/{session_id}/messages')
        async def get_session_messages(
            session_id: str,
            request: Request,
            profile: str = 'default',
            limit: int = 50,
            offset: int = 0,
            order: str = 'latest',
            inline_images: bool = True,
        ):
            self._check_http_auth(request)
            assert inline_images is False
            assert order == 'latest'
            total = len(self.messages)
            end = max(0, total - offset)
            start = max(0, end - limit)
            sliced = self.messages[start:end]
            return {
                'session_id': session_id,
                'profile': profile,
                'messages': sliced,
                'pagination': {'limit': limit, 'offset': offset, 'order': order, 'returned': len(sliced)},
            }

        @app.get('/api/sessions/{session_id}/mutation-snapshot')
        async def get_mutation_snapshot(session_id: str, request: Request, profile: str = 'default'):
            self._check_http_auth(request)
            return {'session_id': session_id, 'exists': True, 'revision': self.revision}

        @app.websocket('/api/ws')
        async def ws_endpoint(ws: WebSocket):
            if any(k.lower() == b'origin' for k, _ in (ws.scope.get('headers') or ())):
                self.origin_headers_seen.append('ws-origin')
                await ws.close(code=4403)
                return
            subprotocols = ws.scope.get('subprotocols') or []
            ticket = next(
                (p.removeprefix('hermes-gateway-ticket.') for p in subprotocols if p.startswith('hermes-gateway-ticket.')),
                None,
            )
            if 'hermes-gateway-v1' not in subprotocols or ticket not in self.valid_ws_tickets:
                await ws.close(code=4401)
                return
            await ws.accept(subprotocol='hermes-gateway-v1')
            self.ws_connections.append(ws)
            try:
                while True:
                    raw = await ws.receive_text()
                    msg = json.loads(raw)
                    assert msg.get('jsonrpc') == '2.0'
                    mid = msg['id']
                    method = msg['method']
                    params = msg.get('params') or {}
                    self.rpc_log.append((method, params))
                    if method == 'session.active_list':
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'sessions': [{'session_id': 'sess-1', 'status': 'working'}]}}))
                    elif method == 'session.resume':
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'id': mid,
                            'result': {
                                'session_id': params['session_id'],
                                'execution_generation': 5,
                                'execution_state': 'running',
                                'pending': [],
                                'messages': [],
                            },
                        }))
                    elif method == 'session.create':
                        sid = 'sess-created-1'
                        self.sessions[sid] = {'id': sid, 'title': params.get('title') or 'New', 'pinned': False, 'archived': False}
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'session_id': sid, 'title': params.get('title') or 'New'}}))
                    elif method == 'image.attach_bytes':
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'attached': True, 'path': '/tmp/img.png', 'mime': 'image/png'}}))
                    elif method == 'prompt.submit':
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'id': mid,
                            'result': {
                                'admission_id': 'adm-100',
                                'ref': {'session_id': params['session_id']},
                                'status': 'queued',
                                'execution_generation': 5,
                                'authority_epoch': self.authority_epoch,
                            },
                        }))
                        # Simulate live tool + approval + clarify events over stock JSON-RPC 2.0 event envelope
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'method': 'event',
                            'params': {
                                'type': 'tool.start',
                                'profile': params.get('profile', 'default'),
                                'payload': {'session_id': params['session_id'], 'tool_name': 'terminal', 'execution_generation': 5},
                            },
                        }))
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'method': 'event',
                            'params': {
                                'type': 'approval.request',
                                'profile': params.get('profile', 'default'),
                                'payload': {
                                    'session_id': params['session_id'],
                                    'prompt_id': 'apr-1',
                                    'execution_generation': 5,
                                    'tool_name': 'terminal',
                                    'command': 'ls -la',
                                    'risk': 'low',
                                },
                            },
                        }))
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'method': 'event',
                            'params': {
                                'type': 'clarify.request',
                                'profile': params.get('profile', 'default'),
                                'payload': {
                                    'session_id': params['session_id'],
                                    'prompt_id': 'clr-1',
                                    'execution_generation': 5,
                                    'question': 'Ktory wariant?',
                                    'choices': ['Opcja A', 'Opcja B'],
                                },
                            },
                        }))
                    elif method == 'prompt.receipt':
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'id': mid,
                            'result': {
                                'admission_id': params['admission_id'],
                                'ref': {'session_id': params['session_id']},
                                'status': 'terminal',
                                'outcome': 'completed',
                                'result': {'completed': True, 'final_response': 'done'},
                                'execution_generation': 5,
                                'authority_epoch': self.authority_epoch,
                            },
                        }))
                    elif method == 'approval.respond':
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'decision': params['choice']}}))
                        await ws.send_text(json.dumps({
                            'jsonrpc': '2.0',
                            'method': 'event',
                            'params': {
                                'type': 'approval.settled',
                                'profile': params.get('profile', 'default'),
                                'payload': {'session_id': params['session_id'], 'prompt_id': params['prompt_id']},
                            },
                        }))
                    elif method == 'clarify.respond':
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'answered': True}}))
                    elif method == 'session.mutate':
                        if self.conflict_once:
                            self.conflict_once = False
                            self.revision = 5
                            await ws.send_text(json.dumps({
                                'jsonrpc': '2.0',
                                'id': mid,
                                'error': {'code': 'revision_conflict', 'message': 'stale revision', 'data': {'revision': 5}},
                            }))
                        else:
                            self.revision += 1
                            sid = params['session_id']
                            if params['operation'] == 'rename':
                                self.sessions[sid]['title'] = params['payload']['title']
                            elif params['operation'] == 'sidebar':
                                self.sessions[sid]['pinned'] = params['payload']['pinned']
                            await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'revision': self.revision}}))
                    elif method == 'session.interrupt':
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {'interrupted': True}}))
                    else:
                        await ws.send_text(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': {}}))
            except Exception:
                pass

        return app

    def start(self) -> None:
        config = uvicorn.Config(self.app, host='127.0.0.1', port=self.port, log_level='error', access_log=False)
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 5.0
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.02)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)


@pytest.fixture()
def fake_stock(tmp_path):
    mock = _FakeStockHermes(tmp_path / 'hermes')
    mock.start()
    try:
        yield mock
    finally:
        mock.stop()


def _pair_and_grant(store: Store, hermes_home: Path, *, grant: bool = True) -> tuple[str, str]:
    invite = store.invite()
    pairing_id = store.request_pairing(invite, 'TestPhone')
    store.approve_pairing(pairing_id)
    done = store.poll_pairing(pairing_id, invite)
    if grant:
        store.set_local_profiles(pairing_id, pc=stock_pc_identity(hermes_home))
    return pairing_id, done['access_token']


def test_stock_backend_end_to_end_flows_and_restart_recovery(tmp_path, fake_stock):
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    _, token = _pair_and_grant(store, fake_stock.home, grant=True)
    _, ungranted_token = _pair_and_grant(store, fake_stock.home, grant=False)

    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    backend = app.state.backend
    auth = {'Authorization': f'Bearer {token}'}

    async def scenario():
        await backend.ensure_connected()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='https://hermes-test.ts.net') as client:
            # 1. Capabilities advertise local_profiles_v1 & local_profiles_write_v1
            caps_resp = await client.get('/mobile/v1/capabilities', headers=auth)
            assert caps_resp.status_code == 200
            caps = caps_resp.json()
            assert caps['connected'] is True
            assert caps['local_profiles_v1'] is True
            assert caps['local_profiles_write_v1'] is True
            assert caps['image_attachments'] is True

            # Ungranted device is refused 403 LOCAL_PROFILES_GRANT_REQUIRED
            ungranted_resp = await client.get(
                '/mobile/v1/profiles',
                headers={'Authorization': f'Bearer {ungranted_token}'},
            )
            assert ungranted_resp.status_code == 403
            assert ungranted_resp.json()['detail']['code'] == 'LOCAL_PROFILES_GRANT_REQUIRED'

            # 2. Profiles catalogue
            prof_resp = await client.get('/mobile/v1/profiles', headers=auth)
            assert prof_resp.status_code == 200
            profiles = prof_resp.json()['profiles']
            assert len(profiles) == 2
            default_ref = next(p['profile_ref'] for p in profiles if p['label'] == 'Default Hermes')
            pheaders = {**auth, 'X-Hermes-Profile-Ref': default_ref}

            # 3. Session inventory merges sessions + projects tree + active_list
            inv_resp = await client.get('/mobile/v1/sessions', headers=pheaders)
            assert inv_resp.status_code == 200
            sessions = inv_resp.json()['sessions']
            from hermes_mobile_bridge.stock_backend import _opaque_project_id

            assert sessions[0]['session_id'] == 'sess-1'
            assert sessions[0]['project_id'] == _opaque_project_id('proj-hermes')
            assert sessions[0]['project_name'] == 'Hermes Mobile'
            assert sessions[0]['state'] == 'running'

            # 4. Passive paged view (15+15) + older cursor + 409 refresh_required on head drift
            v1 = await client.get('/mobile/v1/sessions/sess-1/view?limit=15', headers=pheaders)
            assert v1.status_code == 200
            page1 = v1.json()
            assert [m['row_id'] for m in page1['messages']] == list(range(6, 21))
            assert page1['pagination']['has_older'] is True
            cursor1 = page1['pagination']['older_cursor']

            v2 = await client.get(f'/mobile/v1/sessions/sess-1/view?limit=15&cursor={cursor1}', headers=pheaders)
            assert v2.status_code == 200
            page2 = v2.json()
            assert [m['row_id'] for m in page2['messages']] == list(range(1, 6))
            assert page2['pagination']['has_older'] is False

            # New message arrives -> old cursor returns 409 refresh_required
            fake_stock.messages.append({'id': 21, 'role': 'assistant', 'content': 'New reply'})
            v_drift = await client.get(f'/mobile/v1/sessions/sess-1/view?limit=15&cursor={cursor1}', headers=pheaders)
            assert v_drift.status_code == 409
            assert v_drift.json()['detail']['code'] == 'refresh_required'

            # 5. Create session
            cr = await client.post(
                '/mobile/v1/sessions',
                headers=pheaders,
                json={'request_id': 'req-create-1', 'title': 'Nowy czat'},
            )
            assert cr.status_code == 200
            assert cr.json()['session_id'] == 'sess-created-1'

            # 6. Submit prompt (with PNG attachment) + receipt poll + live WS state (tool + approval)
            png_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00'
            up = await client.post(
                '/mobile/v1/uploads',
                headers=pheaders,
                data={'session_id': 'sess-1'},
                files={'file': ('shot.png', png_bytes, 'image/png')},
            )
            assert up.status_code == 200
            artifact_id = up.json()['artifact_id']

            sub = await client.post(
                '/mobile/v1/sessions/sess-1/submissions',
                headers=pheaders,
                json={'submission_id': 'sub-1', 'text': 'Sprawdź ten ekran', 'attachments': [artifact_id]},
            )
            assert sub.status_code == 200
            assert sub.json()['admission_id'] == 'adm-100'
            assert any(m == 'runtime.describe' for m, _ in fake_stock.rpc_log)
            assert any(m == 'image.attach_bytes' for m, _ in fake_stock.rpc_log)

            # Give WS reader a moment to ingest tool.start & approval.request
            await asyncio.sleep(0.1)
            st = await client.get('/mobile/v1/requests?session_id=sess-1', headers=pheaders)
            assert st.status_code == 200
            st_data = st.json()
            assert st_data.get('active_tool') == 'terminal'
            assert st_data.get('stage') == 'tool'
            assert any(p['prompt_id'] == 'apr-1' for p in st_data['requests'])
            assert any(p['prompt_id'] == 'clr-1' for p in st_data['requests'])

            # 7. Approval respond, clarify respond, mutate (with revision_conflict 1x retry), interrupt, receipt
            dec = await client.post(
                '/mobile/v1/requests/apr-1/decisions',
                headers=pheaders,
                json={'session_id': 'sess-1', 'execution_generation': 5, 'choice': 'once'},
            )
            assert dec.status_code == 200
            assert dec.json()['accepted'] is True

            clar = await client.post(
                '/mobile/v1/requests/clr-1/clarify',
                headers=pheaders,
                json={'session_id': 'sess-1', 'execution_generation': 5, 'answer': 'Opcja A'},
            )
            assert clar.status_code == 200
            assert clar.json()['accepted'] is True

            mut = await client.post(
                '/mobile/v1/sessions/sess-1/mutate',
                headers=pheaders,
                json={'operation': 'rename', 'title': 'Renamed Chat'},
            )
            assert mut.status_code == 200
            assert fake_stock.sessions['sess-1']['title'] == 'Renamed Chat'

            pin_mut = await client.post(
                '/mobile/v1/sessions/sess-1/mutate',
                headers=pheaders,
                json={'operation': 'sidebar', 'pinned': True},
            )
            assert pin_mut.status_code == 200
            assert fake_stock.sessions['sess-1']['pinned'] is True

            intr = await client.post(
                '/mobile/v1/sessions/sess-1/interrupt',
                headers=pheaders,
                json={'execution_generation': 5},
            )
            assert intr.status_code == 200
            assert intr.json()['stopped'] is True

            rec = await client.get('/mobile/v1/submissions/sub-1', headers=pheaders)
            assert rec.status_code == 200
            assert rec.json()['status'] in ('completed', 'terminal')
            assert rec.json()['outcome'] == 'completed'

            # 8. Gateway restart simulation -> reconnects cleanly and bumps generation
            gen_before = backend.generation
            fake_stock.instance_id = 'stock-gw-2'
            fake_stock.authority_epoch = 2
            caps_after = await client.get('/mobile/v1/capabilities', headers=auth)
            assert caps_after.status_code == 200
            assert caps_after.json()['instance_id'] == 'stock-gw-2'
            assert backend.generation > gen_before

            # Security invariant: zero Origin headers ever sent to stock Hermes
            assert fake_stock.origin_headers_seen == []
        await backend.close()

    asyncio.run(scenario())
    store.close()


def test_stock_backend_prompts_not_shadowed_by_pending_and_push_ref_has_title(tmp_path):
    """Stock Hermes puts AdmissionRecords in `pending` and real approval/clarify prompts in `prompts`."""
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry

    async def run():
        store = Store(tmp_path / 'metadata.sqlite3', 'default')
        dev, token = _pair_and_grant(store, tmp_path / 'hermes', grant=True)
        backend = StockHermesBackend(tmp_path / 'hermes')
        pref = 'lp-11111111-2222-3333-4444-555555555555'
        entry = _ProfileEntry(
            ref=pref,
            name='workspace',
            label='Workspace',
            profile_id=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
            home=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
        )
        backend._profiles[pref] = entry
        backend._profiles_by_name['workspace'] = entry
        backend._session_titles[('workspace', 'sess-1')] = 'Spring review'

        resume_calls = 0

        async def fake_ensure():
            backend._instance_id = 'inst-1'
            backend._authority_epoch = 1
            backend._api_origin = 'http://127.0.0.1:1'
            backend._ws = object()

        async def fake_rpc(method, params, *, timeout=20.0):
            nonlocal resume_calls
            assert method == 'session.resume'
            resume_calls += 1
            return {
                'running': True,
                'execution_generation': 7,
                # Non-empty submission record in `pending` MUST NOT shadow `prompts`!
                'pending': [{'admission_id': 'adm-1', 'submission_id': 'sub-1', 'status': 'running'}],
                'prompts': [
                    {
                        'kind': 'approval',
                        'prompt_id': 'apr-42',
                        'execution_generation': 7,
                        'tool_name': 'terminal',
                        'command': 'rm -rf temp_build',
                        'choices': ['once', 'deny'],
                    },
                    {
                        'kind': 'clarify',
                        'prompt_id': 'clr-9',
                        'execution_generation': 7,
                        'question': 'Ktory rozmiar?',
                        'choices': ['S', 'M', 'L'],
                    },
                ],
            }

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc

        # First call attaches and reads prompts
        st1 = await backend.state_local_profile(pref, 'sess-1', authorize=lambda: None)
        assert resume_calls == 1
        assert st1['execution_state'] == 'running'
        assert st1['execution_generation'] == 7
        by_id = {p['prompt_id']: p for p in st1['pending']}
        assert set(by_id) == {'apr-42', 'clr-9'}
        assert by_id['apr-42']['tool'] == 'terminal'
        assert by_id['apr-42']['summary'] == 'rm -rf temp_build'
        assert by_id['clr-9']['options'] == ['S', 'M', 'L']
        assert by_id['clr-9']['choices'] == ['S', 'M', 'L']

        # Second call forces refresh (never returns stale empty cache)
        await backend.state_local_profile(pref, 'sess-1', authorize=lambda: None)
        assert resume_calls == 2

        # Push ref resolution returns profile_label and chat_title
        from hermes_mobile_bridge.api import create_app

        app = create_app(store, backend, tmp_path / 'artifacts')
        nref = 'c' * 64
        app.state.remember_profile_push_ref(nref, pref, 'sess-1', 'approval', prompt_id='apr-42', device=dev)
        backend._ws_reader = None  # make local_profiles_available check via monkeypatch
        orig_prop = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                r = await client.get(f'/mobile/v1/profile-push-ref/{nref}', headers={'Authorization': f'Bearer {token}'})
                assert r.status_code == 200
                body = r.json()
                assert body['profile_label'] == 'Workspace'
                assert body['chat_title'] == 'Spring review'
                assert body['profile_ref'] == pref
                assert body['session_id'] == 'sess-1'
        finally:
            type(backend).local_profiles_available = orig_prop
            store.close()

    asyncio.run(run())


def test_project_write_receipt_maps_started_to_running():
    from hermes_mobile_bridge import local_profiles as lp

    projected = lp.project_write_receipt(
        {
            'receipt': {
                'admission_id': 'adm-started-1',
                'ref': {'session_id': 'sess-1'},
                'status': 'started',
                'execution_generation': 3,
                'authority_epoch': 112,
            },
            'session_id': 'sess-1',
            'authority_epoch': 112,
        },
        requested_session_id='sess-1',
        submission_id='sub-1',
        profile_ref='lp-11111111-2222-3333-4444-555555555555',
    )
    assert projected['status'] == 'running'
    assert projected['native_status'] == 'started'


def test_stock_backend_controls_steer_compact_and_streaming(tmp_path):
    """Verify GET/POST /controls, POST /steer, POST /compact, and live streaming_text."""
    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry

    async def run():
        store = Store(tmp_path / 'metadata.sqlite3', 'default')
        _, token = _pair_and_grant(store, tmp_path / 'hermes', grant=True)
        backend = StockHermesBackend(tmp_path / 'hermes')
        pref = 'lp-11111111-2222-3333-4444-555555555555'
        entry = _ProfileEntry(
            ref=pref,
            name='workspace',
            label='Workspace',
            profile_id=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
            home=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
        )
        backend._profiles[pref] = entry
        backend._profiles_by_name['workspace'] = entry

        state = {
            'model': 'gpt-5',
            'provider': 'openai-codex',
            'reasoning_effort': '',
            'compression_count': 0,
            'cold_stats': True,
            'require_confirm': False,
        }
        rpc_calls: list[tuple[str, dict]] = []

        async def fake_ensure():
            backend._instance_id = 'inst-1'
            backend._authority_epoch = 1
            backend._api_origin = 'http://127.0.0.1:1'
            backend._ws = object()

        async def fake_native_http(pid, method, path, *, params=None, json_body=None):
            if path.endswith('/mutation-snapshot'):
                return {'session_id': 'sess-1', 'exists': True, 'runtime_revision': 11, 'runtime_generation': 11}
            return {}

        async def fake_rpc(method, params, *, timeout=20.0):
            rpc_calls.append((method, dict(params)))
            if method == 'session.info':
                wire = 'xhigh' if state['reasoning_effort'] in ('max', 'ultra') else state['reasoning_effort']
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'reasoning_effort': state['reasoning_effort'],
                    'reasoning_effort_wire': wire,
                    'context_length': 500000,
                }
            if method == 'session.stats':
                if state['cold_stats']:
                    return {'context_tokens': 0, 'context_length': None, 'total_tokens': 0, 'compression_count': state['compression_count']}
                return {'context_tokens': 100000, 'context_length': 500000, 'total_tokens': 120000, 'compression_count': state['compression_count']}
            if method == 'slash.exec' and params.get('command') == '/usage':
                return {'type': 'exec', 'output': 'Messages: 4\nEstimated context: ~7,661 tokens\n'}
            if method == 'model.options':
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'providers': [
                        {'slug': 'anthropic', 'name': 'Anthropic', 'is_current': False, 'authenticated': True, 'models': ['claude-opus-5']},
                        {'slug': 'openai-codex', 'name': 'OpenAI Codex', 'is_current': True, 'authenticated': True, 'models': ['gpt-5', 'gpt-6.2-sol', 'gpt-6.2-astra']},
                        {'slug': 'unauth', 'name': 'Unauth', 'is_current': False, 'authenticated': False, 'models': ['secret-model']},
                    ],
                }
            if method == 'session.mutate':
                # Stock Hermes requires BOTH runtime_revision and runtime_generation fences!
                assert params['expected_revision'] == 11
                assert params['expected_generation'] == 11
                op = params['operation']
                if op == 'model':
                    if state['require_confirm'] and params['payload'].get('confirm') != 'tok-confirm-1':
                        return {
                            'status': 'confirmation_required',
                            'confirm_required': True,
                            'confirm': 'tok-confirm-1',
                            'target_model': params['payload']['model'],
                            'target_provider': params['payload']['provider'],
                            'confirm_message': 'Smaller context window warning',
                        }
                    state['model'] = params['payload']['model']
                    state['provider'] = params['payload']['provider']
                    if 'reasoning' in params['payload']:
                        state['reasoning_effort'] = params['payload']['reasoning']
                elif op == 'reasoning':
                    state['reasoning_effort'] = params['payload']['effort'] or ''
                elif op == 'compress':
                    state['compression_count'] += 1
                return {'revision': 12}
            if method == 'session.resume':
                return {'running': True, 'execution_generation': 9, 'prompts': []}
            if method == 'session.steer':
                return {'status': 'queued', 'delivered': True, 'execution_generation': params['execution_generation']}
            return {}

        backend.ensure_connected = fake_ensure
        backend._native_http = fake_native_http
        backend._ws_rpc = fake_rpc
        await fake_ensure()

        app = create_app(store, backend, tmp_path / 'artifacts')
        orig_avail = type(backend).local_profiles_available
        orig_write = type(backend).local_profiles_write_available
        type(backend).local_profiles_available = property(lambda _self: True)
        type(backend).local_profiles_write_available = property(lambda _self: True)
        headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': pref}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # 1. GET /controls on cold session falls back to /usage estimate + info.context_length and preserves empty default effort
                r = await client.get('/mobile/v1/sessions/sess-1/controls', headers=headers)
                assert r.status_code == 200
                body = r.json()
                assert body['model'] == 'gpt-5'
                assert body['reasoning_effort'] == ''
                assert body['context_tokens'] == 7661
                assert body['context_length'] == 500000
                assert body['context_estimated'] is True
                # Current provider is sorted first; suggested_models includes top 3 from current provider
                assert [p['slug'] for p in body['providers']] == ['openai-codex', 'anthropic']
                assert [s['model'] for s in body['suggested_models']] == ['gpt-5', 'gpt-6.2-sol', 'gpt-6.2-astra']

                # Warm session uses exact session.stats
                state['cold_stats'] = False
                r_warm = await client.get('/mobile/v1/sessions/sess-1/controls', headers=headers)
                assert r_warm.status_code == 200
                assert r_warm.json()['context_tokens'] == 100000
                assert r_warm.json()['context_percent'] == 20
                assert r_warm.json()['context_estimated'] is False

                # 2. POST /controls switches model + effort (1:1 ultra stays ultra, not wire xhigh)
                r2 = await client.post(
                    '/mobile/v1/sessions/sess-1/controls',
                    headers=headers,
                    json={'model': 'gpt-6.2-sol', 'provider': 'openai-codex', 'reasoning_effort': 'ultra'},
                )
                assert r2.status_code == 200
                assert r2.json()['model'] == 'gpt-6.2-sol'
                assert r2.json()['reasoning_effort'] == 'ultra'
                assert r2.json()['reasoning_effort_wire'] == 'xhigh'

                # Confirmation guard pass-through + confirm token acceptance
                state['require_confirm'] = True
                r_guard = await client.post(
                    '/mobile/v1/sessions/sess-1/controls',
                    headers=headers,
                    json={'model': 'gpt-6.2-astra', 'provider': 'openai-codex'},
                )
                assert r_guard.status_code == 200
                assert r_guard.json()['confirm_required'] is True
                assert r_guard.json()['confirm_token'] == 'tok-confirm-1'
                assert r_guard.json()['model'] == 'gpt-6.2-sol'

                r_conf = await client.post(
                    '/mobile/v1/sessions/sess-1/controls',
                    headers=headers,
                    json={'model': 'gpt-6.2-astra', 'provider': 'openai-codex', 'confirm': 'tok-confirm-1'},
                )
                assert r_conf.status_code == 200
                assert r_conf.json()['model'] == 'gpt-6.2-astra'
                state['require_confirm'] = False

                # Unknown model is rejected with 422
                r_bad = await client.post(
                    '/mobile/v1/sessions/sess-1/controls',
                    headers=headers,
                    json={'model': 'secret-model', 'provider': 'unauth'},
                )
                assert r_bad.status_code == 422

                # 3. POST /steer forwards execution_generation & text
                r3 = await client.post(
                    '/mobile/v1/sessions/sess-1/steer',
                    headers=headers,
                    json={'text': 'Focus on summary metrics', 'execution_generation': 9},
                )
                assert r3.status_code == 200
                assert r3.json()['status'] == 'queued'
                assert r3.json()['delivered'] is True

                # 4. POST /compress (and legacy /compact alias) runs session.mutate compress
                r4 = await client.post('/mobile/v1/sessions/sess-1/compress', headers=headers)
                assert r4.status_code == 200
                assert r4.json()['compacted'] is True
                assert r4.json()['compression_count'] == 1
                r4_alias = await client.post('/mobile/v1/sessions/sess-1/compact', headers=headers)
                assert r4_alias.status_code == 200
                assert r4_alias.json()['compression_count'] == 2

                # 5. Live message.delta streaming text exposed in GET /requests and cleared on turn.complete
                backend._handle_ws_event({'method': 'event', 'params': {'type': 'turn.start', 'profile': 'workspace', 'payload': {'session_id': 'sess-1'}}})
                backend._handle_ws_event({'method': 'event', 'params': {'type': 'message.delta', 'profile': 'workspace', 'payload': {'session_id': 'sess-1', 'text': 'Hello '}}})
                backend._handle_ws_event({'method': 'event', 'params': {'type': 'message.delta', 'profile': 'workspace', 'payload': {'session_id': 'sess-1', 'text': 'Alex!'}}})
                r5 = await client.get('/mobile/v1/requests?session_id=sess-1', headers=headers)
                assert r5.status_code == 200
                assert r5.json().get('streaming_text') == 'Hello Alex!'
                backend._handle_ws_event({'method': 'event', 'params': {'type': 'turn.complete', 'profile': 'workspace', 'payload': {'session_id': 'sess-1'}}})
                assert backend._live_sessions[('workspace', 'sess-1')].streaming_text == ''
        finally:
            type(backend).local_profiles_available = orig_avail
            type(backend).local_profiles_write_available = orig_write
            store.close()

    asyncio.run(run())


def test_controls_effort_nearest_fallback_and_fail_closed_on_non_effort_refusal(tmp_path: Path):
    from hermes_mobile_bridge import local_profiles as lp
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry, _RpcError

    async def run():
        home = tmp_path / 'hermes-home'
        ws = home / 'profiles' / 'workspace'
        ws.mkdir(parents=True)
        backend = StockHermesBackend(home, allow_mutations=True)
        pref = 'lp-11111111-2222-3333-4444-555555555555'
        entry = _ProfileEntry(
            ref=pref,
            name='workspace',
            label='Workspace',
            profile_id=str(ws),
            home=str(ws),
        )
        backend._profiles[pref] = entry
        backend._profiles_by_name['workspace'] = entry

        state = {
            'model': 'gpt-6.2-sol',
            'provider': 'openai-codex',
            'reasoning_effort': '',
            'refuse_efforts': {'ultra', 'max'},
            'force_busy': False,
        }
        attempted_efforts: list[str] = []
        auth_calls = 0

        def authorize():
            nonlocal auth_calls
            auth_calls += 1

        async def fake_ensure():
            backend._instance_id = 'inst-1'
            backend._authority_epoch = 1
            backend._api_origin = 'http://127.0.0.1:1'
            backend._ws = object()

        async def fake_native_http(pid, method, path, *, params=None, json_body=None):
            if path.endswith('/mutation-snapshot'):
                return {'session_id': 'sess-1', 'exists': True, 'runtime_revision': 11, 'runtime_generation': 11}
            return {}

        async def fake_rpc(method, params, *, timeout=20.0):
            if method == 'session.info':
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'reasoning_effort': state['reasoning_effort'],
                    'reasoning_effort_wire': state['reasoning_effort'],
                    'context_length': 500000,
                }
            if method == 'session.stats':
                return {'context_tokens': 1000, 'context_length': 500000, 'total_tokens': 1000, 'compression_count': 0}
            if method == 'model.options':
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'providers': [
                        {'slug': 'openai-codex', 'name': 'OpenAI Codex', 'is_current': True, 'authenticated': True, 'models': ['gpt-6.2-sol', 'gpt-6.2-astra']},
                    ],
                }
            if method == 'session.mutate':
                if state['force_busy']:
                    raise _RpcError('session_busy', 'session is busy')
                op = params['operation']
                if op == 'reasoning':
                    eff = params['payload'].get('effort')
                    attempted_efforts.append(str(eff))
                    if eff in state['refuse_efforts']:
                        raise _RpcError('invalid_params', f'unsupported reasoning effort: {eff}')
                    state['reasoning_effort'] = eff or ''
                    return {'revision': 12}
                if op == 'model':
                    eff = params['payload'].get('reasoning')
                    if eff is not None:
                        attempted_efforts.append(f'model:{eff}')
                        if eff in state['refuse_efforts']:
                            raise _RpcError('invalid_params', f'unsupported reasoning effort: {eff}')
                        state['reasoning_effort'] = eff
                    state['model'] = params['payload']['model']
                    state['provider'] = params['payload']['provider']
                    return {'revision': 13}
            return {}

        backend.ensure_connected = fake_ensure
        backend._native_http = fake_native_http
        backend._ws_rpc = fake_rpc
        await fake_ensure()

        # 1. Reasoning-only ultra -> max -> xhigh fallback
        res = await backend.update_controls_local_profile(pref, 'sess-1', reasoning_effort='ultra', authorize=authorize)
        assert attempted_efforts == ['ultra', 'max', 'xhigh']
        assert res['reasoning_effort'] == 'xhigh'
        assert res['effort_clamped'] is True
        assert res['requested_reasoning_effort'] == 'ultra'
        assert res['applied_reasoning_effort'] == 'xhigh'
        assert auth_calls >= 4

        # 2. Model + reasoning ultra -> steps down to xhigh while keeping model switch
        attempted_efforts.clear()
        res2 = await backend.update_controls_local_profile(
            pref, 'sess-1', model='gpt-6.2-astra', provider='openai-codex', reasoning_effort='ultra', authorize=authorize,
        )
        assert attempted_efforts == ['model:ultra', 'model:max', 'model:xhigh']
        assert res2['model'] == 'gpt-6.2-astra'
        assert res2['reasoning_effort'] == 'xhigh'
        assert res2['effort_clamped'] is True

        # 3. Non-effort refusal (session_busy) MUST NOT fall back (fails closed immediately)
        attempted_efforts.clear()
        state['force_busy'] = True
        with pytest.raises(lp.LocalProfilesError) as exc_info:
            await backend.update_controls_local_profile(pref, 'sess-1', reasoning_effort='ultra', authorize=authorize)
        assert exc_info.value.code == 'LOCAL_PROFILES_INVALID_REQUEST'
        assert attempted_efforts == []

    asyncio.run(run())


def test_stock_backend_skills_catalog_and_http_endpoint(tmp_path: Path):
    async def run():
        from hermes_mobile_bridge.api import create_app
        from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry, profile_ref_for_home
        from hermes_mobile_bridge.store import Store

        home = str(tmp_path / 'hermes-home')
        pref = profile_ref_for_home(home)
        backend = StockHermesBackend(home, pc_id='d' * 64)
        backend._instance_id = 'inst-sk'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:9999'
        backend._profiles = {pref: _ProfileEntry(ref=pref, name='default', label='Default', profile_id=home, home=home)}
        backend._profiles_by_name = {'default': backend._profiles[pref]}

        rpc_calls: list[tuple[str, dict]] = []

        async def fake_ensure():
            return None

        async def fake_rpc(method: str, params: dict, *, timeout: float = 20.0):
            rpc_calls.append((method, dict(params)))
            assert method == 'commands.catalog'
            return {
                'pairs': [
                    ['/help', 'Show help'],
                    ['/alpha-skill', 'Alpha workflow'],
                    ['/zebra-skill', 'Zebra workflow'],
                ],
                'skills': {
                    '/alpha-skill': {'usage': 2, 'origin': 'bundled'},
                    '/zebra-skill': {'usage': 7, 'origin': 'local'},
                },
            }

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc

        store = Store(tmp_path / 'meta.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'Phone-1')
        store.approve_pairing(dev)
        issued = store.poll_pairing(dev, inv)
        store.set_local_profiles(dev, pc='d' * 64)
        headers = {'Authorization': f"Bearer {issued['access_token']}", 'X-Hermes-Profile-Ref': pref}

        app = create_app(store, backend, tmp_path / 'artifacts')
        orig_prop = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                r = await client.get('/mobile/v1/skills?session_id=sess-1', headers=headers)
                assert r.status_code == 200
                body = r.json()
                assert body['profile_ref'] == pref
                assert body['count'] == 2
                # Sorted by usage desc, then name asc
                assert [s['command'] for s in body['skills']] == ['/zebra-skill', '/alpha-skill']
                assert body['skills'][0]['description'] == 'Zebra workflow'
                assert body['skills'][0]['origin'] == 'local'
                assert rpc_calls == [('commands.catalog', {'profile': 'default', 'session_id': 'sess-1'})]

                # Missing profile header is refused
                r_no_prof = await client.get('/mobile/v1/skills', headers={'Authorization': f"Bearer {issued['access_token']}"})
                assert r_no_prof.status_code == 409
        finally:
            type(backend).local_profiles_available = orig_prop
            store.close()

    asyncio.run(run())


def test_stock_backend_read_view_passes_include_compacted_and_discovers_media_and_nested_roots(tmp_path):
    """_read_view must pass include_compacted=true on head+page calls; media & nested project roots discovered."""
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _extract_project_roots

    proj_a = tmp_path / 'proj_a'
    repo_b = tmp_path / 'repo_b'
    wt_c = tmp_path / 'wt_c'
    for d in (proj_a, repo_b, wt_c):
        d.mkdir(parents=True, exist_ok=True)
    extracted = _extract_project_roots({
        'projects': [
            {
                'path': str(proj_a),
                'repos': [
                    {
                        'cwd': str(repo_b),
                        'groups': [
                            {'worktrees': [{'workspace': str(wt_c)}]},
                        ],
                    },
                ],
            },
        ],
    })
    assert extracted == [proj_a, repo_b, wt_c]

    async def run():
        home = tmp_path / 'hermes_home'
        home.mkdir(parents=True, exist_ok=True)
        backend = StockHermesBackend(home)
        backend._instance_id = 'inst-1'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:1'

        calls: list[tuple[str, dict]] = []

        async def fake_native_http(pid, method, path, *, params=None, json_body=None):
            calls.append((path, dict(params or {})))
            if path == '/api/profiles':
                return {'profiles': [{'name': 'default', 'label': 'Default', 'hermes_home': str(home), 'profile_id': str(home)}]}
            if path == '/api/profiles/projects/tree':
                return {'projects': [{'path': str(proj_a), 'repos': [{'cwd': str(repo_b)}]}]}
            if path.endswith('/messages'):
                off = int((params or {}).get('offset', 0))
                lim = int((params or {}).get('limit', 15))
                if lim == 1 and off == 0:
                    return {'messages': [{'id': 20, 'role': 'assistant', 'content': 'msg 20'}]}
                if off == 0:
                    return {
                        'messages': [
                            {'id': i, 'role': 'user' if i % 2 else 'assistant', 'content': f'msg {i}'}
                            for i in range(1, 21)
                        ],
                    }
                return {
                    'messages': [
                        {'id': i, 'role': 'user' if i % 2 else 'assistant', 'content': f'msg {i}'}
                        for i in range(1, 6)
                    ],
                }
            return {}

        backend._native_http = fake_native_http
        await backend._refresh_profiles([
            {'name': 'default', 'label': 'Default', 'home': str(home), 'profile_id': str(home)},
        ])
        pref = next(iter(backend._profiles))
        entry = backend._profiles[pref]

        media_roots = backend.discovered_profile_media_roots()[pref]
        assert (home / 'screenshots') in media_roots
        assert (home / 'cache') in media_roots
        ws_roots = backend.discovered_profile_workspace_roots()[pref]
        assert proj_a in ws_roots and repo_b in ws_roots

        page1 = await backend._read_view(entry, session_id='sess-c', limit=15, cursor=None)
        older_cursor = page1['pagination']['older_cursor']
        assert older_cursor is not None
        page2 = await backend._read_view(entry, session_id='sess-c', limit=15, cursor=older_cursor)
        assert len(page2['messages']) == 5

        msg_calls = [p for path, p in calls if path.endswith('/messages')]
        assert len(msg_calls) == 3  # page1 + head_resp for page2 + page2
        assert all(p.get('include_compacted') == 'true' for p in msg_calls)

    asyncio.run(run())


def test_stock_backend_hermes_1_0_canonical_contracts_and_events(tmp_path):
    """Verify Hermes 1.0 PromptResponseResult, CanonicalSessionHandle, redirected steer, omit_messages, and 1.0 events."""
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry, _RpcError

    async def run():
        home = tmp_path / 'hermes10'
        home.mkdir()
        backend = StockHermesBackend(home)
        pref = 'lp-11111111-2222-3333-4444-555555555555'
        entry = _ProfileEntry(ref=pref, name='default', label='Default', profile_id=str(home), home=str(home))
        backend._profiles[pref] = entry
        backend._profiles_by_name['default'] = entry

        rpc_calls: list[tuple[str, dict]] = []
        reject_omit_once = {'active': True}

        async def fake_ensure():
            backend._instance_id = 'inst-10'
            backend._authority_epoch = 1
            backend._api_origin = 'http://127.0.0.1:1'
            backend._ws = object()

        async def fake_rpc(method, params, *, timeout=20.0):
            rpc_calls.append((method, dict(params)))
            if method == 'session.resume':
                if params.get('omit_messages') is True and reject_omit_once['active']:
                    reject_omit_once['active'] = False
                    raise _RpcError(4001, 'invalid_params')
                return {
                    'running': True,
                    'execution_generation': 4,
                    'prompts': [
                        {'kind': 'approval', 'prompt_id': 'apr-1', 'execution_generation': 4, 'choices': ['once', 'deny']},
                        {'kind': 'clarify', 'prompt_id': 'clr-1', 'execution_generation': 4, 'question': 'Pick?', 'choices': ['A', 'B']},
                    ],
                }
            if method == 'approval.respond':
                return {'status': 'resolved', 'prompt_id': params['prompt_id']}
            if method == 'clarify.respond':
                if params.get('answer') == 'STALE':
                    return {'status': 'already_resolved', 'prompt_id': params['prompt_id']}
                return {'status': 'resolved', 'prompt_id': params['prompt_id']}
            if method == 'session.steer':
                return {
                    'status': 'redirected',
                    'text': params['text'],
                    'execution_generation': params['execution_generation'],
                    'authority_epoch': 1,
                }
            if method == 'session.interrupt':
                return {
                    'ref': {'profile_id': str(home), 'session_id': params['session_id']},
                    'instance_id': 'inst-10',
                    'authority_epoch': 1,
                    'revision': 9,
                    'execution_generation': 4,
                    'execution_state': 'running' if params.get('execution_generation') == 99 else 'idle',
                }
            return {}

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc
        await fake_ensure()
        noop = lambda: None

        # 1. approval.respond returning Hermes 1.0 PromptResponseResult (status=resolved)
        dec = await backend.decide_local_profile(pref, 'sess-10', 4, 'apr-1', 'once', authorize=noop)
        assert dec['accepted'] is True
        # First resume sent omit_messages=True, fell back cleanly on 4001, second call uses omit_messages=True
        resume_params = [p for m, p in rpc_calls if m == 'session.resume']
        assert resume_params[0].get('omit_messages') is True
        assert 'omit_messages' not in resume_params[1]

        # 2. clarify.respond: resolved -> accepted=True; already_resolved -> fail-closed STALE_PROMPT
        from hermes_mobile_bridge import local_profiles as lp
        clr = await backend.clarify_local_profile(pref, 'sess-10', 4, 'clr-1', 'A', authorize=noop)
        assert clr['accepted'] is True
        with pytest.raises(lp.LocalProfilesError) as stale_exc:
            await backend.clarify_local_profile(pref, 'sess-10', 4, 'clr-1', 'STALE', authorize=noop)
        assert stale_exc.value.code == 'LOCAL_PROFILES_STALE_PROMPT'

        # 3. session.steer returning Hermes 1.0 status='redirected' without delivered key
        st = await backend.steer_local_profile(pref, 'sess-10', 'zmien kierunek', 4, authorize=noop)
        assert st['status'] == 'redirected'
        assert st['delivered'] is True

        # 4. session.interrupt returning Hermes 1.0 CanonicalSessionHandle: running -> stopped=False, idle -> stopped=True + clears pending
        intr_run = await backend.interrupt_local_profile(pref, 'sess-10', 99, authorize=noop)
        assert intr_run['stopped'] is False
        backend._live_sessions[('default', 'sess-10')].pending['stale-p'] = {'prompt_id': 'stale-p'}
        intr = await backend.interrupt_local_profile(pref, 'sess-10', 4, authorize=noop)
        assert intr['stopped'] is True
        assert backend._live_sessions[('default', 'sess-10')].execution_state == 'idle'
        assert 'stale-p' not in backend._live_sessions[('default', 'sess-10')].pending

        # 5. WS event with explicit profile_id routes strictly to that profile (never bleeds into default)
        other_home = tmp_path / 'hermes10' / 'profiles' / 'work'
        other_home.mkdir(parents=True)
        other_entry = _ProfileEntry(ref='lp-22222222-2222-3333-4444-555555555555', name='work', label='Work', profile_id=str(other_home), home=str(other_home))
        backend._profiles[other_entry.ref] = other_entry
        backend._profiles_by_name['work'] = other_entry
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'session.title', 'session_id': 'sess-w', 'profile_id': str(other_home), 'title': 'Work Title'}})
        assert backend._session_titles.get(('work', 'sess-w')) == 'Work Title'
        assert ('default', 'sess-w') not in backend._session_titles

        # 5. Hermes 1.0 live events
        backend._skills_cache[('default', 'sess-10')] = (9999999999.0, [{'command': '/old'}])
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'skills.changed', 'profile': 'default'}})
        assert ('default', 'sess-10') not in backend._skills_cache

        backend._handle_ws_event({'method': 'event', 'params': {'type': 'message.start', 'session_id': 'sess-10', 'profile': 'default'}})
        assert backend._live_sessions[('default', 'sess-10')].execution_state == 'running'
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'thinking.delta', 'session_id': 'sess-10', 'profile': 'default'}})
        assert backend._live_sessions[('default', 'sess-10')].stage == 'thinking'
        backend._live_sessions[('default', 'sess-10')].pending['p-cancel'] = {'prompt_id': 'p-cancel'}
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'approval.cancelled', 'session_id': 'sess-10', 'profile': 'default', 'prompt_id': 'p-cancel'}})
        assert 'p-cancel' not in backend._live_sessions[('default', 'sess-10')].pending
        backend._live_sessions[('default', 'sess-10')].pending['r-cancel'] = {'prompt_id': 'r-cancel'}
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'request.cancel', 'session_id': 'sess-10', 'profile': 'default', 'id': 'r-cancel'}})
        assert 'r-cancel' not in backend._live_sessions[('default', 'sess-10')].pending
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'session.title', 'session_id': 'sess-10', 'profile': 'default', 'title': 'Nowy tytul 1.0'}})
        assert backend._session_titles[('default', 'sess-10')] == 'Nowy tytul 1.0'
        backend._handle_ws_event({'method': 'event', 'params': {'type': 'session.reclaimed', 'session_id': 'sess-10', 'profile': 'default'}})
        assert backend._live_sessions[('default', 'sess-10')].attached is False

    asyncio.run(run())


def test_controls_desktop_visible_models_and_force_refresh_query(tmp_path: Path):
    """Verify Desktop ui-preferences visible-models projection, symlink refusal, and ?refresh=1 cache bypass."""
    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.stock_backend import (
        StockHermesBackend,
        _ProfileEntry,
        profile_ref_for_home,
    )
    from hermes_mobile_bridge.store import Store

    async def run():
        home = tmp_path / 'hermes-home'
        home.mkdir(parents=True)
        prefs_file = home / 'ui-preferences.json'
        prefs_file.write_text(
            json.dumps({
                'version': 1,
                'revision': 5,
                'values': {
                    'hermes.desktop.visible-models': json.dumps([
                        'nous::',
                        'xai::',
                        'openai-codex::gpt-6.2-astra',
                        'anthropic::claude-fable-5-2',
                        'openai-codex::removed-model',
                        'openai-codex::gpt-6.2-astra',
                    ]),
                },
            }),
            encoding='utf-8',
        )
        pref = profile_ref_for_home(str(home))
        backend = StockHermesBackend(home, pc_id='c' * 64)
        entry = _ProfileEntry(ref=pref, name='default', label='Default', profile_id=str(home), home=str(home))
        backend._profiles = {pref: entry}
        backend._profiles_by_name = {'default': entry}
        backend._instance_id = 'inst-vm'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:9998'
        backend._ws = object()

        state = {'include_ollama': False, 'options_calls': 0}

        async def fake_ensure():
            return None

        async def fake_rpc(method: str, params: dict, *, timeout: float = 20.0):
            if method == 'session.info':
                return {'model': 'gpt-6.2-astra', 'provider': 'openai-codex', 'reasoning_effort': '', 'context_length': 272000}
            if method == 'session.stats':
                return {'context_tokens': 1200, 'context_length': 272000, 'total_tokens': 1200, 'compression_count': 0}
            if method == 'model.options':
                state['options_calls'] += 1
                provs = [
                    {
                        'slug': 'openai-codex',
                        'name': 'OpenAI Codex',
                        'is_current': True,
                        'authenticated': True,
                        'models': ['gpt-6.2-astra', 'gpt-6.2-sol'],
                    },
                    {
                        'slug': 'anthropic',
                        'name': 'Anthropic',
                        'is_current': False,
                        'authenticated': True,
                        'models': ['claude-fable-5-2', 'claude-opus-5'],
                    },
                ]
                if state['include_ollama']:
                    provs.append({
                        'slug': 'ollama-local',
                        'name': 'Ollama',
                        'is_current': False,
                        'authenticated': True,
                        'models': ['qwen3:4b'],
                    })
                return {'model': 'gpt-6.2-astra', 'provider': 'openai-codex', 'providers': provs}
            return {}

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc

        store = Store(tmp_path / 'meta.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'Phone-VM')
        store.approve_pairing(dev)
        issued = store.poll_pairing(dev, inv)
        store.set_local_profiles(dev, pc='c' * 64)
        headers = {'Authorization': f"Bearer {issued['access_token']}", 'X-Hermes-Profile-Ref': pref}

        app = create_app(store, backend, tmp_path / 'artifacts')
        orig_prop = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # 1. Reads Desktop visible_models (order preserved, deduped, unknown filtered) & scopes hidden_providers
                r1 = await client.get('/mobile/v1/sessions/sess-1/controls', headers=headers)
                assert r1.status_code == 200
                b1 = r1.json()
                assert b1['desktop_visible_customized'] is True
                assert b1['visible_models'] == ['openai-codex::gpt-6.2-astra', 'anthropic::claude-fable-5-2']
                # Providers not in this profile's authenticated catalog ('nous', 'xai') must not leak
                assert b1['hidden_providers'] == []
                assert [p['slug'] for p in b1['providers']] == ['openai-codex', 'anthropic']
                assert state['options_calls'] == 1

                # 2. Within TTL, normal GET uses cache; ?refresh=1 bypasses cache and discovers Ollama
                state['include_ollama'] = True
                r_cached = await client.get('/mobile/v1/sessions/sess-1/controls', headers=headers)
                assert r_cached.status_code == 200
                assert [p['slug'] for p in r_cached.json()['providers']] == ['openai-codex', 'anthropic']
                assert state['options_calls'] == 1

                r_ref = await client.get('/mobile/v1/sessions/sess-1/controls?refresh=1', headers=headers)
                assert r_ref.status_code == 200
                assert [p['slug'] for p in r_ref.json()['providers']] == ['openai-codex', 'anthropic', 'ollama-local']
                assert state['options_calls'] == 2

                # 3. Invalid query params rejected with 422
                r_bad1 = await client.get('/mobile/v1/sessions/sess-1/controls?foo=bar', headers=headers)
                assert r_bad1.status_code == 422
                r_bad2 = await client.get('/mobile/v1/sessions/sess-1/controls?refresh=maybe', headers=headers)
                assert r_bad2.status_code == 422

                # 4. Symlinked ui-preferences.json is ignored safely
                outside = tmp_path / 'outside.json'
                outside.write_text(prefs_file.read_text(encoding='utf-8'), encoding='utf-8')
                prefs_file.unlink()
                try:
                    prefs_file.symlink_to(outside)
                except OSError:
                    pass
                else:
                    assert backend._read_desktop_visible_models() == (False, [], [])
        finally:
            type(backend).local_profiles_available = orig_prop
            store.close()

    asyncio.run(run())


def test_controls_context_breakdown_and_bidirectional_visibility_sync(tmp_path: Path):
    """Verify session.context_breakdown fixes cold-session context size and POST /controls syncs ui-preferences.json."""
    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.stock_backend import (
        StockHermesBackend,
        _ProfileEntry,
        profile_ref_for_home,
    )
    from hermes_mobile_bridge.store import Store

    async def run():
        home = tmp_path / 'hermes-home'
        home.mkdir(parents=True)
        prefs_file = home / 'ui-preferences.json'
        prefs_file.write_text(
            json.dumps({
                'version': 1,
                'generation': 'gen-abc123',
                'revision': 6,
                'values': {
                    'hermes.desktop.theme': 'dark',
                    'hermes.desktop.visible-models': json.dumps([
                        'xai::',
                        'openai-codex::gpt-6.2-astra',
                        'anthropic::claude-fable-5-2',
                    ]),
                    'hermes.desktop.known-models': json.dumps(['openai-codex::gpt-6.2-astra']),
                },
            }),
            encoding='utf-8',
        )
        pref = profile_ref_for_home(str(home))
        backend = StockHermesBackend(home, pc_id='e' * 64, allow_mutations=True)
        entry = _ProfileEntry(ref=pref, name='default', label='Default', profile_id=str(home), home=str(home))
        backend._profiles = {pref: entry}
        backend._profiles_by_name = {'default': entry}
        backend._instance_id = 'inst-sync'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:9997'
        backend._ws = object()

        state = {'model': 'gpt-6.2-astra', 'provider': 'openai-codex'}

        async def fake_ensure():
            return None

        async def fake_native_http(pid, method, path, *, params=None, json_body=None):
            if path.endswith('/mutation-snapshot'):
                return {'session_id': 'sess-main', 'exists': True, 'runtime_revision': 3, 'runtime_generation': 3}
            return {}

        async def fake_rpc(method: str, params: dict, *, timeout: float = 20.0):
            if method == 'session.info':
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'reasoning_effort': 'max',
                    'usage': {'total': 48021967},
                }
            if method == 'session.stats':
                # Cold/idle Hermes 1.0 session returns zeroed stats
                return {
                    'context_tokens': 0,
                    'last_prompt_tokens': 0,
                    'context_length': None,
                    'total_tokens': 0,
                    'compression_count': 0,
                }
            if method == 'session.context_breakdown':
                return {
                    'context_used': 105404,
                    'context_max': 272000,
                    'context_percent': 39,
                    'context_estimated': False,
                    'context_source': 'provider_usage',
                    'estimated_total': 128101,
                }
            if method == 'slash.exec':
                return {'output': 'Estimated context: ~25,500 tokens'}
            if method == 'model.options':
                return {
                    'model': state['model'],
                    'provider': state['provider'],
                    'providers': [
                        {'slug': 'openai-codex', 'name': 'OpenAI Codex', 'is_current': True, 'authenticated': True, 'models': ['gpt-6.2-astra', 'gpt-6.2-sol']},
                        {'slug': 'anthropic', 'name': 'Anthropic', 'is_current': False, 'authenticated': True, 'models': ['claude-fable-5-2', 'claude-opus-5']},
                        {'slug': 'xai', 'name': 'xAI', 'is_current': False, 'authenticated': True, 'models': ['grok-4.7']},
                        {'slug': 'ollama-local', 'name': 'Ollama', 'is_current': False, 'authenticated': True, 'models': ['qwen3:4b']},
                    ],
                }
            if method == 'session.mutate' and params.get('operation') == 'model':
                state['model'] = params['payload']['model']
                state['provider'] = params['payload']['provider']
                return {'revision': 4}
            return {}

        backend.ensure_connected = fake_ensure
        backend._native_http = fake_native_http
        backend._ws_rpc = fake_rpc

        store = Store(tmp_path / 'meta.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'Phone-Sync')
        store.approve_pairing(dev)
        issued = store.poll_pairing(dev, inv)
        store.set_local_profiles(dev, pc='e' * 64)
        headers = {'Authorization': f"Bearer {issued['access_token']}", 'X-Hermes-Profile-Ref': pref}

        app = create_app(store, backend, tmp_path / 'artifacts')
        orig_avail = type(backend).local_profiles_available
        orig_write = type(backend).local_profiles_write_available
        type(backend).local_profiles_available = property(lambda _self: True)
        type(backend).local_profiles_write_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # 1. Cold session uses session.context_breakdown (105404/272000 = 39%) instead of /usage (~25.5k)
                r0 = await client.get('/mobile/v1/sessions/sess-main/controls', headers=headers)
                assert r0.status_code == 200
                b0 = r0.json()
                assert b0['context_tokens'] == 105404
                assert b0['context_length'] == 272000
                assert b0['context_percent'] == 39
                assert b0['context_estimated'] is False
                assert b0['total_tokens'] == 48021967
                assert b0['visible_models_sync'] is True

                # 2. Removing last Anthropic model writes anthropic:: sentinel, bumps revision, preserves theme & generation
                r_rem = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'visibility_action': 'remove',
                        'visibility_provider': 'anthropic',
                        'visibility_model': 'claude-fable-5-2',
                    },
                )
                assert r_rem.status_code == 200
                b_rem = r_rem.json()
                assert b_rem['visible_models'] == ['openai-codex::gpt-6.2-astra']
                assert 'anthropic' in b_rem['hidden_providers']
                doc_after_rem = json.loads(prefs_file.read_text(encoding='utf-8'))
                assert doc_after_rem['generation'] == 'gen-abc123'
                assert doc_after_rem['revision'] == 7
                assert doc_after_rem['values']['hermes.desktop.theme'] == 'dark'
                vis_after_rem = json.loads(doc_after_rem['values']['hermes.desktop.visible-models'])
                assert 'anthropic::' in vis_after_rem
                assert 'anthropic::claude-fable-5-2' not in vis_after_rem
                known_after_rem = json.loads(doc_after_rem['values']['hermes.desktop.known-models'])
                assert 'anthropic::claude-fable-5-2' in known_after_rem

                # 3. Adding xai::grok-4.7 clears xai:: sentinel and adds only grok-4.7
                r_add = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'visibility_action': 'add',
                        'visibility_provider': 'xai',
                        'visibility_model': 'grok-4.7',
                    },
                )
                assert r_add.status_code == 200
                b_add = r_add.json()
                assert 'xai::grok-4.7' in b_add['visible_models']
                assert 'xai' not in b_add['hidden_providers']
                doc_after_add = json.loads(prefs_file.read_text(encoding='utf-8'))
                assert doc_after_add['revision'] == 8

                # 4. Atomic add-and-use switches model AND adds ollama-local::qwen3:4b in one POST
                r_both = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'model': 'qwen3:4b',
                        'provider': 'ollama-local',
                        'visibility_action': 'add',
                        'visibility_provider': 'ollama-local',
                        'visibility_model': 'qwen3:4b',
                    },
                )
                assert r_both.status_code == 200
                b_both = r_both.json()
                assert b_both['model'] == 'qwen3:4b'
                assert b_both['provider'] == 'ollama-local'
                assert 'ollama-local::qwen3:4b' in b_both['visible_models']

                # 5. Unknown model on visibility add is rejected with 422
                r_bad = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'visibility_action': 'add',
                        'visibility_provider': 'ollama-local',
                        'visibility_model': 'nonexistent-model',
                    },
                )
                assert r_bad.status_code == 422

                # 6. Partial visibility fields without visibility_action rejected (422)
                r_partial = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={'visibility_provider': 'ollama-local', 'visibility_model': 'qwen3:4b'},
                )
                assert r_partial.status_code == 422

                # 7. Remove on unknown provider rejected (422) and "::" in model rejected (422)
                r_rem_unknown = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={'visibility_action': 'remove', 'visibility_provider': 'ghost-prov', 'visibility_model': 'm1'},
                )
                assert r_rem_unknown.status_code == 422
                r_bad_sep = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={'visibility_action': 'remove', 'visibility_provider': 'openai-codex', 'visibility_model': 'bad::model'},
                )
                assert r_bad_sep.status_code == 422

                # 8. Combined POST with invalid model does NOT mutate ui-preferences.json
                rev_before = json.loads(prefs_file.read_text(encoding='utf-8'))['revision']
                r_comb_bad = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'model': 'does-not-exist',
                        'provider': 'openai-codex',
                        'visibility_action': 'add',
                        'visibility_provider': 'openai-codex',
                        'visibility_model': 'gpt-6.2-sol',
                    },
                )
                assert r_comb_bad.status_code == 422
                assert json.loads(prefs_file.read_text(encoding='utf-8'))['revision'] == rev_before

                # 9. Preserves extra top-level keys & non-string values in ui-preferences.json
                doc_extra = json.loads(prefs_file.read_text(encoding='utf-8'))
                doc_extra['custom_top'] = {'keep': True}
                doc_extra['values']['hermes.desktop.numeric'] = 42
                prefs_file.write_text(json.dumps(doc_extra), encoding='utf-8')
                r_preserve = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={'visibility_action': 'add', 'visibility_provider': 'openai-codex', 'visibility_model': 'gpt-6.2-sol'},
                )
                assert r_preserve.status_code == 200
                doc_after = json.loads(prefs_file.read_text(encoding='utf-8'))
                assert doc_after.get('custom_top') == {'keep': True}
                assert doc_after['values'].get('hermes.desktop.numeric') == 42

                # 10. GET /controls?refresh=1 rate-limited after 10 requests
                for _ in range(10):
                    ok_r = await client.get('/mobile/v1/sessions/sess-main/controls?refresh=1', headers=headers)
                    assert ok_r.status_code == 200
                r_rl = await client.get('/mobile/v1/sessions/sess-main/controls?refresh=1', headers=headers)
                assert r_rl.status_code == 429

                # 11. Combined POST with model + visibility_action=remove rejected upfront (422) before session.mutate
                prev_model = state['model']
                r_comb_rem = await client.post(
                    '/mobile/v1/sessions/sess-main/controls',
                    headers=headers,
                    json={
                        'model': 'gpt-6.2-astra',
                        'provider': 'openai-codex',
                        'visibility_action': 'remove',
                        'visibility_provider': 'anthropic',
                        'visibility_model': 'claude-fable-5-2',
                    },
                )
                assert r_comb_rem.status_code == 422
                assert state['model'] == prev_model

                # 12. Combined POST with valid model + visibility_action=add returns 200 + visibility_sync_error=True if prefs write fails
                orig_write_vis = backend._write_desktop_visible_model
                def _boom(*_a, **_kw):
                    raise OSError('disk full')
                backend._write_desktop_visible_model = _boom
                try:
                    r_partial_ok = await client.post(
                        '/mobile/v1/sessions/sess-main/controls',
                        headers=headers,
                        json={
                            'model': 'gpt-6.2-astra',
                            'provider': 'openai-codex',
                            'visibility_action': 'add',
                            'visibility_provider': 'openai-codex',
                            'visibility_model': 'gpt-6.2-astra',
                        },
                    )
                    assert r_partial_ok.status_code == 200
                    body_partial = r_partial_ok.json()
                    assert body_partial['model'] == 'gpt-6.2-astra'
                    assert body_partial.get('visibility_sync_error') is True
                finally:
                    backend._write_desktop_visible_model = orig_write_vis
        finally:
            type(backend).local_profiles_available = orig_avail
            type(backend).local_profiles_write_available = orig_write
            store.close()

    asyncio.run(run())


def test_r3_security_hardening_paths_locks_and_rpc_contracts(tmp_path):
    """Regression suite for v0.5.0-delta-r3 security fixes in stock_backend.py."""
    import asyncio
    import json
    import os
    import time

    from hermes_mobile_bridge import local_profiles as lp
    from hermes_mobile_bridge import stock_backend as sb
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry

    # 1. Mixed-slash UNC rejected before lstat() & single consolidated _has_reparse_in_chain
    assert sb._is_unc_or_device_path('/\\host\\share\\dir') is True
    assert sb._is_unc_or_device_path('\\/host/share/dir') is True
    assert sb._has_reparse_in_chain(sb.Path('/\\host\\share\\dir')) is True
    assert sb._is_unc_or_device is sb._is_unc_or_device_path

    # 2. _is_pid_alive rejects bool and PID > 0x7FFFFFFF
    assert sb._is_pid_alive(True) is False
    assert sb._is_pid_alive(0x80000000) is False
    assert sb._is_pid_alive(os.getpid()) is True

    # 3. Raw hermes_home with '..' rejected by _ui_preferences_root() even after canonicalization
    home = tmp_path / 'hermes_r3'
    home.mkdir()
    traversal_home = str(home / 'sub' / '..')
    backend_trav = StockHermesBackend(traversal_home)
    with pytest.raises(lp.LocalProfilesError) as trav_exc:
        backend_trav._ui_preferences_root()
    assert trav_exc.value.code == 'LOCAL_PROFILES_INVALID_REQUEST'

    # 4. Strict version: true rejected; missing values & corrupt visible-models trigger .corrupt-* backup
    backend = StockHermesBackend(home)
    pref_file = home / 'ui-preferences.json'
    pref_file.write_text(json.dumps({'version': True, 'revision': 1, 'values': {}}), encoding='utf-8')
    assert backend._read_desktop_visible_models() == (False, [], [])
    providers = [{'slug': 'openai-codex', 'models': ['gpt-6.2-astra'], 'featured_models': ['gpt-6.2-astra']}]
    with pytest.raises(lp.LocalProfilesError):
        backend._write_desktop_visible_model('add', 'openai-codex', 'gpt-6.2-astra', providers, authorize=lambda: None)

    pref_file.write_text(json.dumps({'version': 1, 'revision': 2, 'values': {'hermes.desktop.visible-models': '{not-json'}}), encoding='utf-8')
    backend._write_desktop_visible_model('add', 'openai-codex', 'gpt-6.2-astra', providers, authorize=lambda: None)
    backups = list(home.glob('ui-preferences.json.corrupt-*'))
    assert len(backups) == 1

    # 5. _break_stale_lock fails closed on oversized (>128 B) owner_file (must NOT break lock)
    lock_dir = home / 'ui-preferences.json.lock'
    lock_dir.mkdir()
    owner_file = lock_dir / 'owner'
    owner_file.write_bytes(b'999999-' + b'x' * 200)
    old_ts = time.time() - 60
    os.utime(lock_dir, (old_ts, old_ts))
    with pytest.raises(lp.LocalProfilesError):
        backend._write_desktop_visible_model('add', 'openai-codex', 'gpt-6.2-astra', providers, authorize=lambda: None)
    assert lock_dir.is_dir() and owner_file.is_file()
    owner_file.unlink()
    lock_dir.rmdir()

    # 6. RPC contracts: approval already_resolved, interrupt stale gen/identity, WS event routing, single-flight refresh
    async def run_rpc_checks():
        pref1 = 'lp-11111111-2222-3333-4444-555555555551'
        pref2 = 'lp-11111111-2222-3333-4444-555555555552'
        other_home = tmp_path / 'hermes_r3_other'
        other_home.mkdir()
        e1 = _ProfileEntry(ref=pref1, name='default', label='Default', profile_id=str(home), home=str(home))
        e2 = _ProfileEntry(ref=pref2, name='work', label='Work', profile_id=str(other_home), home=str(other_home))
        backend._profiles = {pref1: e1, pref2: e2}
        backend._profiles_by_name = {'default': e1, 'work': e2}
        backend._instance_id = 'inst-r3'
        backend._authority_epoch = 7
        backend._api_origin = 'http://127.0.0.1:1'
        backend._ws = object()

        async def fake_ensure():
            return None

        model_opt_calls = {'n': 0}

        async def fake_rpc(method, params, *, timeout=20.0):
            if method == 'session.resume':
                return {
                    'running': True,
                    'execution_generation': 5,
                    'prompts': [
                        {'kind': 'approval', 'prompt_id': 'apr-r3', 'execution_generation': 5, 'choices': ['once', 'deny']},
                    ],
                }
            if method == 'approval.respond':
                # Even with matching decision, already_resolved must fail closed as STALE_PROMPT
                return {'status': 'already_resolved', 'prompt_id': params['prompt_id'], 'decision': params['choice']}
            if method == 'session.interrupt':
                if params['session_id'] == 'sess-wrong-inst':
                    return {'ok': True, 'instance_id': 'other-inst', 'authority_epoch': 7}
                # Late/stale response from gen 3 while live is at gen 5
                return {
                    'ref': {'profile_id': str(home), 'session_id': params['session_id']},
                    'instance_id': 'inst-r3',
                    'authority_epoch': 7,
                    'execution_generation': 3,
                    'execution_state': 'idle',
                }
            if method == 'model.options':
                model_opt_calls['n'] += 1
                await asyncio.sleep(0.05)
                return {
                    'model': 'gpt-6.2-astra',
                    'provider': 'openai-codex',
                    'providers': [{'slug': 'openai-codex', 'name': 'OpenAI', 'is_current': True, 'authenticated': True, 'models': ['gpt-6.2-astra']}],
                }
            return {}

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc
        noop = lambda: None

        # decide_local_profile rejects already_resolved even with matching decision
        with pytest.raises(lp.LocalProfilesError) as dec_exc:
            await backend.decide_local_profile(pref1, 'sess-r3', 5, 'apr-r3', 'once', authorize=noop)
        assert dec_exc.value.code == 'LOCAL_PROFILES_STALE_PROMPT'

        # interrupt_local_profile validates instance_id BEFORE legacy ok=True shortcut
        with pytest.raises(lp.LocalProfilesError) as inst_exc:
            await backend.interrupt_local_profile(pref1, 'sess-wrong-inst', 5, authorize=noop)
        assert inst_exc.value.code == 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'

        # interrupt_local_profile stale generation (< live.execution_generation) must NOT roll back or clear pending
        live = backend._live_sessions[('default', 'sess-r3')]
        live.execution_generation = 5
        live.execution_state = 'running'
        live.pending['apr-r3'] = {'prompt_id': 'apr-r3', 'kind': 'approval', 'execution_generation': 5}
        intr = await backend.interrupt_local_profile(pref1, 'sess-r3', 5, authorize=noop)
        assert intr['stopped'] is False
        assert live.execution_generation == 5
        assert 'apr-r3' in live.pending

        # _handle_ws_event drops malformed profile_id without raising, and refuses ambiguous default fallback in multi-profile
        backend._handle_ws_event({'event': 'turn.start', 'session_id': 'sess-bad', 'profile_id': 'bad\x00id'})
        backend._handle_ws_event({'event': 'turn.start', 'session_id': 'sess-ambig'})
        assert ('default', 'sess-ambig') not in backend._live_sessions
        backend._handle_ws_event({'event': 'turn.start', 'session_id': 'sess-unknown', 'profile': 'ghost'})
        assert ('ghost', 'sess-unknown') not in backend._live_sessions

        # Concurrent force_refresh=True calls coalesce to ONE model.options RPC
        res1, res2, res3 = await asyncio.gather(
            backend._get_model_options(e1, 'sess-r3', force_refresh=True),
            backend._get_model_options(e1, 'sess-r3', force_refresh=True),
            backend._get_model_options(e1, 'sess-r3', force_refresh=True),
        )
        assert model_opt_calls['n'] == 1
        assert res1 == res2 == res3

    asyncio.run(run_rpc_checks())


def test_r9_deferred_terminal_notification_retry_and_metadata_cleanup(tmp_path):
    """Verify R9-02/R9-11: WS turn.complete retries when dispatcher returns False, and omitted metadata keys are cleared."""
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _LiveSessionState, _ProfileEntry

    async def run():
        home = tmp_path / 'hermes_r9'
        home.mkdir()
        emitted: list[dict] = []
        accept = {'ok': False}

        def on_live(ev: dict) -> bool:
            if not accept['ok']:
                return False
            emitted.append(ev)
            return True

        backend = StockHermesBackend(home, on_live_event=on_live)
        pref = 'lp-99999999-2222-3333-4444-555555555555'
        entry = _ProfileEntry(ref=pref, name='default', label='Default', profile_id=str(home), home=str(home))
        backend._profiles[pref] = entry
        backend._profiles_by_name['default'] = entry

        # Seed running live session and fire WS turn.complete while dispatcher is saturated (returns False)
        backend._live_sessions[('default', 's-ws')] = _LiveSessionState(execution_state='running', execution_generation=7)
        backend._handle_ws_event({'event': 'turn.complete', 'session_id': 's-ws', 'profile': 'default'})
        assert backend._live_sessions[('default', 's-ws')].execution_state == 'idle'
        assert len(emitted) == 0
        assert len(backend._deferred_terminal_notifications) == 1

        # Once dispatcher accepts again, next sync_active_sessions_for_notifications flushes the deferred notification
        accept['ok'] = True

        async def fake_ensure():
            backend._instance_id = 'inst-r9'
            backend._authority_epoch = 1
            backend._api_origin = 'http://127.0.0.1:1'
            backend._ws = object()

        async def fake_rpc(method, params, *, timeout=20.0):
            if method == 'session.active_list':
                return {'sessions': []}
            return {}

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_rpc
        await backend.sync_active_sessions_for_notifications()
        assert len(backend._deferred_terminal_notifications) == 0
        assert len(emitted) == 1
        assert emitted[0]['kind'] == 'completed'
        assert emitted[0]['execution_generation'] == 7

        # Stale project_id / last_active are cleared when omitted on list_local_profile_sessions
        backend._session_meta[('default', 's-meta')] = {
            'project_id': 'old-proj',
            'project_name': 'Old',
            'pinned': True,
            'last_active': 12345.0,
            'metadata_unknown': True,
        }

        async def fake_http(profile_id, method, path, *, params=None, json_body=None, timeout=15.0):
            return {'sessions': [{'id': 's-meta', 'title': 'Updated'}]}

        backend._native_http = fake_http
        await backend._read_inventory(entry, limit=10)
        meta = backend._session_meta[('default', 's-meta')]
        assert 'project_id' not in meta
        assert 'project_name' not in meta
        assert 'last_active' not in meta
        assert 'metadata_unknown' not in meta
        assert meta.get('pinned') is False

        # R10-02: Polling completion rejected for gen 1 followed by gen 2 start+completion delivers BOTH gen 1 and gen 2
        emitted.clear()
        accept['ok'] = False
        backend._live_sessions[('default', 's-poll')] = _LiveSessionState(execution_state='running', execution_generation=1)
        backend._bg_active_sessions.add((pref, 'default', 's-poll'))
        await backend.sync_active_sessions_for_notifications()
        assert backend._live_sessions[('default', 's-poll')].execution_state == 'idle'
        assert len(emitted) == 0
        # Gen 2 starts and completes while dispatcher is now accepting
        accept['ok'] = True
        backend._handle_ws_event({'event': 'turn.start', 'session_id': 's-poll', 'profile': 'default', 'execution_generation': 2})
        backend._handle_ws_event({'event': 'turn.complete', 'session_id': 's-poll', 'profile': 'default'})
        await backend.sync_active_sessions_for_notifications()
        poll_gens = sorted(e['execution_generation'] for e in emitted if e['session_id'] == 's-poll')
        assert poll_gens == [1, 2]

        # R11-02: 2050 consecutive rejections for one session preserve ALL 2050 generations across primary+overflow buffers
        emitted.clear()
        accept['ok'] = False
        for g in range(1, 2051):
            backend._emit_or_defer_terminal_notification(
                'default', 's-burst', 'completed',
                {'prompt_id': f'turn-{g}', 'execution_generation': g},
            )
        accept['ok'] = True
        backend._flush_deferred_terminal_notifications()
        burst_gens = sorted(e['execution_generation'] for e in emitted if e['session_id'] == 's-burst')
        assert burst_gens == list(range(1, 2051))

        # R11-04: Replacing profile catalog entry BEFORE polling completion must NOT misroute to new profile
        emitted.clear()
        new_pref = 'lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        new_entry = _ProfileEntry(ref=new_pref, name='default', label='Other', profile_id=str(home / 'other'), home=str(home / 'other'))
        backend._live_sessions[('default', 's-early-rebind')] = _LiveSessionState(execution_state='running', execution_generation=4)
        backend._bg_active_sessions = {(pref, 'default', 's-early-rebind')}
        backend._profiles = {new_pref: new_entry}
        backend._profiles_by_name = {'default': new_entry}
        accept['ok'] = True
        await backend.sync_active_sessions_for_notifications()
        assert len(emitted) == 0

        # R11-04: Transient single-tick omission from catalog retains deferred event until profile reappears
        backend._profiles = {pref: entry}
        backend._profiles_by_name = {'default': entry}
        accept['ok'] = False
        backend._live_sessions[('default', 's-transient')] = _LiveSessionState(execution_state='running', execution_generation=5)
        backend._handle_ws_event({'event': 'turn.complete', 'session_id': 's-transient', 'profile': 'default'})
        assert len(backend._deferred_terminal_notifications) == 1
        # Profile temporarily absent for 1 flush while another profile exists
        backend._profiles = {new_pref: new_entry}
        backend._profiles_by_name = {'default': new_entry}
        accept['ok'] = True
        backend._flush_deferred_terminal_notifications()
        assert len(emitted) == 0
        assert len(backend._deferred_terminal_notifications) == 1
        # Profile reappears -> deferred event delivers to original profile_ref
        backend._profiles = {pref: entry}
        backend._profiles_by_name = {'default': entry}
        backend._flush_deferred_terminal_notifications()
        assert len(emitted) == 1
        assert emitted[0]['profile_ref'] == pref
        assert emitted[0]['execution_generation'] == 5

    asyncio.run(run())
