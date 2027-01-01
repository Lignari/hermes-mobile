"""Round 3 security hardening & unified installer regression tests."""
from __future__ import annotations

import importlib.util
import json
import struct
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.attachments import DOCX_MIME, sanitize_attachment_filename
from hermes_mobile_bridge.desktop_app import install_host_guard
from hermes_mobile_bridge.notifications import dispatch_events
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.voice_providers import (
    DEFAULT_ELEVENLABS_VOICE_ID,
    ElevenLabsClient,
    load_elevenlabs_voice_id,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PC_ID = 'a' * 64


def _load_setup_module():
    path = PROJECT_ROOT / 'tools' / 'hermes_mobile_setup.py'
    spec = importlib.util.spec_from_file_location('hermes_mobile_setup_r3', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules['hermes_mobile_setup_r3'] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_png(width: int, height: int) -> bytes:
    return (
        b'\x89PNG\r\n\x1a\n'
        + struct.pack('>I', 13)
        + b'IHDR'
        + struct.pack('>II', width, height)
        + b'\x08\x02\x00\x00\x00'
        + b'\x00' * 16
    )


class _StubBackend:
    local_profiles_pc = PC_ID
    local_profiles_available = True
    local_profiles_write_available = True
    _expected_runtime = ('inst-r3', 'prof-r3', 1)
    generation = 'gen-r3'

    async def capabilities(self):
        return {'configured': True, 'connected': True, 'session_authority': True, 'files': True}

    async def list_sessions(self):
        return [{'session_id': 'sess-1'}]

    async def exact_session_access(self, session_id, authorize=None):
        return {'session_id': session_id}

    async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
        if method == lp.INVENTORY:
            return {'sessions': [{'session_id': 'sess-shared', 'title': 'Demo'}]}
        return {}

    async def mutate_local_profile(self, profile_ref, session_id, operation, *, title=None, pinned=None, authorize=None):
        return {'applied': True, 'result': {'session_id': session_id, 'pinned': pinned}}

    async def close(self):
        return None


def _pair_device(store: Store, name: str) -> tuple[str, str]:
    inv = store.invite()
    dev = store.request_pairing(inv, name)
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, inv)
    store.set_local_profiles(dev, pc=PC_ID)
    return dev, issued['access_token']


def test_health_endpoint_enforces_ip_rate_limit(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        app = create_app(store, _StubBackend(), tmp_path / 'artifacts')
        client = TestClient(app, base_url='https://hermes-pc.example.ts.net')
        for _ in range(60):
            r = client.get('/mobile/v1/health')
            assert r.status_code == 200
        limited = client.get('/mobile/v1/health')
        assert limited.status_code == 429
        assert limited.headers.get('retry-after') == '60'
    finally:
        store.close()


def test_legacy_upload_rejects_decompression_bomb_and_artifact_download_supports_docx(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        _, token = _pair_device(store, 'Phone-A')
        app = create_app(store, _StubBackend(), tmp_path / 'artifacts')
        client = TestClient(app, base_url='https://hermes-pc.example.ts.net')

        # Legacy (non-addressed) upload rejects 30000x30000 PNG bomb with 413
        bomb = client.post(
            '/mobile/v1/uploads',
            headers={'Authorization': f'Bearer {token}'},
            data={'session_id': 'sess-1'},
            files={'file': ('bomb.png', _make_png(30000, 30000), 'image/png')},
        )
        assert bomb.status_code == 413

        # Addressed DOCX upload + GET /mobile/v1/artifacts/{id} does not crash with KeyError
        import io as _io
        import zipfile as _zipfile
        _zbuf = _io.BytesIO()
        with _zipfile.ZipFile(_zbuf, 'w') as _zf:
            _zf.writestr('[Content_Types].xml', b'<Types/>')
            _zf.writestr('word/document.xml', b'<w:document/>')
        docx_bytes = _zbuf.getvalue()
        addr_headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'prof_a'}
        up = client.post(
            '/mobile/v1/uploads',
            headers=addr_headers,
            data={'session_id': 'sess-1'},
            files={'file': ('raport.docx', docx_bytes, DOCX_MIME)},
        )
        assert up.status_code == 200
        aid = up.json()['artifact_id']
        dl = client.get(f'/mobile/v1/artifacts/{aid}', headers=addr_headers)
        assert dl.status_code == 200
        assert dl.content == docx_bytes
    finally:
        store.close()


def test_upload_and_ota_apk_rate_limits(tmp_path: Path, monkeypatch):
    from hermes_mobile_bridge import app_updates as _au

    monkeypatch.setattr(_au, 'DEFAULT_GITHUB_UPDATES_REPO', '')
    monkeypatch.delenv('HERMES_GITHUB_UPDATES_REPO', raising=False)
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        _, token = _pair_device(store, 'Phone-Rate')
        app = create_app(store, _StubBackend(), tmp_path / 'artifacts', ota_dir=tmp_path / 'ota')
        client = TestClient(app, base_url='https://hermes-pc.example.ts.net')
        headers = {'Authorization': f'Bearer {token}'}

        # OTA APK endpoint: 10 requests allowed (404 because empty ota_dir), 11th -> 429
        for _ in range(10):
            r = client.get('/mobile/v1/app-update/apk', headers=headers)
            assert r.status_code == 404
        r11 = client.get('/mobile/v1/app-update/apk', headers=headers)
        assert r11.status_code == 429
        assert r11.headers.get('retry-after') == '60'

        # Upload endpoint: 30 requests allowed, 31st -> 429
        ok_png = _make_png(16, 16)
        addr_headers = {**headers, 'X-Hermes-Profile-Ref': 'prof_a'}
        for i in range(30):
            r = client.post(
                '/mobile/v1/uploads',
                headers=addr_headers,
                data={'session_id': 'sess-1'},
                files={'file': (f'img_{i}.png', ok_png, 'image/png')},
            )
            assert r.status_code == 200
        r31 = client.post(
            '/mobile/v1/uploads',
            headers=addr_headers,
            data={'session_id': 'sess-1'},
            files={'file': ('img_31.png', ok_png, 'image/png')},
        )
        assert r31.status_code == 429
        assert r31.headers.get('retry-after') == '60'
    finally:
        store.close()


def test_addressed_pins_isolated_per_profile_ref(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        _, token = _pair_device(store, 'Phone-Pins')
        app = create_app(store, _StubBackend(), tmp_path / 'artifacts')
        client = TestClient(app, base_url='https://hermes-pc.example.ts.net')

        h_a = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'prof_a'}
        h_b = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'prof_b'}

        m = client.post(
            '/mobile/v1/sessions/sess-shared/mutate',
            headers=h_a,
            json={'operation': 'sidebar', 'pinned': True},
        )
        assert m.status_code == 200

        list_a = client.get('/mobile/v1/sessions', headers=h_a).json()['sessions']
        list_b = client.get('/mobile/v1/sessions', headers=h_b).json()['sessions']
        assert list_a[0].get('pinned') is True
        assert 'pinned' not in list_b[0]
    finally:
        store.close()


def test_dispatch_events_respects_target_device(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        dev_a, _ = _pair_device(store, 'Dev-A')
        dev_b, _ = _pair_device(store, 'Dev-B')
        sent: list[str] = []

        class _FakeHub:
            configured = True

            def publish(self, device_id, event, request_ref=None, *, kind=None):
                sent.append(device_id)
                return {'accepted': True}

        count = dispatch_events(
            store,
            _FakeHub(),
            [{'session_id': 'prof_a:s1', 'identity': '1:p1', 'event': 'approval', 'target_device': dev_a}],
        )
        assert count == 1
        assert sent == [dev_a] and dev_b not in sent
    finally:
        store.close()


def test_host_header_guard_blocks_foreign_host(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        app = create_app(store, _StubBackend(), tmp_path / 'artifacts')
        install_host_guard(app, {'hermes-pc.example.ts.net', 'hermes-pc.example.ts.net:8443', '100.64.0.10:8443'})
        ok_client = TestClient(app, base_url='https://hermes-pc.example.ts.net:8443')
        assert ok_client.get('/mobile/v1/health').status_code == 200

        bad_client = TestClient(app, base_url='https://evil.example')
        bad = bad_client.get('/mobile/v1/health')
        assert bad.status_code == 400
    finally:
        store.close()


def test_windows_reserved_attachment_names_and_elevenlabs_voice_id_validation(tmp_path: Path, monkeypatch):
    assert sanitize_attachment_filename('CON.txt', 'text/plain').startswith('file_CON')
    assert sanitize_attachment_filename('NUL.pdf', 'application/pdf').startswith('file_NUL')
    assert sanitize_attachment_filename('COM1.csv', 'text/csv').startswith('file_COM1')

    monkeypatch.setenv('ELEVENLABS_VOICE_ID', '../../user')
    assert load_elevenlabs_voice_id(tmp_path) == DEFAULT_ELEVENLABS_VOICE_ID

    client = ElevenLabsClient(lambda: 'sk_test_dummy', voice_id_loader=lambda: '../evil?x=1')
    with pytest.raises(ValueError):
        client.synthesize('Cześć')


def test_setup_cli_resolves_desktop_plugin_and_runs_init_safely(tmp_path: Path):
    setup_cli = _load_setup_module()
    proj = tmp_path / 'repo'
    (proj / 'desktop').mkdir(parents=True)
    (proj / 'desktop' / 'plugin.js').write_text('export const ok = true;\n', encoding='utf-8')
    hermes_home = tmp_path / 'hermes-home'
    hermes_home.mkdir()

    doc = setup_cli.run_doctor(project_root=proj, hermes_dir=hermes_home)
    assert doc['desktop_plugin_source_present'] is True
    assert doc['ready'] is False
    assert isinstance(doc['next_actions'], list) and len(doc['next_actions']) >= 1

    # Dry-run creates nothing
    dry = setup_cli.run_init(
        project_root=proj,
        hostname='hermes-pc.example.ts.net',
        bind='100.64.0.10',
        hermes_home=hermes_home,
        apply=False,
    )
    assert dry['dry_run'] is True
    assert not (proj / 'desktop' / 'desktop-app.json').exists()

    # Apply writes config in default stock mode (no channel gates needed), refuses second apply without --force
    applied = setup_cli.run_init(
        project_root=proj,
        hostname='hermes-pc.example.ts.net',
        bind='100.64.0.10',
        hermes_home=hermes_home,
        lock_acl=False,
        apply=True,
    )
    assert applied['applied'] is True
    assert applied['backend_mode'] == 'stock'
    assert (proj / 'desktop' / 'desktop-app.json').is_file()
    assert not (proj / 'artifacts' / 'live-channel-gates.json').exists()

    # Legacy desktop_link mode with --force writes channel gates as before
    applied_legacy = setup_cli.run_init(
        project_root=proj,
        hostname='hermes-pc.example.ts.net',
        bind='100.64.0.10',
        hermes_home=hermes_home,
        backend_mode='desktop_link',
        lock_acl=False,
        force=True,
        apply=True,
    )
    assert applied_legacy['applied'] is True
    assert (proj / 'artifacts' / 'live-channel-gates.json').is_file()

    with pytest.raises(FileExistsError):
        setup_cli.run_init(
            project_root=proj,
            hostname='hermes-pc.example.ts.net',
            bind='100.64.0.10',
            hermes_home=hermes_home,
            lock_acl=False,
            apply=True,
        )


def test_gui_wizard_helpers_headless(tmp_path: Path):
    wiz_path = PROJECT_ROOT / 'tools' / 'hermes_mobile_wizard.py'
    spec = importlib.util.spec_from_file_location('hermes_mobile_wizard_test', wiz_path)
    assert spec is not None and spec.loader is not None
    wiz = importlib.util.module_from_spec(spec)
    sys.modules['hermes_mobile_wizard_test'] = wiz
    spec.loader.exec_module(wiz)

    assert wiz.find_project_root(PROJECT_ROOT / 'tools') == PROJECT_ROOT

    assert not hasattr(wiz, 'extract_fcm_project_id')

    rows = wiz.format_doctor_summary({
        'python_ok': True,
        'python_version': '3.13.12',
        'bridge_venv_ready': True,
        'hermes_dir_exists': True,
        'hermes_dir': '<HERMES_HOME>',
        'tailscale_cli_found': True,
        'tailscale_detected': {'hostname': 'hermes-pc.example.ts.net', 'bind': '100.64.0.10'},
        'desktop_app_config_valid': True,
        'tls_spki_pin': 'sha256/test',
        'private_dir_acl': {'restricted': True},
        'installed_plugin_present': True,
    })
    assert len(rows) == 8
    assert rows[0][0] == 'ok'

    matrix = wiz.build_qr_matrix('hermes-mobile://pair?endpoint=https%3A%2F%2Fexample.ts.net%3A8443')
    if matrix is not None:  # segno is an optional build/runtime dependency
        assert len(matrix) == len(matrix[0]) >= 21
        assert any(cell for row in matrix for cell in row)


def _repair_project(tmp_path: Path) -> Path:
    proj = tmp_path / 'repair-repo'
    (proj / 'desktop').mkdir(parents=True)
    (proj / 'desktop' / 'plugin.js').write_text('export const ok = true;\n', encoding='utf-8')
    (proj / 'tools').mkdir()
    (proj / 'tools' / 'desktop_port_server.py').write_text('print("x")\n', encoding='utf-8')
    (proj / 'bridge').mkdir()
    (proj / 'bridge' / 'pyproject.toml').write_text('[project]\nname="x"\n', encoding='utf-8')
    cfg = {
        'version': 1, 'profile': 'default', 'project_root': str(proj),
        'python_executable': str(proj / 'bridge' / '.venv' / 'Scripts' / 'python.exe'),
        'server_script': str(proj / 'tools' / 'desktop_port_server.py'),
        'expected_profile_id': str(tmp_path / 'hermes-home'), 'hostname': 'hermes-pc.example.ts.net',
        'bind': '100.64.0.10', 'port': 8443, 'data_dir': str(proj / '.private' / 'bridge'),
        'tls_cert': str(proj / '.private' / 'tls' / 'c.crt'), 'tls_key': str(proj / '.private' / 'tls' / 'c.key'),
        'channel_gates_file': str(proj / 'artifacts' / 'live-channel-gates.json'),
        'voice_enabled': True, 'allow_mutations': True, 'allow_images': True, 'allow_local_exports': False,
    }
    (proj / 'desktop' / 'desktop-app.json').write_text(json.dumps(cfg), encoding='utf-8')
    return proj


def _by_id(audit: dict) -> dict:
    return {c['id']: c for c in audit['checks']}


@pytest.fixture
def isolated_setup(monkeypatch):
    setup_cli = _load_setup_module()
    monkeypatch.setattr(setup_cli, '_tailscale_status', lambda: {'cli_found': False})
    monkeypatch.setattr(setup_cli, '_is_hermes_running', lambda: True)
    monkeypatch.setattr(setup_cli, '_probe_bridge_health', lambda url: {'reachable': False, 'error': 'test'})
    monkeypatch.setattr(setup_cli, '_system_python', lambda: None)
    monkeypatch.setattr(setup_cli, 'lock_private_dir_acl', lambda root: {})
    return setup_cli


def test_repair_audit_has_no_firebase_checks_and_reports_core_problems(tmp_path: Path, isolated_setup):
    proj = _repair_project(tmp_path / 'a')
    checks = _by_id(isolated_setup.run_repair_audit(project_root=proj, hermes_dir=tmp_path / 'none'))
    assert not any(key.startswith('firebase') for key in checks)
    assert set(checks) == {'repo_files', 'bridge_venv', 'private_acl', 'tailscale', 'tls_cert',
                           'desktop_config', 'bridge_db', 'desktop_plugin', 'bridge_health'}
    assert checks['repo_files']['status'] == 'warn' and checks['repo_files']['auto_fixable'] is True
    assert checks['tailscale']['status'] == 'error'


def test_legacy_config_with_retired_push_fields_is_still_inspected(tmp_path: Path, isolated_setup):
    proj = _repair_project(tmp_path / 'legacy')
    cfg_path = proj / 'desktop' / 'desktop-app.json'
    cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
    cfg.update({'fcm_project': 'old-project-1', 'fcm_credentials': ''})
    cfg_path.write_text(json.dumps(cfg), encoding='utf-8')
    checks = _by_id(isolated_setup.run_repair_audit(project_root=proj, hermes_dir=tmp_path / 'none'))
    assert checks['desktop_config']['status'] in ('ok', 'warn')


def test_repair_fix_is_dry_run_by_default_and_recreates_channel_gates(tmp_path: Path, isolated_setup):
    proj = _repair_project(tmp_path)
    gates = proj / 'artifacts' / 'live-channel-gates.json'

    dry = isolated_setup.run_repair_fix(project_root=proj, hermes_dir=tmp_path / 'none')
    assert dry['dry_run'] is True and not gates.exists()

    applied = isolated_setup.run_repair_fix(project_root=proj, hermes_dir=tmp_path / 'none', apply=True)
    assert applied['applied'] is True
    assert gates.is_file()
    assert json.loads(gates.read_text(encoding='utf-8'))['branch'] is False
    assert _by_id(applied['audit_after'])['repo_files']['status'] == 'ok'
    report = isolated_setup.format_repair_report(applied['audit_after'])
    assert 'not-a-real-key' not in report and 'service_account' not in report


def test_venv_import_failures_checks_multipart_and_bridge_pth_and_repairs_offline(
    tmp_path: Path, isolated_setup, monkeypatch
):
    proj = _repair_project(tmp_path / 'venv_check')
    src_pkg = proj / 'bridge' / 'src' / 'hermes_mobile_bridge'
    src_pkg.mkdir(parents=True)
    (src_pkg / '__init__.py').write_text('__version__ = "1.0.0"\n', encoding='utf-8')

    venv_py = proj / 'bridge' / '.venv' / 'Scripts' / 'python.exe'
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b'')
    sp = proj / 'bridge' / '.venv' / 'Lib' / 'site-packages'
    sp.mkdir(parents=True)
    (proj / 'bridge' / 'requirements-runtime.lock').write_text('pydantic==2.14.1\n', encoding='utf-8')
    info = sp / 'pydantic-2.14.1.dist-info'
    info.mkdir()
    (info / 'METADATA').write_text('Name: pydantic\nVersion: 2.14.1\n', encoding='utf-8')
    for mod in ('fastapi', 'uvicorn', 'httpx', 'cryptography', 'websockets', 'pydantic', 'starlette'):
        (sp / mod).mkdir()
        (sp / mod / '__init__.py').write_text('', encoding='utf-8')

    # Missing python_multipart AND hermes_mobile_bridge must be detected
    missing = isolated_setup._venv_import_failures(venv_py, project_root=proj)
    assert 'python_multipart' in missing
    assert 'hermes_mobile_bridge' in missing

    # Add python_multipart -> only hermes_mobile_bridge remains missing
    (sp / 'python_multipart').mkdir()
    (sp / 'python_multipart' / '__init__.py').write_text('', encoding='utf-8')
    assert isolated_setup._venv_import_failures(venv_py, project_root=proj) == ['hermes_mobile_bridge']

    # Stale/wrong .pth must not satisfy registration
    (sp / 'hermes_mobile_bridge.pth').write_text(str(tmp_path / 'wrong_src') + '\n', encoding='utf-8')
    assert isolated_setup._venv_import_failures(venv_py, project_root=proj) == ['hermes_mobile_bridge']

    # uv-style editable .pth satisfies registration
    (sp / 'hermes_mobile_bridge.pth').unlink()
    uv_pth = sp / '_editable_impl_hermes_mobile_bridge.pth'
    uv_pth.write_text(str((proj / 'bridge' / 'src').resolve()) + '\n', encoding='utf-8')
    assert isolated_setup._venv_import_failures(venv_py, project_root=proj) == []
    uv_pth.unlink()

    # Offline repair writes hermes_mobile_bridge.pth without calling uv or pip (for Python 3.13 venv)
    (proj / 'bridge' / '.venv' / 'pyvenv.cfg').write_text('version = 3.13.2\n', encoding='utf-8')
    monkeypatch.setattr(isolated_setup, '_safe_which_exe', lambda *_a, **_kw: None)
    monkeypatch.setattr(
        isolated_setup.subprocess,
        'run',
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError('offline pth repair must not spawn pip/uv')),
    )
    applied = isolated_setup.run_repair_fix(project_root=proj, hermes_dir=tmp_path / 'none', apply=True)
    assert applied['applied'] is True
    assert (sp / 'hermes_mobile_bridge.pth').read_text(encoding='utf-8').strip() == str((proj / 'bridge' / 'src').resolve())
    assert _by_id(applied['audit_after'])['bridge_venv']['status'] == 'ok'


def test_r14_59_61_65_77_78_setup_and_wizard_wave2_regressions(tmp_path: Path, isolated_setup, monkeypatch):
    import importlib.util

    proj = _repair_project(tmp_path / 'wave2_setup')
    cfg_path = proj / 'desktop' / 'desktop-app.json'
    base_cfg = {
        'version': 1,
        'profile': 'default',
        'backend_mode': 'stock',
        'project_root': str(proj),
        'python_executable': str(proj / 'bridge' / '.venv' / 'Scripts' / 'python.exe'),
        'server_script': str(proj / 'tools' / 'desktop_port_server.py'),
        'expected_profile_id': str(tmp_path / 'hermes'),
        'hostname': 'pc.example.ts.net',
        'bind': '100.64.0.2',
        'port': 8443,
        'data_dir': str(proj / '.private' / 'bridge'),
        'tls_cert': str(proj / '.private' / 'tls' / 'pc.example.ts.net.crt'),
        'tls_key': str(proj / '.private' / 'tls' / 'pc.example.ts.net.key'),
        'voice_enabled': True,
        'allow_mutations': True,
        'allow_images': True,
        'allow_local_exports': False,
    }
    (proj / '.private' / 'tls').mkdir(parents=True, exist_ok=True)
    Path(base_cfg['tls_cert']).write_text('dummy', encoding='utf-8')
    Path(base_cfg['tls_key']).write_text('dummy', encoding='utf-8')

    # R14-59: string port, bool version, unknown key, and legacy desktop_link rejected by doctor & repair
    for bad_patch in (
        {'port': '8443'},
        {'version': True},
        {'unknown_extra': 1},
        {'backend_mode': 'desktop_link'},
    ):
        cfg_path.write_text(json.dumps({**base_cfg, **bad_patch}), encoding='utf-8')
        doc = isolated_setup.run_doctor(project_root=proj, hermes_dir=tmp_path / 'none')
        assert doc['desktop_app_config_valid'] is False
        audit = isolated_setup.run_repair_audit(project_root=proj, hermes_dir=tmp_path / 'none')
        assert _by_id(audit)['desktop_config']['status'] == 'error'

    # R14-61: Python 3.12 venv rejected by repair and install_bridge_venv before .pth fast path
    venv_py = proj / 'bridge' / '.venv' / 'Scripts' / 'python.exe'
    venv_py.parent.mkdir(parents=True, exist_ok=True)
    venv_py.write_bytes(b'')
    (proj / 'bridge' / '.venv' / 'pyvenv.cfg').write_text('version = 3.12.7\n', encoding='utf-8')
    audit312 = isolated_setup.run_repair_audit(project_root=proj, hermes_dir=tmp_path / 'none')
    assert _by_id(audit312)['bridge_venv']['status'] == 'error'
    assert '3.12.7' in _by_id(audit312)['bridge_venv']['detail']

    # R14-65: run_init(force=True) preserves optional voice/updates/port by default, resets with reset_options=True
    rich_cfg = {
        **base_cfg,
        'port': 9443,
        'voice_studio_dir': 'C:\\VoiceStudio',
        'github_updates_repo': 'owner/repo',
        'apk_release_url': 'https://example.com/app.apk',
    }
    cfg_path.write_text(json.dumps(rich_cfg), encoding='utf-8')
    monkeypatch.setattr(isolated_setup, 'lock_private_dir_acl', lambda _r: {'present': True, 'restricted': True})
    res_keep = isolated_setup.run_init(
        project_root=proj, hostname='pc.example.ts.net', bind='100.64.0.9',
        hermes_home=tmp_path / 'hermes', apply=True, force=True, lock_acl=True,
    )
    saved_keep = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert saved_keep['bind'] == '100.64.0.9'
    assert saved_keep['port'] == 9443
    assert saved_keep['voice_studio_dir'] == 'C:\\VoiceStudio'
    assert saved_keep['github_updates_repo'] == 'owner/repo'
    assert saved_keep['apk_release_url'] == 'https://example.com/app.apk'
    assert 'voice_studio_dir' in res_keep['preserved_keys']

    isolated_setup.run_init(
        project_root=proj, hostname='pc.example.ts.net', bind='100.64.0.9',
        hermes_home=tmp_path / 'hermes', apply=True, force=True, reset_options=True, lock_acl=True,
    )
    saved_reset = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert saved_reset['port'] == 8443
    assert 'voice_studio_dir' not in saved_reset

    # R14-77: wizard format_doctor_summary does not fabricate "profile: 1" when profiles absent
    wiz_path = Path(__file__).resolve().parents[2] / 'tools' / 'hermes_mobile_wizard.py'
    spec = importlib.util.spec_from_file_location('hm_wiz_r14', wiz_path)
    wiz = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(wiz)
    rows = wiz.format_doctor_summary({
        'python_ok': True, 'python_version': '3.13.2', 'bridge_venv_ready': True,
        'tailscale_cli_found': True, 'tailscale_detected': {'hostname': 'a.ts.net', 'bind': '100.64.0.1'},
        'desktop_app_config_valid': True, 'tls_spki_pin': 'sha256/abc',
        'private_dir_acl': {'restricted': True}, 'backend_mode': 'stock',
        'stock_gateway_probe': {'reachable': True, 'pipe_detected': True},
    })
    stock_row = next(r for r in rows if 'Stock' in r[1])
    assert 'profile: 1' not in stock_row[2]

    # R14-78: without desktop/plugin.js, doctor recommends Stock migration instead of broken setup command
    (proj / 'desktop' / 'plugin.js').unlink(missing_ok=True)
    cfg_path.write_text(json.dumps({**base_cfg, 'backend_mode': 'desktop_link'}), encoding='utf-8')
    doc_legacy = isolated_setup.run_doctor(project_root=proj, hermes_dir=tmp_path / 'none')
    assert not any('.\\setup.ps1 setup ' in a for a in doc_legacy['next_actions'])


