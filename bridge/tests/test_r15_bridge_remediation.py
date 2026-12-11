"""Regression tests for v0.5.0-r15 Bridge and PC Tools technical findings."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from hermes_mobile_bridge.attachments import (
    materialize_clean_attachment,
    prune_materialized_attachments,
)
from hermes_mobile_bridge.notifications import DirectNotificationHub, dispatch_events
from hermes_mobile_bridge.reply_media import ReplyMediaRegistry
from hermes_mobile_bridge.staging import Staging
from hermes_mobile_bridge.store import Store

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_tool(name: str):
    path = REPO_ROOT / 'tools' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_r15_06_materialize_protects_active_attachments(tmp_path: Path):
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    raw_a = b'hello active document'
    sha_a = hashlib.sha256(raw_a).hexdigest()
    path_a = materialize_clean_attachment(
        data_dir, 'p1', 's1', 'art-active', 'a.txt', 'text/plain', raw_a, sha_a,
    )
    assert path_a.is_file()
    old_ts = time.time() - 9000
    os.utime(path_a, (old_ts, old_ts))

    raw_b = b'second document'
    sha_b = hashlib.sha256(raw_b).hexdigest()
    path_b = materialize_clean_attachment(
        data_dir, 'p1', 's1', 'art-new', 'b.txt', 'text/plain', raw_b, sha_b,
        protected_artifact_ids={'art-active'},
    )
    assert path_b.is_file()
    assert path_a.is_file(), 'Active protected attachment must survive materialization of a new doc'

    removed = prune_materialized_attachments(data_dir, protected_artifact_ids=set())
    assert removed >= 1
    assert not path_a.exists()


def test_r15_18_staging_put_507_and_fsync_error_never_leave_ghost_rows(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / 'meta.sqlite3', profile='default')
    with store.transaction() as db:
        db.execute("INSERT INTO devices(id, profile, name, status) VALUES('dev1', 'default', 'Phone', 'approved')")
    protected_ids: set[str] = set()
    (tmp_path / 'staging').mkdir()
    stg = Staging(
        store,
        tmp_path / 'staging',
        ttl_seconds=3600,
        quota_files=10,
        quota_bytes=100,
        protected_ids_provider=lambda: set(protected_ids),
    )

    res_prot = stg.put('dev1', 's1', 'text/plain', b'A' * 60, lambda: None)
    res_term = stg.put('dev1', 's1', 'text/plain', b'B' * 30, lambda: None)
    with store.transaction() as db:
        db.execute(
            "UPDATE artifacts SET lifecycle='submitted' WHERE id IN (?,?)",
            (res_prot['artifact_id'], res_term['artifact_id']),
        )
    protected_ids.add(res_prot['artifact_id'])

    with pytest.raises(HTTPException) as exc:
        stg.put('dev1', 's1', 'text/plain', b'C' * 50, lambda: None)
    assert exc.value.status_code == 507
    _row, data_term = stg.read(res_term['artifact_id'], 'dev1')
    assert data_term == b'B' * 30

    def _boom_fsync(_fd):
        raise OSError('disk full')

    monkeypatch.setattr(os, 'fsync', _boom_fsync)
    with pytest.raises(OSError):
        stg.put('dev1', 's1', 'text/plain', b'D' * 40, lambda: None)
    _row2, data_term2 = stg.read(res_term['artifact_id'], 'dev1')
    assert data_term2 == b'B' * 30


def test_r15_22_dispatch_events_blocks_contradictory_terminal_push(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', profile='default')
    with store.transaction() as db:
        db.execute(
            "INSERT INTO devices(id, profile, name, status) VALUES('dev1', 'default', 'Phone', 'approved')"
        )
    hub = DirectNotificationHub()
    sent1 = dispatch_events(store, hub, [{
        'session_id': 'p1:s1',
        'identity': '3:turn-3',
        'event': 'completed',
        'request_ref': 'a' * 64,
    }])
    assert sent1 == 1
    sent2 = dispatch_events(store, hub, [{
        'session_id': 'p1:s1',
        'identity': '3:turn-3',
        'event': 'failed',
        'request_ref': 'b' * 64,
    }])
    assert sent2 == 0, 'Contradictory failed push for same identity must be suppressed'


def test_r15_23_reply_media_inspect_cache_avoids_rereading_video(tmp_path: Path, monkeypatch):
    mp4 = tmp_path / 'clip.mp4'
    mp4.write_bytes(b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41' + b'\x00' * 32)
    reg = ReplyMediaRegistry(allowed_roots=(tmp_path,), allow_workspace=False)
    page = {
        'session_id': 's1',
        'messages': [{'row_id': 1, 'role': 'assistant', 'text': f'MEDIA: {mp4}'}],
    }

    stream_calls = 0
    orig_stream = reg._stream_inspect_fd

    def _counting_stream(*args, **kwargs):
        nonlocal stream_calls
        stream_calls += 1
        return orig_stream(*args, **kwargs)

    monkeypatch.setattr(reg, '_stream_inspect_fd', _counting_stream)
    out1 = reg.enrich_view_page(page, profile_ref='p1', device_id='dev1')
    out2 = reg.enrich_view_page(page, profile_ref='p1', device_id='dev1')
    assert stream_calls == 1, f'Expected 1 body read (2nd cached), got {stream_calls}'
    m1 = out1['messages'][0]['display_metadata']['reply_media'][0]
    m2 = out2['messages'][0]['display_metadata']['reply_media'][0]
    assert m1['sha256'] == m2['sha256']
    assert m1['media_id'] == m2['media_id']

    ws_dir = tmp_path / 'ws'
    ws_dir.mkdir()
    ws_mp4 = ws_dir / 'ws.mp4'
    ws_mp4.write_bytes(b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41' + b'\x00' * 32)
    reg_ws = ReplyMediaRegistry(
        allowed_roots=(),
        allow_workspace=True,
        workspace_max_age_seconds=60,
        workspace_media_max_age_seconds=60,
    )
    reg_ws.set_profile_workspace_roots('p1', (ws_dir,))
    ws_page = {
        'session_id': 's1',
        'messages': [{'row_id': 2, 'role': 'assistant', 'text': f'MEDIA: {ws_mp4}'}],
    }
    now_ts = time.time()
    fresh = reg_ws.enrich_view_page(ws_page, profile_ref='p1', device_id='dev1', now=now_ts)
    assert 'reply_media' in (fresh['messages'][0].get('display_metadata') or {})
    stale = reg_ws.enrich_view_page(ws_page, profile_ref='p1', device_id='dev1', now=now_ts + 3600)
    assert 'reply_media' not in (stale['messages'][0].get('display_metadata') or {})


def test_r15_03_24_30_41_stock_backend_view_lookup_and_idle_cleanup():
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _LiveSessionState, _ProfileEntry

    backend = StockHermesBackend(Path('D:/synthetic-home'), allow_mutations=True, allow_images=False)
    backend._instance_id = 'inst-1'
    backend._authority_epoch = 1
    entry = _ProfileEntry(
        name='default',
        label='Default',
        home=Path('D:/synthetic-home'),
        profile_id='prof-1',
        ref='p-default',
    )
    backend._profiles = {'p-default': entry}

    img_path = 'C:/synthetic/out.png'
    raw_db = [{'id': i, 'role': 'user', 'content': f'old {i}'} for i in range(23)]
    raw_db.append({'id': 23, 'role': 'tool', 'tool_name': 'image_generate', 'content': json.dumps({'path': img_path})})
    raw_db.append({'id': 24, 'role': 'assistant', 'content': 'Gotowe'})
    raw_db.extend({'id': 25 + i, 'role': 'assistant', 'content': 'h', 'display_kind': 'hidden'} for i in range(61))
    raw_db.extend({'id': 86 + i, 'role': 'user', 'content': f'new {i}'} for i in range(14))
    assert len(raw_db) == 100

    http_calls: list[dict] = []

    async def fake_ensure_connected():
        return None

    async def fake_native_http(_pid, _method, _path, params=None):
        http_calls.append(dict(params or {}))
        lim = int((params or {}).get('limit', 15))
        off = int((params or {}).get('offset', 0))
        end = len(raw_db) - off
        start = max(0, end - lim)
        return {'messages': raw_db[start:end] if end > 0 else []}

    backend.ensure_connected = fake_ensure_connected
    backend._native_http = fake_native_http

    page = asyncio.run(backend.view_local_profile('p-default', 's1', limit=15, authorize=lambda: None))
    assert page['window']['visible_head'].startswith('vis-')
    assert len(page['messages']) == 15
    assert page['messages'][0]['row_id'] == 24
    assert page['messages'][0]['display_metadata']['_boundary_tool_media'] == [img_path]

    http_calls.clear()
    found = asyncio.run(backend.find_local_profile_message('p-default', 's1', 5, authorize=lambda: None))
    assert len(found['messages']) == 1
    assert found['messages'][0]['id'] == 5
    assert len(http_calls) == 1 and http_calls[0]['limit'] == 500

    live = _LiveSessionState(
        attached=True,
        execution_state='running',
        execution_generation=2,
        active_tool='terminal',
        stage='tool',
        streaming_text='partial',
    )
    backend._live_sessions[('default', 's1')] = live

    async def fake_ws_rpc(method, _params, **_kw):
        assert method == 'session.resume'
        return {'running': False, 'execution_generation': 2}

    backend._ws_rpc = fake_ws_rpc
    st = asyncio.run(backend.state_local_profile('p-default', 's1', authorize=lambda: None))
    assert st['execution_state'] == 'idle'
    assert 'active_tool' not in st
    assert 'stage' not in st
    assert 'streaming_text' not in st


def test_r15_37_run_init_preserves_voice_enabled_unless_reset_options(tmp_path: Path):
    setup_mod = _load_tool('hermes_mobile_setup')
    root = tmp_path / 'repo'
    (root / 'desktop').mkdir(parents=True)
    (root / 'tools').mkdir(parents=True)
    (root / 'tools' / 'desktop_port_server.py').write_text('# stub\n', encoding='utf-8')
    hermes_home = tmp_path / 'hermes'
    hermes_home.mkdir()
    cfg_path = root / 'desktop' / 'desktop-app.json'
    cfg_path.write_text(
        json.dumps({
            'version': 1,
            'profile': 'default',
            'backend_mode': 'stock',
            'voice_enabled': False,
            'allow_local_exports': True,
            'port': 9443,
        }),
        encoding='utf-8',
    )

    res = setup_mod.run_init(
        project_root=root,
        hostname='pc.example.ts.net',
        bind='100.64.0.10',
        hermes_home=hermes_home,
        backend_mode='stock',
        apply=True,
        force=True,
        lock_acl=False,
        generate_tls=False,
        reset_options=False,
    )
    written = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert written['voice_enabled'] is False
    assert written['allow_local_exports'] is True
    assert written['port'] == 9443
    assert 'voice_enabled' in res['preserved_keys']

    res_reset = setup_mod.run_init(
        project_root=root,
        hostname='pc.example.ts.net',
        bind='100.64.0.10',
        hermes_home=hermes_home,
        backend_mode='stock',
        apply=True,
        force=True,
        lock_acl=False,
        generate_tls=False,
        reset_options=True,
    )
    written_reset = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert written_reset['voice_enabled'] is True
    assert written_reset['allow_local_exports'] is False
    assert written_reset['port'] == 8443
    assert 'voice_enabled' not in res_reset['preserved_keys']


def test_r15_38_39_health_probe_and_verify_bridge_started(tmp_path: Path, monkeypatch):
    setup_mod = _load_tool('hermes_mobile_setup')
    wizard_mod = _load_tool('hermes_mobile_wizard')

    # R15-38: HTTPError 500 -> reachable=False
    class _ErrOpener:
        def open(self, _req, timeout=4):
            raise urllib.error.HTTPError('https://pc.example.ts.net:8443/mobile/v1/health', 500, 'ERR', {}, None)

    monkeypatch.setattr(setup_mod.urllib.request, 'build_opener', lambda *_a, **_k: _ErrOpener())
    p500 = setup_mod._probe_bridge_health('https://pc.example.ts.net:8443/mobile/v1/health')
    assert p500['reachable'] is False
    assert p500['status'] == 500
    assert p500['error'] == 'HTTPError'

    # R15-38 + R15-39: verify_bridge_started checks HTTP 500, non-Bridge 200, dead PID, mismatched port, and live PID
    root = tmp_path / 'repo'
    (root / '.private' / 'bridge').mkdir(parents=True)
    hermes_home = tmp_path / 'hermes'
    hermes_home.mkdir()
    fake_cfg = {
        'hostname': 'pc.example.ts.net',
        'bind': '100.64.0.10',
        'port': 8443,
        'expected_profile_id': str(hermes_home),
        'python_executable': str(root / 'bridge' / '.venv' / 'Scripts' / 'python.exe'),
    }
    monkeypatch.setattr(setup_mod, '_inspect_desktop_app_config', lambda *_a, **_k: {'valid': True, 'config': fake_cfg})

    ok500, _ = wizard_mod.verify_bridge_started(
        root, setup_mod, probe_fn=lambda _u: {'reachable': False, 'status': 500, 'error': 'HTTPError'},
    )
    assert ok500 is False

    status_file = root / '.private' / 'bridge' / 'status.json'
    now_iso = datetime.now(timezone.utc).isoformat()
    status_file.write_text(json.dumps({
        'pid': 12345,
        'started_at': now_iso,
        'bind': '100.64.0.10',
        'port': 8443,
        'expected_profile_id': str(hermes_home),
        'bridge': 'waiting_for_hermes',
    }), encoding='utf-8')

    # Dead PID -> False
    ok_dead, _ = wizard_mod.verify_bridge_started(
        root, setup_mod,
        probe_fn=lambda _u: {'reachable': False, 'error': 'ConnectionRefusedError'},
        pid_check_fn=lambda *_a: False,
    )
    assert ok_dead is False

    # Live matching PID -> True
    ok_live, _ = wizard_mod.verify_bridge_started(
        root, setup_mod,
        probe_fn=lambda _u: {'reachable': False, 'error': 'ConnectionRefusedError'},
        pid_check_fn=lambda *_a: True,
    )
    assert ok_live is True

    # Port mismatch -> False
    status_file.write_text(json.dumps({
        'pid': 12345,
        'started_at': now_iso,
        'bind': '100.64.0.10',
        'port': 9999,
        'expected_profile_id': str(hermes_home),
        'bridge': 'waiting_for_hermes',
    }), encoding='utf-8')
    ok_port, _ = wizard_mod.verify_bridge_started(
        root, setup_mod,
        probe_fn=lambda _u: {'reachable': False, 'error': 'ConnectionRefusedError'},
        pid_check_fn=lambda *_a: True,
    )
    assert ok_port is False


def test_r15_40_47_wizard_reset_and_autostart_summary(tmp_path: Path):
    wizard_mod = _load_tool('hermes_mobile_wizard')

    class _Var:
        def __init__(self, v):
            self.v = v

        def set(self, v):
            self.v = v

    fvars = {
        'host': _Var('old.example.ts.net'),
        'bind': _Var('100.64.0.9'),
        'hermes': _Var('C:/old'),
        'force_cfg': _Var(True),
        'lock_acl': _Var(False),
    }
    wizard_mod.reset_wizard_repo_form_vars(fvars)
    assert fvars['host'].v == ''
    assert fvars['bind'].v == ''
    assert fvars['hermes'].v == ''
    assert fvars['force_cfg'].v is False
    assert fvars['lock_acl'].v is True

    msg_auto_fail = wizard_mod.format_install_completion_message(autostart_failed=True, bridge_start_failed=False)
    assert 'pomyślnie' not in msg_auto_fail.lower()
    assert 'autostart' in msg_auto_fail.lower()

    doc = {'bridge_venv_ready': True, 'desktop_app_config_valid': True, 'private_dir_acl': {'restricted': True}}
    items_fail, all_ok_fail = wizard_mod.build_done_summary(doc, 1, autostart_registered=False, autostart_failed=True)
    assert all_ok_fail is False
    assert any(('autostart' in lbl.lower() or 'auto-start' in lbl.lower()) and lvl == 'err' for lbl, _, lvl in items_fail)

    assert wizard_mod.is_bridge_autostart_registered(tmp_path) is False
    (tmp_path / 'HermesMobileBridge.lnk').write_bytes(b'lnk')
    assert wizard_mod.is_bridge_autostart_registered(tmp_path) is True


def test_r15_49_export_public_snapshot_surfaces_failure_reasons(tmp_path: Path, monkeypatch):
    exp_mod = _load_tool('export_public_snapshot')

    class _FakeProc:
        def __init__(self, rc: int, stdout, stderr=''):
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        info = tarfile.TarInfo('README.md')
        payload = b'# hello\n'
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    tar_bytes = buf.getvalue()

    def _fake_run(cmd, **_kw):
        if 'archive' in cmd:
            return _FakeProc(0, tar_bytes, b'')
        return _FakeProc(
            1,
            json.dumps({
                'tracked_files_scanned': 1,
                'files_read': 0,
                'files_unreadable_count': 1,
                'files_unreadable': ['README.md'],
                'tracked_secrets_clean': True,
                'runtime_code_clean': True,
                'signing_template_ready': False,
                'installer_ready': False,
                'advisory_findings_count': 0,
                'forbidden_files': [],
                'runtime_findings': [],
                'advisory_findings': [],
                'open_source_gate_ready': False,
            }),
        )

    monkeypatch.setattr(exp_mod.subprocess, 'run', _fake_run)
    res = exp_mod.export_public_snapshot(repo_root=tmp_path, output_dir=tmp_path / 'out')
    assert res['passed'] is False
    assert 'unreadable_files' in res['failure_reasons']
    assert 'signing_template_not_ready' in res['failure_reasons']
    assert 'installer_not_ready' in res['failure_reasons']
    assert res['audit']['files_unreadable_count'] == 1
    assert res['audit']['installer_ready'] is False


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows PowerShell script test')
def test_r15_48_start_hermes_bridge_ps1_resolves_relative_app_config():
    ps1 = (REPO_ROOT / 'tools' / 'Start-HermesBridge.ps1').read_text(encoding='utf-8')
    assert 'GetUnresolvedProviderPathFromPSPath($AppConfig)' in ps1
    assert '[IO.Path]::IsPathRooted($Path)' in ps1


def test_r15_15_steer_rejects_blank_status_and_normalizes_whitespace(tmp_path: Path):
    from hermes_mobile_bridge import local_profiles as lp
    from hermes_mobile_bridge.stock_backend import StockHermesBackend

    backend = StockHermesBackend(hermes_home=tmp_path)
    backend._profiles = {'p1': type('E', (), {'name': 'default', 'profile_ref': 'p1'})()}
    backend._resolve_profile = lambda ref: backend._profiles[ref]

    async def _noop_ensure():
        return None

    async def _fake_attach(entry, session_id):
        return type('L', (), {'execution_generation': 1})()

    reply_box: list[dict] = [{'status': '   '}]

    async def _fake_rpc(method, params):
        assert method == 'session.steer'
        return reply_box[0]

    backend.ensure_connected = _noop_ensure
    backend._ensure_session_attached = _fake_attach
    backend._ws_rpc = _fake_rpc

    with pytest.raises(lp.LocalProfilesError) as exc_info:
        asyncio.run(backend.steer_local_profile('p1', 'sess-1', 'korekta', 1, authorize=lambda: None))
    assert exc_info.value.code == 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'

    reply_box[0] = {'status': ' redirected '}
    res = asyncio.run(backend.steer_local_profile('p1', 'sess-1', 'korekta', 1, authorize=lambda: None))
    assert res['status'] == 'redirected'
    assert res['delivered'] is True

    reply_box[0] = {'status': ' completed ', 'delivered': False}
    res2 = asyncio.run(backend.steer_local_profile('p1', 'sess-1', 'korekta', 1, authorize=lambda: None))
    assert res2['status'] == 'completed'
    assert res2['delivered'] is False


def test_r15_25_zip_central_directory_limits_and_traversal_return_distinct_errors(tmp_path: Path):
    import io
    import zipfile
    from fastapi.testclient import TestClient
    from hermes_mobile_bridge.api import create_app

    pc_id = 'a' * 64

    class _MinimalBackend:
        _expected_runtime = 'rt-1'
        generation = 1
        local_profiles_available = True
        local_profiles_write_available = True
        local_profiles_pc = pc_id
        _allow_images = True

        async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
            if authorize:
                authorize()
            return {'profiles': [{'ref': 'prof_shop', 'label': 'Shop'}]}

    store = Store(tmp_path / 'meta.sqlite3', profile='default')
    try:
        invite = store.invite()
        device_id = store.request_pairing(invite, 'Phone-r15-25')
        store.approve_pairing(device_id)
        issued = store.poll_pairing(device_id, invite)
        store.set_local_profiles(device_id, pc=pc_id)
        tok = issued['access_token']
        app = create_app(store, _MinimalBackend(), tmp_path / 'artifacts')
        headers = {
            'Authorization': f'Bearer {tok}',
            'X-Hermes-Profile-Ref': 'prof_shop',
        }
        client = TestClient(app, base_url='https://hermes-pc.example.ts.net')

        # 1. ZIP with 2001 tiny entries (< 10 MiB compressed) -> HTTP 413 ZIP_ARCHIVE_LIMIT_EXCEEDED (not 415)
        buf_many = io.BytesIO()
        with zipfile.ZipFile(buf_many, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for i in range(2001):
                zf.writestr(f'f{i}.txt', b'a')
        r_many = client.post(
            '/mobile/v1/uploads',
            headers=headers,
            data={'session_id': 'sess-1'},
            files={'file': ('many.zip', buf_many.getvalue(), 'application/zip')},
        )
        assert r_many.status_code == 413
        assert r_many.json()['detail']['code'] == 'ZIP_ARCHIVE_LIMIT_EXCEEDED'

        # 2. ZIP expansion bomb (> 100 MiB uncompressed) -> HTTP 413 ZIP_ARCHIVE_LIMIT_EXCEEDED
        buf_bomb = io.BytesIO()
        with zipfile.ZipFile(buf_bomb, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('zero.bin', b'\x00' * (101 * 1024 * 1024))
        r_bomb = client.post(
            '/mobile/v1/uploads',
            headers=headers,
            data={'session_id': 'sess-1'},
            files={'file': ('bomb.zip', buf_bomb.getvalue(), 'application/zip')},
        )
        assert r_bomb.status_code == 413
        assert r_bomb.json()['detail']['code'] == 'ZIP_ARCHIVE_LIMIT_EXCEEDED'

        # 3. ZIP with traversal member -> HTTP 422 UNSAFE_ZIP_MEMBER (not 415)
        buf_trav = io.BytesIO()
        with zipfile.ZipFile(buf_trav, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('../escape.txt', b'evil')
        r_trav = client.post(
            '/mobile/v1/uploads',
            headers=headers,
            data={'session_id': 'sess-1'},
            files={'file': ('trav.zip', buf_trav.getvalue(), 'application/zip')},
        )
        assert r_trav.status_code == 422
        assert r_trav.json()['detail']['code'] == 'UNSAFE_ZIP_MEMBER'
    finally:
        store.close()


def test_r15_45_app_update_store_distinguishes_unconfigured_and_no_package_published(tmp_path: Path):
    from hermes_mobile_bridge.app_updates import AppUpdateStore

    signer = 'a' * 64
    pkg = 'org.hermesmobile.app.preview'

    # 1. No local manifest + GitHub updates disabled -> NO_SOURCE_CONFIGURED
    unconfigured = AppUpdateStore(
        tmp_path / 'ota_none',
        expected_package_id=pkg,
        expected_signer_sha256=signer,
        github_repo=None,
        check_github_updates=False,
    )
    res_unconf = unconfigured.latest()
    assert res_unconf == {'available': False, 'package_id': pkg, 'reason': 'NO_SOURCE_CONFIGURED'}

    # 2. GitHub updates enabled + configured, but release has no matching manifest/APK -> NO_PACKAGE_PUBLISHED
    def _empty_release_fetcher(_url: str, _max_bytes: int) -> bytes:
        return json.dumps({'tag_name': 'v0.5.0', 'assets': []}).encode('utf-8')

    configured_empty = AppUpdateStore(
        tmp_path / 'ota_empty_remote',
        expected_package_id=pkg,
        expected_signer_sha256=signer,
        github_repo='owner/hermes-mobile',
        check_github_updates=True,
        github_fetcher=_empty_release_fetcher,
    )
    res_empty = configured_empty.latest()
    assert res_empty == {'available': False, 'package_id': pkg, 'reason': 'NO_PACKAGE_PUBLISHED'}
