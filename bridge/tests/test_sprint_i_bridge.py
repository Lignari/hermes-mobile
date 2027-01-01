"""TDD test suite for Sprint I Bridge PC features (FR-055..FR-065)."""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import os
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.reply_media import ReplyMediaError, ReplyMediaRegistry
from hermes_mobile_bridge.stock_backend import (
    _extract_project_catalog,
    _LiveSessionState,
    _summarize_tool_args,
)
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.tls_info import inspect_tls_cert

PC_ID = 'c' * 64
PNG_BYTES = (
    b'\x89PNG\r\n\x1a\n'
    + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
    + b'\x00' * 16
)
PDF_BYTES = b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n'


def _make_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('[Content_Types].xml', '<Types/>')
        zf.writestr('xl/workbook.xml', '<workbook/>')
    return buf.getvalue()


def _write_test_cert(path: Path, *, days_valid: int) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'pc.example.ts.net')])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days_valid))
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _pair(store: Store, name: str = 'Phone-I') -> tuple[str, str, str]:
    invite = store.invite()
    dev = store.request_pairing(invite, name)
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, invite)
    store.set_local_profiles(dev, pc=PC_ID)
    wake = store.issue_wake_token(dev)['wake_token']
    return dev, issued['access_token'], wake


class SprintIStubBackend:
    def __init__(self, project_dir: Path | None = None):
        self._expected_runtime = 'rt-i1'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID
        self.on_live_stream_event = None
        self.on_activity_changed = None
        self._project_dir = project_dir
        self.created_calls: list[dict] = []
        self.submitted_calls: list[dict] = []
        self.fail_submit = False
        self.active_snapshot: list[dict] = []
        self.session_messages: list[dict] = []

    async def capabilities(self):
        return {'configured': True, 'connected': True, 'backend_mode': 'stock'}

    async def list_projects_local_profile(self, profile_ref, *, authorize):
        authorize()
        return {
            'profile_ref': profile_ref,
            'projects': [
                {'project_id': 'proj-alpha', 'label': 'Alpha Project', 'session_count': 3},
            ],
        }

    async def create_local_profile(self, profile_ref, request_id, title=None, *, project_id=None, authorize):
        authorize()
        if project_id is not None and project_id != 'proj-alpha':
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        self.created_calls.append({
            'profile_ref': profile_ref,
            'request_id': request_id,
            'title': title,
            'project_id': project_id,
        })
        res = {'session_id': f'sess-{request_id}', 'title': title or '', 'profile_ref': profile_ref}
        if project_id:
            res['project_id'] = project_id
        return res

    async def submit_local_profile(
        self,
        profile_ref,
        session_id,
        submission_id,
        text,
        *,
        authorize,
        image_attachment=None,
        image_attachments=None,
        _dispatch_state=None,
        expected_visible_head=None,
    ):
        authorize()
        if self.fail_submit:
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
        if _dispatch_state is not None:
            _dispatch_state['dispatched'] = True
        self.submitted_calls.append({
            'profile_ref': profile_ref,
            'session_id': session_id,
            'submission_id': submission_id,
            'text': text,
            'image_attachment': image_attachment,
            'image_attachments': image_attachments,
        })
        return {
            'submission_id': submission_id,
            'admission_id': f'adm-{submission_id}',
            'session_id': session_id,
            'profile_ref': profile_ref,
            'status': 'running',
            'native_status': 'started',
            'outcome': None,
            'source': 'canonical_prompt_receipt',
        }

    async def session_files_local_profile(self, profile_ref, session_id, *, authorize):
        authorize()
        return {'session_id': session_id, 'messages': list(self.session_messages)}

    def list_active_sessions_snapshot(self):
        return list(self.active_snapshot)


def test_tls_info_parser_and_pc_health_endpoint(tmp_path: Path):
    cert_ok = tmp_path / 'ok.crt'
    cert_soon = tmp_path / 'soon.crt'
    _write_test_cert(cert_ok, days_valid=60)
    _write_test_cert(cert_soon, days_valid=12)

    ok_info = inspect_tls_cert(cert_ok)
    assert ok_info['tls_cert_expires_at'] is not None
    assert 58 <= ok_info['tls_cert_days_remaining'] <= 61
    assert ok_info['tls_cert_warning'] is False

    soon_info = inspect_tls_cert(cert_soon)
    assert soon_info['tls_cert_warning'] is True
    assert 10 <= soon_info['tls_cert_days_remaining'] <= 13

    # Missing or relative path fails closed
    assert inspect_tls_cert(tmp_path / 'missing.crt')['tls_cert_expires_at'] is None
    assert inspect_tls_cert(Path('relative.crt'))['tls_cert_expires_at'] is None

    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            _dev, tok, wake = _pair(store)
            app = create_app(
                store,
                SprintIStubBackend(),
                tmp_path / 'artifacts',
                tls_cert_path=cert_soon,
                started_at_mono=time.monotonic() - 42.0,
            )
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # /health remains minimal and unauthenticated
                r_h = await client.get('/mobile/v1/health')
                assert r_h.status_code == 200
                assert set(r_h.json()) == {'bridge', 'configured', 'connected'}

                # /pc-health requires full Bearer (wake token rejected 403)
                r_wake = await client.get('/mobile/v1/pc-health', headers={'Authorization': f'Bearer {wake}'})
                assert r_wake.status_code == 403
                assert r_wake.json()['detail']['code'] == 'WAKE_TOKEN_SCOPE_DENIED'

                r_ok = await client.get('/mobile/v1/pc-health', headers={'Authorization': f'Bearer {tok}'})
                assert r_ok.status_code == 200
                body = r_ok.json()
                assert body['connected'] is True
                assert body['backend_mode'] == 'stock'
                assert body['bridge_uptime_seconds'] >= 41
                assert body['tls_cert_warning'] is True
                assert 10 <= body['tls_cert_days_remaining'] <= 13
        finally:
            store.close()

    asyncio.run(run())


def test_reply_media_detects_markdown_backtick_plain_tool_files_and_structured_errors(tmp_path: Path):
    ws = tmp_path / 'workspace'
    ws.mkdir()
    pdf = ws / 'raport.pdf'
    xlsx = ws / 'budzet.xlsx'
    csv_f = ws / 'dane.csv'
    tool_pdf = ws / 'tool_out.pdf'
    blocked_json = ws / 'config.json'
    pdf.write_bytes(PDF_BYTES)
    xlsx.write_bytes(_make_xlsx_bytes())
    csv_f.write_text('k,v\n1,2\n', encoding='utf-8')
    tool_pdf.write_bytes(PDF_BYTES)
    blocked_json.write_text('{"secret":1}', encoding='utf-8')

    reg = ReplyMediaRegistry(allowed_roots=(), allow_workspace=True)
    reg.sync_profile_workspace_roots({'prof_1': [ws]})

    page = {
        'session_id': 's-files-i',
        'messages': [
            {
                'row_id': 1,
                'role': 'tool',
                'name': 'write_file',
                'context': json.dumps({'success': True, 'output_path': str(tool_pdf)}),
            },
            {
                'row_id': 2,
                'role': 'assistant',
                'text': (
                    f'Pobierz [Raport PDF]({pdf}) oraz arkusz `{xlsx}`.\n'
                    f'Dane zapisałem w {csv_f}.\n'
                    f'Nieudostępniany w workspace: `{blocked_json}`.'
                ),
            },
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_1', device_id='dev-1')
    refs = enriched['messages'][1]['display_metadata']['reply_media']
    by_name = {r['filename']: r for r in refs}
    assert set(by_name) == {'raport.pdf', 'budzet.xlsx', 'dane.csv', 'tool_out.pdf'}
    assert 'config.json' not in by_name

    # Structured error: MEDIA_MODIFIED on file content mutation
    pdf.write_bytes(PDF_BYTES + b'\n%changed\n')
    with pytest.raises(ReplyMediaError) as exc_mod:
        reg.read(by_name['raport.pdf']['media_id'], profile_ref='prof_1', device_id='dev-1')
    assert exc_mod.value.code == 'MEDIA_MODIFIED'
    assert exc_mod.value.status_code == 409

    # Structured error: MEDIA_EXPIRED when > 30 days
    old_ts = time.time() - 31 * 86400
    os.utime(csv_f, (old_ts, old_ts))
    with pytest.raises(ReplyMediaError) as exc_exp:
        reg.read(by_name['dane.csv']['media_id'], profile_ref='prof_1', device_id='dev-1')
    assert exc_exp.value.code == 'MEDIA_EXPIRED'
    assert exc_exp.value.status_code == 410

    # Structured error: MEDIA_NOT_FOUND when deleted
    xlsx.unlink()
    with pytest.raises(ReplyMediaError) as exc_nf:
        reg.read(by_name['budzet.xlsx']['media_id'], profile_ref='prof_1', device_id='dev-1')
    assert exc_nf.value.code == 'MEDIA_NOT_FOUND'
    assert exc_nf.value.status_code == 404


def test_session_files_endpoint_and_multi_attachments_with_atomic_rollback(tmp_path: Path):
    ws = tmp_path / 'ws'
    ws.mkdir()
    rep = ws / 'summary.pdf'
    rep.write_bytes(PDF_BYTES)

    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            _dev, tok, _wake = _pair(store)
            backend = SprintIStubBackend()
            backend.session_messages = [
                {'row_id': 1, 'role': 'assistant', 'text': f'Gotowy dokument: `{rep}`'},
            ]
            app = create_app(store, backend, tmp_path / 'artifacts')
            app.state.reply_media.sync_profile_workspace_roots({'prof_1': [ws]})
            headers = {'Authorization': f'Bearer {tok}', 'X-Hermes-Profile-Ref': 'prof_1'}

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # GET /sessions/{id}/files returns verified file refs without raw PC path
                r_files = await client.get('/mobile/v1/sessions/sess-1/files', headers=headers)
                assert r_files.status_code == 200
                body = r_files.json()
                assert body['count'] == 1
                assert body['files'][0]['filename'] == 'summary.pdf'
                assert str(ws) not in json.dumps(body)

                # Upload 3 attachments: 2 PNGs + 1 PDF
                aids = []
                for fname, mime, payload in [
                    ('img1.png', 'image/png', PNG_BYTES),
                    ('img2.png', 'image/png', PNG_BYTES),
                    ('doc1.pdf', 'application/pdf', PDF_BYTES),
                ]:
                    ru = await client.post(
                        '/mobile/v1/uploads',
                        headers=headers,
                        data={'session_id': 'sess-1'},
                        files={'file': (fname, payload, mime)},
                    )
                    assert ru.status_code == 200, ru.text
                    aids.append(ru.json()['artifact_id'])

                # Duplicate attachment rejected
                r_dup = await client.post(
                    '/mobile/v1/sessions/sess-1/submissions',
                    headers=headers,
                    json={'submission_id': 'sub-dup', 'text': 'hi', 'attachments': [aids[0], aids[0]]},
                )
                assert r_dup.status_code == 422

                # > 5 attachments rejected
                r_too_many = await client.post(
                    '/mobile/v1/sessions/sess-1/submissions',
                    headers=headers,
                    json={'submission_id': 'sub-6', 'text': 'hi', 'attachments': ['a1', 'a2', 'a3', 'a4', 'a5', 'a6']},
                )
                assert r_too_many.status_code == 422

                # Pre-RPC failure atomically rolls back materialized doc & intent
                backend.fail_submit = True
                r_fail = await client.post(
                    '/mobile/v1/sessions/sess-1/submissions',
                    headers=headers,
                    json={'submission_id': 'sub-rb', 'text': 'Check all', 'attachments': aids},
                )
                assert r_fail.status_code == 503
                with store.lock:
                    art_row = store.db.execute('SELECT lifecycle FROM artifacts WHERE id=?', (aids[2],)).fetchone()
                    assert art_row['lifecycle'] == 'staged'

                # Retry after backend recovers succeeds with 2 images + 1 materialized doc
                backend.fail_submit = False
                r_ok = await client.post(
                    '/mobile/v1/sessions/sess-1/submissions',
                    headers=headers,
                    json={'submission_id': 'sub-rb', 'text': 'Check all', 'attachments': aids},
                )
                assert r_ok.status_code == 200
                assert len(backend.submitted_calls) == 1
                call = backend.submitted_calls[0]
                assert len(call['image_attachments']) == 2
                assert '[Załącznik mobilny]' in call['text']
        finally:
            store.close()

    asyncio.run(run())


def test_projects_list_and_create_session_with_project_id(tmp_path: Path):
    # Verify _extract_project_catalog strips raw paths from wire catalog and hashes raw IDs (M2)
    proj_dir = tmp_path / 'myproj'
    proj_dir.mkdir()
    catalog, paths = _extract_project_catalog({
        'projects': [
            {'id': 'no-proj', 'label': 'No Project', 'isNoProject': True, 'path': str(proj_dir)},
            {'id': str(proj_dir), 'label': str(proj_dir), 'isNoProject': False, 'path': str(proj_dir), 'sessionCount': 4},
        ],
    })
    assert len(catalog) == 1
    oid = catalog[0]['project_id']
    assert oid.startswith('prj_') and len(oid) == 20
    assert str(tmp_path) not in json.dumps(catalog)
    assert catalog[0]['label'] == 'myproj'
    assert catalog[0]['session_count'] == 4
    assert paths[oid] == (str(proj_dir), proj_dir)

    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            _dev, tok, _wake = _pair(store)
            backend = SprintIStubBackend(project_dir=proj_dir)
            app = create_app(store, backend, tmp_path / 'artifacts')
            headers = {'Authorization': f'Bearer {tok}', 'X-Hermes-Profile-Ref': 'prof_1'}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                rp = await client.get('/mobile/v1/projects', headers=headers)
                assert rp.status_code == 200
                assert rp.json()['projects'][0]['project_id'] == 'proj-alpha'

                rc = await client.post(
                    '/mobile/v1/sessions',
                    headers=headers,
                    json={'title': 'Sprint I chat', 'project_id': 'proj-alpha', 'request_id': 'req-proj-1'},
                )
                assert rc.status_code == 200
                assert rc.json()['project_id'] == 'proj-alpha'
                assert backend.created_calls[-1]['project_id'] == 'proj-alpha'

                r_bad = await client.post(
                    '/mobile/v1/sessions',
                    headers=headers,
                    json={'title': 'Bad', 'project_id': 'unknown-proj', 'request_id': 'req-proj-2'},
                )
                assert r_bad.status_code == 422
        finally:
            store.close()

    asyncio.run(run())


def test_wake_active_sessions_excludes_sealed_and_rejects_body(tmp_path: Path):
    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            dev, tok, wake = _pair(store)
            store.set_sealed_profiles(dev, ['prof_sealed'])
            backend = SprintIStubBackend()
            backend.active_snapshot = [
                {
                    'profile_ref': 'prof_work',
                    'profile_name': 'work',
                    'profile_label': 'Work',
                    'session_id': 's-open',
                    'chat_title': 'Build pipeline',
                    'state': 'running',
                    'active_tool': 'terminal',
                    'needs_input': False,
                    'pending_count': 0,
                },
                {
                    'profile_ref': 'prof_sealed',
                    'profile_name': 'vault',
                    'profile_label': 'Vault',
                    'session_id': 's-secret',
                    'chat_title': 'Top Secret Plan',
                    'state': 'waiting_approval',
                    'active_tool': 'terminal',
                    'needs_input': True,
                    'pending_count': 1,
                },
            ]
            hub = DirectNotificationHub()
            app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=hub)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                r = await client.get('/mobile/v1/wake-active-sessions', headers={'Authorization': f'Bearer {wake}'})
                assert r.status_code == 200
                sessions = r.json()['sessions']
                assert len(sessions) == 1
                assert sessions[0]['profile_ref'] == 'prof_work'
                assert sessions[0]['chat_title'] == 'Build pipeline'
                assert 'prof_sealed' not in json.dumps(sessions)
                assert 'Top Secret' not in json.dumps(sessions)

                # Non-empty body rejected 400
                r_body = await client.request(
                    'GET',
                    '/mobile/v1/wake-active-sessions',
                    headers={'Authorization': f'Bearer {wake}'},
                    content=b'bad',
                )
                assert r_body.status_code == 400

                # Broadcast activity wake uses single-slot sidecar (never evicts approvals) and skips Sealed-only edits
                app.state.broadcast_activity_wake()
                assert len(hub._buffers.get(dev, ())) == 0
                assert dev in hub._latest_activity
                seq_first = hub._latest_activity[dev][0]
                backend.active_snapshot[1]['active_tool'] = 'read_file'
                app.state.broadcast_activity_wake()
                assert hub._latest_activity[dev][0] == seq_first  # unchanged for non-Sealed!
        finally:
            store.close()

    asyncio.run(run())


def test_live_websocket_auth_subscribe_and_lock_termination(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        dev, tok, wake = _pair(store)
        backend = SprintIStubBackend()
        app = create_app(store, backend, tmp_path / 'artifacts', allow_loopback_http=True)
        client = TestClient(app, base_url='https://localhost')

        live_url = 'wss://localhost/mobile/v1/live'

        # Wake token MUST be rejected with 4403 on WSS /live
        with pytest.raises(WebSocketDisconnect) as exc_wk, client.websocket_connect(
            live_url, headers={'Authorization': f'Bearer {wake}'},
        ):
            pass
        assert exc_wk.value.code == 4403

        # Browser Origin header MUST be rejected with 4403
        with pytest.raises(WebSocketDisconnect) as exc_org, client.websocket_connect(
            live_url,
            headers={'Authorization': f'Bearer {tok}', 'Origin': 'https://evil.example'},
        ):
            pass
        assert exc_org.value.code == 4403

        # Full Bearer connects, subscribes, receives chat_delta + list_update, and disconnects on lock
        with client.websocket_connect(live_url, headers={'Authorization': f'Bearer {tok}'}) as ws:
            ws.send_text(json.dumps({'type': 'subscribe', 'profile_ref': 'prof_1', 'session_id': 'sess-1'}))
            ws.send_text('{"type":"ping"}')
            assert json.loads(ws.receive_text()) == {'type': 'pong'}

            # Event for another session's delta is NOT delivered; subscribed delta IS delivered
            app.state.live_hub.publish({
                'type': 'chat_delta',
                'profile_ref': 'prof_1',
                'session_id': 'sess-other',
                'streaming_text': 'ignore me',
            })
            app.state.live_hub.publish({
                'type': 'chat_delta',
                'profile_ref': 'prof_1',
                'session_id': 'sess-1',
                'streaming_text': 'hello live',
            })
            msg1 = json.loads(ws.receive_text())
            assert msg1['type'] == 'chat_delta'
            assert msg1['streaming_text'] == 'hello live'

            # list_update is broadcast regardless of open chat
            app.state.live_hub.publish({
                'type': 'list_update',
                'profile_ref': 'prof_2',
                'session_id': 'sess-9',
                'state': 'running',
            })
            msg2 = json.loads(ws.receive_text())
            assert msg2['type'] == 'list_update'
            assert msg2['session_id'] == 'sess-9'

            # Locking device closes live WebSocket immediately
            r_lock = client.post('/mobile/v1/device-auth/lock', headers={'Authorization': f'Bearer {tok}'})
            assert r_lock.status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc_lock:
                ws.receive_text()
            assert exc_lock.value.code == 4401
    finally:
        store.close()


def test_tool_args_redaction_and_live_operations_state():
    summary = _summarize_tool_args({
        'args': {
            'command': 'pytest -q',
            'api_key': 'sk-super-secret',
            'token': 'tok-1234',
            'path': 'src/app.py',
        }
    })
    assert summary is not None
    assert 'pytest -q' in summary
    assert 'sk-super-secret' not in summary
    assert 'tok-1234' not in summary
    assert '[redacted]' in summary
    st = _LiveSessionState()
    assert st.operations == []


# --- Independent Review Remediation Tests (H1, H3, H4, M1, M2, M3, M4, M6, M7, L4) ---

def test_h1_activity_burst_never_evicts_approvals_or_completions():
    async def run():
        hub = DirectNotificationHub()
        dev = 'dev-offline-1'
        approval_ref = 'a' * 64
        completed_ref = 'b' * 64
        hub.publish(dev, 'approval', request_ref=approval_ref, kind='approval')
        hub.publish(dev, 'completed', request_ref=completed_ref, kind='completed')
        for _ in range(50):
            hub.publish(dev, 'activity', kind='activity')
        backlog, _q, unsub = hub.subscribe(dev, since=0)
        try:
            kinds = [item.get('kind') for item in backlog]
            refs = [item.get('request_ref') for item in backlog]
            assert 'approval' in kinds and approval_ref in refs
            assert 'completed' in kinds and completed_ref in refs
            assert kinds.count('activity') == 1
            assert len(backlog) == 3
        finally:
            unsub()

    asyncio.run(run())


def test_h3_m1_projected_and_live_operations_show_args_errors_and_redact_inline_secrets():
    from hermes_mobile_bridge.stock_backend import _summarize_tool_result
    from hermes_mobile_bridge.view_projection import project_view_page

    secret_bearer = 'Bearer super_secret_token_987654321'
    secret_sk = 'sk-' + 'proj-syntheticKey1234567890'
    secret_ghp = 'ghp' + '_1234567890abcdef1234567890ab'
    raw_messages = [
        {
            'id': 'm1',
            'role': 'user',
            'content': 'Deploy check',
        },
        {
            'id': 'm2',
            'role': 'assistant',
            'content': '',
            'tool_calls': [
                {
                    'id': 'tc-1',
                    'function': {
                        'name': 'terminal',
                        'arguments': json.dumps({
                            'command': f'curl -H "Authorization: {secret_bearer}" https://api.example.com',
                            'password': 'my-secret-password',
                        }),
                    },
                },
            ],
        },
        {
            'id': 'm3',
            'role': 'tool',
            'tool_call_id': 'tc-1',
            'tool_name': 'terminal',
            'content': json.dumps({
                'success': False,
                'exit_code': 1,
                'error': f'Auth failed for {secret_sk} and {secret_ghp}',
            }),
        },
        {
            'id': 'm4',
            'role': 'assistant',
            'content': 'Deployment failed.',
        },
    ]
    page = project_view_page(
        raw_messages,
        session_id='s-ops',
        owner={'instance_id': 'inst-1', 'profile_id': 'prof-id-1', 'authority_epoch': 1},
        secret_key=b'k' * 32,
        execution={'state': 'idle', 'execution_generation': 1, 'inflight': []},
        stream={'replay_epoch': 'ep1', 'last_sequence': 4},
        is_initial_head=True,
    )
    tool_rows = [m for m in page['messages'] if m.get('role') == 'tool']
    assert len(tool_rows) == 1
    trow = tool_rows[0]
    dm = trow.get('display_metadata') or {}
    assert dm.get('is_error') is True
    assert dm.get('status') == 'failed'
    assert 'curl -H' in (dm.get('args_summary') or '')
    serialized = json.dumps(trow)
    assert 'super_secret_token_987654321' not in serialized
    assert 'my-secret-password' not in serialized
    assert secret_sk not in serialized
    assert secret_ghp not in serialized
    assert '[redacted]' in serialized

    live_res = _summarize_tool_result({
        'result': f'curl -H "Authorization: {secret_bearer}" key={secret_sk} gh={secret_ghp}',
    })
    assert live_res is not None
    assert 'super_secret_token_987654321' not in live_res
    assert secret_sk not in live_res
    assert secret_ghp not in live_res


def test_h4_l4_incremental_deltas_coalesce_bandwidth_and_snapshot_resync():
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry

    backend = StockHermesBackend(hermes_home=Path('C:/nonexistent-hermes-test'))
    entry = _ProfileEntry(ref='prof_1', name='default', label='Default', profile_id='pid-1', home='C:/h')
    backend._profiles[entry.ref] = entry
    backend._profiles_by_name[entry.name] = entry
    emitted: list[dict] = []
    backend.on_live_stream_event = emitted.append

    # Simulate 3000 4-char token deltas = 12,000 chars
    for i in range(3000):
        chunk = f'{i % 10:01d}abc'
        backend._handle_ws_event({
            'method': 'event',
            'params': {
                'profile': 'default',
                'session_id': 'sess-delta',
                'type': 'message.delta',
                'payload': {'text': chunk},
                'sequence': i + 1,
            },
        })
    # Snapshot before completion must contain full 12,000 chars for late subscribers/resync
    snaps = backend.get_live_session_snapshot('prof_1', 'sess-delta')
    assert len(snaps) == 1
    assert snaps[0]['full'] is True
    assert len(snaps[0]['streaming_text']) == 12_000

    # Complete turn -> flushes any trailing pending delta AND emits chat_refresh with execution_state='idle'
    backend._handle_ws_event({
        'method': 'event',
        'params': {
            'profile': 'default',
            'session_id': 'sess-delta',
            'type': 'turn.complete',
            'payload': {},
            'sequence': 3001,
        },
    })

    delta_events = [e for e in emitted if e.get('type') == 'chat_delta']
    refresh_events = [e for e in emitted if e.get('type') == 'chat_refresh']
    assert delta_events
    total_wire_bytes = sum(len(json.dumps(e, separators=(',', ':')).encode('utf-8')) for e in delta_events)
    assert total_wire_bytes < 64 * 1024, f'Expected compact incremental deltas, got {total_wire_bytes} bytes'
    # Reconstruct text strictly from offset + delta (never full streaming_text)
    buf = ''
    for ev in delta_events:
        assert 'streaming_text' not in ev
        assert ev['offset'] == len(buf)
        buf += ev['delta']
    assert len(buf) == 12_000
    assert buf == snaps[0]['streaming_text']
    assert refresh_events and refresh_events[-1].get('execution_state') == 'idle'


def test_m3_search_files_tool_never_produces_result_file_cards(tmp_path: Path):
    from hermes_mobile_bridge.view_projection import project_display_row

    ws = tmp_path / 'ws'
    ws.mkdir()
    pdfs = []
    for i in range(12):
        f = ws / f'doc_{i}.pdf'
        f.write_bytes(PDF_BYTES)
        pdfs.append(str(f))

    search_row = project_display_row(
        {
            'id': 't1',
            'role': 'tool',
            'tool_name': 'search_files',
            'content': json.dumps({'success': True, 'files': pdfs}),
        },
        fallback_id='raw-1',
    )
    assert search_row is not None
    write_row = project_display_row(
        {
            'id': 't2',
            'role': 'tool',
            'tool_name': 'write_file',
            'content': json.dumps({'success': True, 'output_path': pdfs[0]}),
        },
        fallback_id='raw-2',
    )
    assert write_row is not None

    reg = ReplyMediaRegistry(allowed_roots=(), allow_workspace=True)
    reg.sync_profile_workspace_roots({'prof_1': [ws]})
    page_search = reg.enrich_view_page(
        {
            'session_id': 's-search',
            'messages': [
                search_row,
                {'row_id': 'a1', 'role': 'assistant', 'text': 'Nic nie znalazłem.'},
            ],
        },
        device_id='dev-1',
        profile_ref='prof_1',
    )
    search_media = (page_search['messages'][1].get('display_metadata') or {}).get('reply_media') or []
    assert search_media == []

    page_write = reg.enrich_view_page(
        {
            'session_id': 's-write',
            'messages': [
                write_row,
                {'row_id': 'a2', 'role': 'assistant', 'text': 'Zapisałem raport.'},
            ],
        },
        device_id='dev-1',
        profile_ref='prof_1',
    )
    write_media = (page_write['messages'][1].get('display_metadata') or {}).get('reply_media') or []
    assert len(write_media) == 1


def test_m4_wake_active_sessions_rate_limit_isolated_from_wake_preview(tmp_path: Path):
    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            dev, _tok, wake = _pair(store)
            backend = SprintIStubBackend()
            app = create_app(store, backend, tmp_path / 'artifacts')
            ref = 'e' * 64
            app.state.profile_push_refs[(ref, dev)] = {
                'device': dev,
                'profile_ref': 'prof_1',
                'session_id': 'sess-1',
                'profile_label': 'Work',
                'chat_title': 'Release',
                'grant_rev': store.local_profiles_revision(dev, PC_ID),
                'created_at': time.time(),
            }
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                headers = {'Authorization': f'Bearer {wake}'}
                for _ in range(65):
                    r = await client.get('/mobile/v1/wake-active-sessions', headers=headers)
                    assert r.status_code == 200
                # wake-preview MUST still succeed with 200 despite 65 active-session polls
                r_prev = await client.get(f'/mobile/v1/wake-preview/{ref}', headers=headers)
                assert r_prev.status_code == 200
                assert r_prev.json()['chat_title'] == 'Release'
        finally:
            store.close()

    asyncio.run(run())


def test_m6_pc_health_reports_loaded_cert_expiry_and_restart_required_on_disk_renewal(tmp_path: Path):
    cert_file = tmp_path / 'server.crt'
    _write_test_cert(cert_file, days_valid=10)

    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            _dev, tok, _wake = _pair(store)
            app = create_app(store, SprintIStubBackend(), tmp_path / 'artifacts', tls_cert_path=cert_file)
            headers = {'Authorization': f'Bearer {tok}'}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                r1 = await client.get('/mobile/v1/pc-health', headers=headers)
                assert r1.status_code == 200
                b1 = r1.json()
                assert b1['tls_cert_warning'] is True
                assert b1['tls_cert_restart_required'] is False
                assert 8 <= b1['tls_cert_days_remaining'] <= 11

                # Renew certificate on disk without restarting Bridge
                _write_test_cert(cert_file, days_valid=90)
                r2 = await client.get('/mobile/v1/pc-health', headers=headers)
                assert r2.status_code == 200
                b2 = r2.json()
                # Must still report the served ~10-day cert and flag restart_required=True!
                assert 8 <= b2['tls_cert_days_remaining'] <= 11
                assert b2['tls_cert_warning'] is True
                assert b2['tls_cert_restart_required'] is True
        finally:
            store.close()

    asyncio.run(run())


def test_m7_multi_attachment_rollback_on_doc_oserror_and_image_attach_failure(tmp_path: Path, monkeypatch):
    async def run():
        # 1. Document OSError on 2nd attachment must unlink 1st materialized file from disk
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        try:
            _dev, tok, _wake = _pair(store)
            backend = SprintIStubBackend()
            artifacts_root = tmp_path / 'artifacts'
            app = create_app(store, backend, artifacts_root)
            headers = {'Authorization': f'Bearer {tok}', 'X-Hermes-Profile-Ref': 'prof_1'}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                r1 = await client.post(
                    '/mobile/v1/uploads',
                    headers=headers,
                    data={'session_id': 'sess-doc-rb'},
                    files={'file': ('a.pdf', PDF_BYTES, 'application/pdf')},
                )
                r2 = await client.post(
                    '/mobile/v1/uploads',
                    headers=headers,
                    data={'session_id': 'sess-doc-rb'},
                    files={'file': ('b.pdf', PDF_BYTES, 'application/pdf')},
                )
                assert r1.status_code == 200 and r2.status_code == 200
                a1, a2 = r1.json()['artifact_id'], r2.json()['artifact_id']

                from hermes_mobile_bridge import attachments as _att
                orig_mat = _att.materialize_clean_attachment
                calls = {'n': 0}

                def flaky_mat(*args, **kwargs):
                    calls['n'] += 1
                    if calls['n'] == 2:
                        raise OSError('simulated disk full')
                    return orig_mat(*args, **kwargs)

                monkeypatch.setattr(_att, 'materialize_clean_attachment', flaky_mat)
                r_sub = await client.post(
                    '/mobile/v1/sessions/sess-doc-rb/submissions',
                    headers=headers,
                    json={
                        'submission_id': 'sub-doc-rb',
                        'text': 'Check two docs',
                        'attachments': [a1, a2],
                    },
                )
                assert r_sub.status_code == 500
                mat_dir = artifacts_root / 'mobile-attachments'
                leftover = list(mat_dir.rglob('*')) if mat_dir.exists() else []
                assert [p for p in leftover if p.is_file()] == []
        finally:
            store.close()

        # 2. Image #3 attach failure in StockHermesBackend must call image.detach for #1 and #2
        from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry, _RpcError

        sb = StockHermesBackend(hermes_home=tmp_path / 'h-empty')
        entry = _ProfileEntry(ref='prof_1', name='default', label='Default', profile_id='pid-1', home=str(tmp_path))
        sb._profiles[entry.ref] = entry
        sb._profiles_by_name[entry.name] = entry
        sb._allow_mutations = True
        sb._allow_images = True
        rpc_calls: list[tuple[str, dict]] = []

        async def fake_ensure():
            return None

        async def fake_attach_session(_entry, _sid):
            return None

        async def fake_rpc(method, params, **_kwargs):
            rpc_calls.append((method, dict(params)))
            if method == 'image.attach_bytes':
                idx = sum(1 for m, _ in rpc_calls if m == 'image.attach_bytes')
                if idx == 3:
                    raise _RpcError('attach_failed', 'boom on 3rd')
                return {'path': f'/tmp/img_{idx}.png', 'mime': 'image/png'}
            return {'ok': True}

        sb.ensure_connected = fake_ensure
        sb._ensure_session_attached = fake_attach_session
        sb._ws_rpc = fake_rpc
        img_payloads = [
            {'content_base64': 'iVBORw0KGgo=', 'filename': f'mobile_{i}.png', 'ext': 'png'}
            for i in (1, 2, 3)
        ]
        with pytest.raises(lp.LocalProfilesError):
            await sb.submit_local_profile(
                'prof_1',
                'sess-img-rb',
                'sub-img-rb',
                'Three images',
                image_attachments=img_payloads,
                authorize=lambda: None,
            )
        detached = [p['path'] for m, p in rpc_calls if m == 'image.detach']
        assert detached == ['/tmp/img_1.png', '/tmp/img_2.png']

    asyncio.run(run())


# --- Re-Audit Remediation Tests (N1, N3, N4, N9, N11, N12) ---

def test_n1_emoji_utf16_offsets_preserve_exact_text_across_chunks_and_snapshot():
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry, _utf16_len

    backend = StockHermesBackend(hermes_home=Path('C:/nonexistent-hermes-test'))
    entry = _ProfileEntry(ref='prof_1', name='default', label='Default', profile_id='pid-1', home='C:/h')
    backend._profiles[entry.ref] = entry
    backend._profiles_by_name[entry.name] = entry
    emitted: list[dict] = []
    backend.on_live_stream_event = emitted.append

    parts = ['Gotowe 🚀', ' wdrozenie 🎉', ' koniec ok']
    for idx, part in enumerate(parts):
        # Force separate flushes to verify UTF-16 offsets between chunks
        st = backend._live_sessions.get(('default', 'sess-emoji'))
        if st is not None:
            st.delta_last_flush_mono = 0.0
        backend._handle_ws_event({
            'method': 'event',
            'params': {
                'profile': 'default',
                'session_id': 'sess-emoji',
                'type': 'message.delta',
                'payload': {'text': part},
                'sequence': idx + 1,
            },
        })
    deltas = [e for e in emitted if e.get('type') == 'chat_delta']
    assert len(deltas) == 3
    # Reconstruct using UTF-16 code units exactly like Kotlin String.length / take(offset)
    buf_utf16 = b''
    for ev in deltas:
        assert ev['offset'] == len(buf_utf16) // 2
        buf_utf16 += ev['delta'].encode('utf-16-le')
        assert ev['total_length'] == len(buf_utf16) // 2
    assert buf_utf16.decode('utf-16-le') == 'Gotowe 🚀 wdrozenie 🎉 koniec ok'
    snap = backend.get_live_session_snapshot('prof_1', 'sess-emoji')[0]
    assert snap['total_length'] == _utf16_len('Gotowe 🚀 wdrozenie 🎉 koniec ok')
    assert snap['total_length'] == len('Gotowe 🚀 wdrozenie 🎉 koniec ok') + 2


def test_n4_redacts_json_env_urls_cli_jwt_gho_and_raw_tool_calls():
    from hermes_mobile_bridge.view_projection import project_display_row, redact_operation_text

    fake_jwt = 'eyJ' + 'hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c'
    fake_gho = 'gho' + '_1234567890abcdef123456'
    sample = (
        '{"api_key":"secret_json_1","password":"secret_json_2","Authorization":"Basic dXNlcjpwYXNz"} '
        'DB_PASSWORD=db_pass_val OPENAI_API_KEY=openai_val GITHUB_TOKEN=gh_tok_val '
        'https://alice:url_secret_pw@example.com/api?access_token=qs_tok_val '
        f'--password cli_pass_val -u curluser:curlpass {fake_jwt} {fake_gho}'
    )
    masked = redact_operation_text(sample)
    for leaked in (
        'secret_json_1', 'secret_json_2', 'dXNlcjpwYXNz',
        'db_pass_val', 'openai_val', 'gh_tok_val',
        'url_secret_pw', 'qs_tok_val', 'cli_pass_val', 'curluser:curlpass',
        fake_jwt, fake_gho,
    ):
        assert leaked not in masked, f'Secret leaked after redaction: {leaked} in {masked}'

    # Raw assistant.tool_calls and display_metadata.arguments must also be redacted
    asst = project_display_row(
        {
            'id': 'a-sec',
            'role': 'assistant',
            'content': '',
            'tool_calls': [
                {
                    'id': 'tc-sec',
                    'function': {
                        'name': 'terminal',
                        'arguments': json.dumps({'command': f'curl -u root:topsecretpw https://x.test?token={fake_gho}'}),
                    },
                },
            ],
            'display_metadata': {'arguments': {'password': 'dm_secret_password'}},
        },
        fallback_id='raw-sec',
    )
    assert asst is not None
    dumped = json.dumps(asst)
    assert 'topsecretpw' not in dumped
    assert fake_gho not in dumped
    assert 'dm_secret_password' not in dumped


def test_redacts_secrets_inside_nested_json_tool_results():
    from hermes_mobile_bridge.stock_backend import _summarize_tool_result
    from hermes_mobile_bridge.view_projection import redact_operation_text

    def nest(text: str, levels: int) -> str:
        for _ in range(levels):
            text = json.dumps({'output': text, 'exit_code': 0})
        return text

    jwt = 'eyJ' + 'hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV'
    gho = 'gho' + '_1234567890abcdef123456'
    ghp = 'gh' + 'p_1234567890abcdef123456'
    samples = [
        ('{"api_key": "topSecretVal99"}', 'topSecretVal99'),
        ('{"password": "one SECRET three"}', 'SECRET three'),
        (json.dumps({'password': 'ab"cdSECRET'}), 'cdSECRET'),
        ('{"Authorization": "Basic dXNlcjpwYXNzMTIz"}', 'dXNlcjpwYXNzMTIz'),
        (f'ok\n{gho}', gho),
        (f'ok\n{ghp}', ghp),
        (f'ok\n{jwt}', jwt),
        ('ok\nBearer abcdef1234567890', 'abcdef1234567890'),
        ('ok\nhttps://alice:secretPass42@example.invalid/repo', 'secretPass42'),
        (r'https:\/\/alice:secretPass42@example.invalid\/repo', 'secretPass42'),
        ('A=1\nDB_PASSWORD=superSecretEnv123\nB=2', 'superSecretEnv123'),
        ('cli --password "hidden CliPass99" --verbose', 'CliPass99'),
    ]
    for raw, secret in samples:
        for levels in range(4):
            masked = redact_operation_text(nest(raw, levels))
            assert secret not in masked, f'level {levels}: {masked}'
            assert '[redacted]' in masked
        # The envelope stays valid JSON, so exit codes and error status stay readable.
        assert json.loads(redact_operation_text(nest(raw, 1)))['exit_code'] == 0
        summary = _summarize_tool_result({'result': nest(raw, 1)})
        assert summary is not None and secret not in summary

    plain = nest('{"name": "demo", "count": 3}\nzwykły tekst', 1)
    assert redact_operation_text(plain) == plain


def test_redacts_remaining_env_keys_connection_urls_and_curl_user():
    from hermes_mobile_bridge.stock_backend import _summarize_tool_args, _summarize_tool_result
    from hermes_mobile_bridge.view_projection import redact_operation_text

    samples = [
        ('SECRET_KEY=leakVal42', 'leakVal42'),
        ('SECRET_KEY_BASE=leakVal42', 'leakVal42'),
        ('DB_PASS=leakVal42', 'leakVal42'),
        ('MY_SERVICE_PASS=leakVal42', 'leakVal42'),
        ('dbPass: "leakVal42"', 'leakVal42'),
        ('{"auth": {"user": "bob", "pass": "leakVal42"}}', 'leakVal42'),
        ('MYSQL_PWD=leakVal42', 'leakVal42'),
        ('Server=db;Uid=sa;Pwd=leakVal42;', 'leakVal42'),
        ('ENCRYPTION_KEY=leakVal42', 'leakVal42'),
        ('{"signing_key": "leakVal42"}', 'leakVal42'),
        ('SUPABASE_SERVICE_ROLE_KEY=leakVal42', 'leakVal42'),
        ('AccountName=x;AccountKey=leakVal42==', 'leakVal42'),
        ('SSH_PASSPHRASE=leakVal42', 'leakVal42'),
        ('postgres://app:leakVal42@db.invalid:5432/main', 'leakVal42'),
        ('postgresql+asyncpg://app:p@leakVal42@db.invalid/main', 'leakVal42'),
        ('redis://:leakVal42@cache.invalid:6379/0', 'leakVal42'),
        ('mongodb+srv://app:leakVal42@db.invalid/x', 'leakVal42'),
        ('curl --user bob:leakVal42 https://example.invalid', 'leakVal42'),
        ('curl --user "bob:leak Val42" https://example.invalid', 'Val42'),
        ('curl --proxy-user=bob:leakVal42 https://example.invalid', 'leakVal42'),
        ('tool --secret-key leakVal42 --verbose', 'leakVal42'),
        ('tool --db-pass leakVal42 --verbose', 'leakVal42'),
    ]
    for raw, secret in samples:
        for levels in range(4):
            text = f'ok\n{raw}\nend'
            for _ in range(levels):
                text = json.dumps({'output': text, 'exit_code': 0})
            masked = redact_operation_text(text)
            assert secret not in masked, f'level {levels}: {masked}'
            assert '[redacted]' in masked
            if levels:
                assert json.loads(masked)['exit_code'] == 0
        assert secret not in (_summarize_tool_args({'args': {'command': raw}}) or '')
        assert secret not in (_summarize_tool_result({'result': {'output': raw}}) or '')

    for key in ('ENCRYPTION_KEY', 'DB_PASS', 'pass', 'passphrase', 'MYSQL_PWD', 'access_key'):
        assert _summarize_tool_args({'args': {key: 'x1'}}) == f'{key}=[redacted]'


def test_redaction_keeps_ordinary_operation_text():
    from hermes_mobile_bridge.view_projection import redact_operation_text

    for plain in (
        'PWD=/home/demo/project',
        'first_pass: 120 ms, pass: 12, fail: 0',
        '{"pass": 120, "fail": 3, "bypass": "never"}',
        'public_key=abcdef primary_key=user_id cache_key=page:1',
        'max_tokens=4000 token_count=512',
        'http://localhost:8080/path',
        '{"url":"http://localhost:8080","mail":"demo@example.invalid"}',
        '{"url":"redis://localhost","port":"6379","mail":"demo@example.invalid"}',
        'ssh://git@example.invalid:22/repo',
        'docker run --user 1000:1000 image',
        'pip install --user package',
        'compass=north surpass: yes',
    ):
        assert redact_operation_text(plain) == plain


def test_display_metadata_redacts_every_operation_field_in_dict_and_string_form():
    from hermes_mobile_bridge.view_projection import project_display_row

    meta = {
        'command': 'DB_PASS=leakVal42 run',
        'result': {'output': 'postgres://app:leakVal42@db.invalid/x', 'password': 'leakVal42'},
        'result_preview': 'SECRET_KEY=leakVal42',
        'token_count': 512,
        'display_text': 'my own words password=kept1234',
    }
    for role in ('tool', 'assistant'):
        for value in (meta, json.dumps(meta), 'broken { SECRET_KEY=leakVal42'):
            row = project_display_row(
                {'id': 'm1', 'role': role, 'name': 'terminal', 'content': 'ok', 'display_metadata': value},
                fallback_id='raw-1',
            )
            assert row is not None
            assert 'leakVal42' not in json.dumps(row), (role, value)
            got = row.get('display_metadata')
            got = json.loads(got) if isinstance(got, str) and got.startswith('{') else got
            if value != 'broken { SECRET_KEY=leakVal42':
                assert got['token_count'] == 512
                assert got['display_text'] == meta['display_text']


def test_redaction_stays_linear_on_quote_and_backslash_runs():
    import time

    from hermes_mobile_bridge.view_projection import redact_operation_text

    started = time.perf_counter()
    for text in ('\\' * 60_000, '\\"' * 30_000, 'password="' * 6_000, 'password=\\"' * 5_000, 'password=' + '\\' * 60_000,
                 '--user=' * 20_000, '://a:' * 20_000, '://' + 'a' * 100_000, 'pass_' * 20_000):
        redact_operation_text(text)
    assert time.perf_counter() - started < 3.0


def test_n9_n11_n12_ws_reconnect_refresh_tilde_label_and_deterministic_lru():
    from hermes_mobile_bridge.notifications import MAX_DEVICES
    from hermes_mobile_bridge.stock_backend import (
        StockHermesBackend,
        _ProfileEntry,
        _safe_project_label,
    )

    # N11: ~/sekret/proj strips to 'proj'
    assert _safe_project_label('~/sekret/proj') == 'proj'
    assert _safe_project_label('foo/bar/baz') == 'baz'

    # N9: WS reconnect clears live sessions, cancels orphaned timers, and emits chat_refresh
    backend = StockHermesBackend(hermes_home=Path('C:/nonexistent-hermes-test'))
    entry = _ProfileEntry(ref='prof_1', name='default', label='Default', profile_id='pid-1', home='C:/h')
    backend._profiles[entry.ref] = entry
    backend._profiles_by_name[entry.name] = entry
    emitted: list[dict] = []
    backend.on_live_stream_event = emitted.append

    backend._handle_ws_event({
        'method': 'event',
        'params': {
            'profile': 'default',
            'session_id': 'sess-rec',
            'type': 'message.delta',
            'payload': {'text': 'partial'},
            'sequence': 1,
        },
    })
    stale_state = backend._live_sessions[('default', 'sess-rec')]
    stale_state.delta_pending = 'late_orphan'
    backend._clear_live_sessions_with_refresh(reason='ws_reconnect')
    # Orphaned timer flush after clear must be a no-op
    before_orphan = len(emitted)
    backend._flush_pending_delta('default', 'sess-rec', stale_state)
    assert len(emitted) == before_orphan
    assert any(e.get('type') == 'chat_refresh' and e.get('reason') == 'ws_reconnect' for e in emitted)

    # N12: deterministic LRU eviction over MAX_DEVICES evicts the oldest inactive device
    hub = DirectNotificationHub()
    for i in range(MAX_DEVICES + 2):
        hub.publish(f'dev-{i:03d}', 'completed', kind='completed')
    assert 'dev-000' not in hub._buffers
    assert 'dev-001' not in hub._buffers
    assert f'dev-{MAX_DEVICES + 1:03d}' in hub._buffers


def test_low_fixes_redaction_utf16_project_label_and_linear_jwt():
    import time

    from hermes_mobile_bridge.stock_backend import _safe_project_label, _utf16_len
    from hermes_mobile_bridge.view_projection import (
        _redact_display_metadata,
        redact_operation_text,
    )

    # LOW-4: trailing literal backslash in JSON secret stays valid JSON across levels 0..3
    raw_bs = json.dumps({'password': 'abc\\', 'exit_code': 0})
    for levels in range(4):
        s = raw_bs
        for _ in range(levels):
            s = json.dumps({'output': s, 'exit_code': 0})
        masked = redact_operation_text(s)
        parsed = json.loads(masked)
        assert parsed['exit_code'] == 0, (levels, masked)
        assert 'abc' not in masked

    # LOW-2: unquoted KEY=val in multiline JSON preserves subsequent lines after \n across levels 0..3
    for levels in range(4):
        s = 'A=1\nSECRET_KEY=leakVal42\nB=2'
        for _ in range(levels):
            s = json.dumps({'output': s, 'exit_code': 0})
        masked = redact_operation_text(s)
        assert 'leakVal42' not in masked
        assert 'B=2' in masked, (levels, masked)
        if levels:
            assert json.loads(masked)['exit_code'] == 0

    # LOW-3 + CLI -u / mysql / sshpass: preserve ordinary URLs & flags while masking real credentials
    for plain in (
        "{'url':'http://localhost:8080','mail':'demo@example.invalid'}",
        'https://api.example.com:8443?contact=alice@example.com',
        'http://localhost:8080,alice@example.com',
        'http://localhost:8080#section@top',
        '[http://localhost:8080](mailto:alice@example.com)',
        'http://localhost:8080;owner=alice@example.com',
        'git push -u origin main',
        'python -u script.py',
        'docker run -u 1000:1000 img',
        'mysql -P3306 db',
        'mysql -u root -p db',
        'api_key=[redacted]',
    ):
        assert redact_operation_text(plain) == plain, plain

    for raw, secret in (
        ('curl -u bob:curlPass88 https://example.invalid', 'curlPass88'),
        ('curl -u "bob:curl Pass88" https://example.invalid', 'Pass88'),
        ('mysql -pleakVal42 db', 'leakVal42'),
        ('mysql -u root -pleakVal42 db', 'leakVal42'),
        ('sshpass -p leakVal42 ssh host', 'leakVal42'),
        ('sshpass -pleakVal42 ssh host', 'leakVal42'),
    ):
        masked = redact_operation_text(raw)
        assert secret not in masked and '[redacted]' in masked, (raw, masked)

    # LOW-5: bounded auth + credential key matching in display_metadata
    dm = _redact_display_metadata({
        'author': 'Jan Kowalski',
        'authority': 'pc-1',
        'auth_method': 'passkey',
        'auth': 'secretAuth1',
        'credential': 'secretCred2',
    })
    assert dm['author'] == 'Jan Kowalski'
    assert dm['authority'] == 'pc-1'
    assert dm['auth_method'] == 'passkey'
    assert dm['auth'] == '[redacted]'
    assert dm['credential'] == '[redacted]'

    # Linear JWT regex performance on 80 KB adversarial input
    jwt_adv = ('ey' + 'Jaaaaaaaa-') * 6666
    t0 = time.perf_counter()
    redact_operation_text(jwt_adv)
    assert time.perf_counter() - t0 < 0.5

    # _utf16_len handles lone surrogates via surrogatepass
    assert _utf16_len('a\ud800b') == 3

    # _safe_project_label preserves human slash names while still stripping filesystem paths
    assert _safe_project_label('AC/DC') == 'AC/DC'
    assert _safe_project_label('UI/UX') == 'UI/UX'
    assert _safe_project_label('~/sekret/proj') == 'proj'
    assert _safe_project_label('a/b/proj') == 'proj'
