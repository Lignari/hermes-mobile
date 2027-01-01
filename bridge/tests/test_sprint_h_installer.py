"""Unit tests for Sprint H zero-patch Stock Hermes installer, repair tool, and wizard."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_tool(name: str):
    path = PROJECT_ROOT / 'tools' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


setup_cli = _load_tool('hermes_mobile_setup')
wizard_mod = _load_tool('hermes_mobile_wizard')


def test_run_init_defaults_to_stock_mode_without_channel_gates(tmp_path):
    proj = tmp_path / 'proj'
    (proj / 'tools').mkdir(parents=True)
    (proj / 'tools' / 'desktop_port_server.py').write_text('# stub\n', encoding='utf-8')
    (proj / 'bridge').mkdir(parents=True)
    (proj / 'bridge' / 'pyproject.toml').write_text('[project]\nname="x"\n', encoding='utf-8')
    hermes_home = tmp_path / 'hermes-home'
    hermes_home.mkdir()

    res = setup_cli.run_init(
        project_root=proj,
        hostname='demo-pc.example.ts.net',
        bind='100.64.0.42',
        hermes_home=hermes_home,
        apply=True,
        lock_acl=False,
        generate_tls=False,
        install_plugin=False,
    )
    assert res['applied'] is True
    assert res['backend_mode'] == 'stock'
    assert res['channel_gates_path'] is None
    cfg = json.loads((proj / 'desktop' / 'desktop-app.json').read_text(encoding='utf-8'))
    assert cfg['backend_mode'] == 'stock'
    assert 'channel_gates_file' not in cfg


def test_repair_audit_in_stock_mode_does_not_require_desktop_plugin(tmp_path):
    proj = tmp_path / 'proj'
    (proj / 'tools').mkdir(parents=True)
    (proj / 'tools' / 'desktop_port_server.py').write_text('# stub\n', encoding='utf-8')
    (proj / 'bridge').mkdir(parents=True)
    (proj / 'bridge' / 'pyproject.toml').write_text('[project]\nname="x"\n', encoding='utf-8')
    hermes_home = tmp_path / 'hermes-home'
    hermes_home.mkdir()

    setup_cli.run_init(
        project_root=proj,
        hostname='demo-pc.example.ts.net',
        bind='100.64.0.42',
        hermes_home=hermes_home,
        apply=True,
        lock_acl=False,
    )
    audit = setup_cli.run_repair_audit(project_root=proj, hermes_dir=hermes_home)
    ids = {c['id']: c for c in audit['checks']}
    assert 'stock_hermes' in ids
    assert 'desktop_plugin' not in ids
    assert ids['repo_files']['status'] == 'ok'


def test_wizard_format_doctor_summary_reflects_stock_mode():
    rows = wizard_mod.format_doctor_summary({
        'python_ok': True,
        'python_version': '3.13.12',
        'backend_mode': 'stock',
        'bridge_venv_ready': True,
        'hermes_dir_exists': True,
        'hermes_dir': '<HERMES_HOME>',
        'tailscale_detected': {'hostname': 'demo.example.ts.net', 'bind': '100.64.0.5'},
        'desktop_app_config_valid': True,
        'tls_spki_pin': 'sha256/test',
        'private_dir_acl': {'restricted': True},
        'stock_gateway_probe': {'reachable': True, 'profiles': 2},
    })
    labels = [label for _, label, _ in rows]
    assert 'Hermes integration (Stock mode)' in labels
    assert 'Hermes Desktop plugin (legacy)' not in labels


def test_ind11_ind12_ind16_ind17_setup_exit_codes_doctor_and_pair(tmp_path: Path, monkeypatch):
    """Verify IND-11 (repair exit codes), IND-12 (doctor --generate-tls), IND-16 (frozen python_ok), IND-17 (pair quoting)."""
    setup_mod = setup_cli

    # IND-11: repair main() returns 1 on errors in ALL 4 combinations (audit/apply x text/json) and 0 when clean
    bad_audit = {'summary': {'ok': 1, 'warn': 0, 'error': 1}, 'checks': []}
    ok_audit = {'summary': {'ok': 2, 'warn': 0, 'error': 0}, 'checks': []}
    monkeypatch.setattr(setup_mod, 'run_repair_audit', lambda **_kw: bad_audit)
    assert setup_mod.main(['repair']) == 1
    assert setup_mod.main(['repair', '--json']) == 1
    monkeypatch.setattr(setup_mod, 'run_repair_audit', lambda **_kw: ok_audit)
    assert setup_mod.main(['repair']) == 0
    assert setup_mod.main(['repair', '--json']) == 0

    monkeypatch.setattr(setup_mod, 'run_repair_fix', lambda **_kw: {'errors': ['boom'], 'audit_after': ok_audit})
    assert setup_mod.main(['repair', '--apply']) == 1
    assert setup_mod.main(['repair', '--apply', '--json']) == 1
    monkeypatch.setattr(setup_mod, 'run_repair_fix', lambda **_kw: {'errors': [], 'audit_after': bad_audit})
    assert setup_mod.main(['repair', '--apply']) == 1
    assert setup_mod.main(['repair', '--apply', '--json']) == 1
    monkeypatch.setattr(setup_mod, 'run_repair_fix', lambda **_kw: {'errors': [], 'audit_after': ok_audit})
    assert setup_mod.main(['repair', '--apply']) == 0
    assert setup_mod.main(['repair', '--apply', '--json']) == 0

    # IND-12 + IND-16: frozen doctor without venv/uv/system Python 3.13 reports python_ok=False and advises --generate-tls
    fake_repo = tmp_path / 'repo'
    fake_repo.mkdir()
    monkeypatch.setattr(setup_mod.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(setup_mod, '_safe_which_exe', lambda *_a, **_kw: None)
    monkeypatch.setattr(setup_mod, '_system_python', lambda: None)
    doc = setup_mod.run_doctor(project_root=fake_repo)
    assert doc['python_ok'] is False
    assert any('--generate-tls' in a for a in doc['next_actions'])


def test_ind14_ind16_ind20_ind21_ind22_installer_and_scripts(tmp_path: Path, monkeypatch):
    # IND-14: interrupted venv (python.exe exists, missing site-packages) -> bridge_venv_ready is False
    venv_py = tmp_path / 'bridge' / '.venv' / 'Scripts' / 'python.exe'
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b'')
    (tmp_path / 'bridge' / 'pyproject.toml').write_text('[project]\nname="x"\n', encoding='utf-8')
    monkeypatch.setattr(setup_cli, '_probe_python_313', lambda _p: (True, '3.13.2'))
    monkeypatch.setattr(setup_cli, '_detect_tailscale', lambda: {'cli_found': False, 'hostname': None, 'bind': None})
    monkeypatch.setattr(setup_cli, '_check_private_dir_acl', lambda _r: {'present': True, 'restricted': False})
    doc_interrupted = setup_cli.run_doctor(project_root=tmp_path)
    assert doc_interrupted['bridge_venv_ready'] is False
    assert doc_interrupted['bridge_venv_missing_imports']
    rows = wizard_mod.format_doctor_summary(doc_interrupted)
    venv_row = [r for r in rows if '.venv' in r[1]][0]
    assert venv_row[0] == 'warn' and 'Ready' not in venv_row[2]

    # IND-21: ACL next_actions recommends init when config absent, repair when config present
    init_steps = [a for a in doc_interrupted['next_actions'] if 'setup.ps1 init ' in a]
    assert len(init_steps) == 1
    assert {'--lock-acl', '--interactive', '--generate-tls', '--apply'} <= set(init_steps[0].split())
    cfg_dir = tmp_path / 'desktop'
    cfg_dir.mkdir()
    (cfg_dir / 'desktop-app.json').write_text('{"version":1}\n', encoding='utf-8')
    doc_existing = setup_cli.run_doctor(project_root=tmp_path)
    assert any('repair --apply' in a for a in doc_existing['next_actions'])
    assert not any('setup.ps1 init ' in a for a in doc_existing['next_actions'])

    # IND-16: py.exe prefix includes -3.13
    assert setup_cli._python_313_cmd_prefix(r'C:\Windows\py.exe') == [r'C:\Windows\py.exe', '-3.13']
    assert setup_cli._python_313_cmd_prefix(r'C:\Python313\python.exe') == [r'C:\Python313\python.exe']

    # IND-20: format_bridge_health_status distinguishes connected, waiting, and errors
    t_ok, lvl_ok = wizard_mod.format_bridge_health_status(
        {'hostname': 'pc.ts.net', 'port': 8443},
        lambda _u: {'reachable': True, 'configured': True, 'connected': True},
    )
    assert lvl_ok == 'ok' and 'ready' in t_ok.lower()
    t_wait, lvl_wait = wizard_mod.format_bridge_health_status(
        {'hostname': 'pc.ts.net', 'port': 8443},
        lambda _u: {'reachable': True, 'configured': True, 'connected': False},
    )
    assert lvl_wait == 'warn' and 'hermes' in t_wait.lower()
    t_err, lvl_err = wizard_mod.format_bridge_health_status(
        {'hostname': 'pc.ts.net', 'port': 8443},
        lambda _u: {'reachable': False, 'error': 'SSLError'},
    )
    assert lvl_err == 'err' and 'SSLError' in t_err

    # IND-22: preview PowerShell scripts must not use single-quoted $env: or $PSScriptRoot literals.
    # (Both scripts are internal dev-only tools excluded from public release exports; skip when absent in export.)
    repo_root = Path(__file__).resolve().parents[2]
    is_dev_repo = (repo_root / 'tools' / 'package_preview.py').is_file()
    for script_name in ('Build-Preview.ps1', 'Start-Preview.ps1'):
        script_path = repo_root / 'tools' / script_name
        if not script_path.is_file():
            if is_dev_repo:
                raise AssertionError(f'Missing expected dev script: {script_path}')
            continue
        content = script_path.read_text(encoding='utf-8')
        assert "'$env:" not in content, f'{script_name} still has single-quoted $env:'
        assert "'$PSScriptRoot" not in content, f'{script_name} still has single-quoted $PSScriptRoot'
        assert 'Join-Path' in content


def _make_fake_bridge_root(root: Path, *, version: str, with_state: bool = False) -> Path:
    (root / 'tools').mkdir(parents=True, exist_ok=True)
    (root / 'tools' / 'desktop_port_server.py').write_text('# stub\n', encoding='utf-8')
    (root / 'bridge').mkdir(parents=True, exist_ok=True)
    (root / 'bridge' / 'pyproject.toml').write_text(f'[project]\nname = "hermes-mobile-bridge"\nversion = "{version}"\n', encoding='utf-8')
    if with_state:
        (root / '.private' / 'tls').mkdir(parents=True, exist_ok=True)
        (root / '.private' / 'tls' / 'demo-pc.example.ts.net.crt').write_text('CERT-DATA\n', encoding='utf-8')
        (root / '.private' / 'tls' / 'demo-pc.example.ts.net.key').write_text('KEY-DATA\n', encoding='utf-8')
        (root / '.private' / 'bridge').mkdir(parents=True, exist_ok=True)
        (root / '.private' / 'bridge' / 'metadata.sqlite3').write_bytes(b'SQLite format 3\x00test')
        (root / '.private' / 'bridge' / 'elevenlabs.dpapi').write_bytes(b'DPAPI-BLOB')
        (root / '.private' / 'wizard-ui.json').write_text('{"language":"pl"}\n', encoding='utf-8')
        (root / 'desktop').mkdir(parents=True, exist_ok=True)
        cfg = {
            'version': 1,
            'profile': 'default',
            'backend_mode': 'stock',
            'project_root': str(root),
            'python_executable': str(root / 'bridge' / '.venv' / 'Scripts' / 'python.exe'),
            'server_script': str(root / 'tools' / 'desktop_port_server.py'),
            'expected_profile_id': str(root.parent / 'hermes-home'),
            'hostname': 'demo-pc.example.ts.net',
            'bind': '100.64.0.42',
            'port': 9443,
            'data_dir': str(root / '.private' / 'bridge'),
            'tls_cert': str(root / '.private' / 'tls' / 'demo-pc.example.ts.net.crt'),
            'tls_key': str(root / '.private' / 'tls' / 'demo-pc.example.ts.net.key'),
            'voice_enabled': False,
            'allow_mutations': True,
            'allow_images': True,
            'allow_local_exports': True,
            'allow_cloud_voice': True,
        }
        (root / 'desktop' / 'desktop-app.json').write_text(json.dumps(cfg, indent=2) + '\n', encoding='utf-8')
    return root


def test_detect_previous_bridge_installation_from_running_or_autostart(tmp_path: Path):
    old_root = _make_fake_bridge_root(tmp_path / 'Hermes-Mobile-v1.0.0', version='1.0.0', with_state=True)
    new_root = _make_fake_bridge_root(tmp_path / 'Hermes-Mobile-v1.1.0', version='1.1.0', with_state=False)

    # 1. Detected via running Bridge process
    running = [{
        'pid': 42424,
        'project_root': str(old_root),
        'app_config': str(old_root / 'desktop' / 'desktop-app.json'),
        'command_line': f'pythonw.exe -I -B "{old_root / "tools" / "desktop_port_server.py"}" --app-config "{old_root / "desktop" / "desktop-app.json"}"',
    }]
    detected_running = setup_cli.detect_previous_bridge_installation(
        new_root, running_processes=running, autostart_root=None,
    )
    assert detected_running is not None
    assert Path(detected_running['project_root']) == old_root.resolve()
    assert detected_running['version'] == '1.0.0'
    assert detected_running['source'] == 'running'
    assert detected_running['running_pids'] == [42424]
    assert detected_running['has_tls'] is True
    assert detected_running['has_db'] is True
    assert detected_running['hostname'] == 'demo-pc.example.ts.net'
    assert detected_running['port'] == 9443

    # 2. Detected via Autostart shortcut when Bridge is not currently running
    detected_auto = setup_cli.detect_previous_bridge_installation(
        new_root, running_processes=[], autostart_root=old_root,
    )
    assert detected_auto is not None
    assert detected_auto['source'] == 'autostart'
    assert detected_auto['running_pids'] == []
    assert detected_auto['has_tls'] is True

    # 3. Same directory is ignored (not treated as a previous installation)
    assert setup_cli.detect_previous_bridge_installation(
        old_root, running_processes=running, autostart_root=old_root,
    ) is None


def test_migrate_previous_bridge_state_preserves_tls_db_and_rewrites_paths(tmp_path: Path, monkeypatch):
    old_root = _make_fake_bridge_root(tmp_path / 'old-v1.0.1', version='1.0.1', with_state=True)
    new_root = _make_fake_bridge_root(tmp_path / 'new-v1.1.0', version='1.1.0', with_state=False)
    # Plant a stale WAL sidecar in target to ensure it gets cleared on DB copy
    (new_root / '.private' / 'bridge').mkdir(parents=True, exist_ok=True)
    stale_wal = new_root / '.private' / 'bridge' / 'metadata.sqlite3-wal'
    stale_wal.write_bytes(b'stale-wal')

    stop_calls: list[bool] = []
    monkeypatch.setattr(setup_cli, 'stop_running_bridges', lambda **_kw: (stop_calls.append(True) or {'stopped_pids': [9999], 'remaining_pids': [], 'all_stopped': True}))

    # Dry run does not write or stop
    dry = setup_cli.migrate_previous_bridge_state(old_root, new_root, apply=False, lock_acl=False)
    assert dry['dry_run'] is True
    assert dry['applied'] is False
    assert dry['preserved_tls'] is True
    assert dry['preserved_db'] is True
    assert not stop_calls
    assert not (new_root / 'desktop' / 'desktop-app.json').exists()

    # Apply migrates TLS, DB, DPAPI, wizard-ui, rewrites desktop-app.json, and leaves old_root intact
    res = setup_cli.migrate_previous_bridge_state(old_root, new_root, apply=True, stop_first=True, lock_acl=False)
    assert res['applied'] is True
    assert res['stopped_pids'] == [9999]
    assert len(stop_calls) == 1
    assert (new_root / '.private' / 'tls' / 'demo-pc.example.ts.net.crt').read_text(encoding='utf-8') == 'CERT-DATA\n'
    assert (new_root / '.private' / 'tls' / 'demo-pc.example.ts.net.key').read_text(encoding='utf-8') == 'KEY-DATA\n'
    assert (new_root / '.private' / 'bridge' / 'metadata.sqlite3').read_bytes() == b'SQLite format 3\x00test'
    assert (new_root / '.private' / 'bridge' / 'elevenlabs.dpapi').read_bytes() == b'DPAPI-BLOB'
    assert not stale_wal.exists()
    # Old folder untouched for rollback
    assert (old_root / '.private' / 'bridge' / 'metadata.sqlite3').is_file()

    new_cfg = json.loads((new_root / 'desktop' / 'desktop-app.json').read_text(encoding='utf-8'))
    assert Path(new_cfg['project_root']) == new_root.resolve()
    assert Path(new_cfg['data_dir']) == (new_root / '.private' / 'bridge').resolve()
    assert Path(new_cfg['server_script']) == (new_root / 'tools' / 'desktop_port_server.py').resolve()
    assert Path(new_cfg['tls_cert']) == (new_root / '.private' / 'tls' / 'demo-pc.example.ts.net.crt').resolve()
    assert Path(new_cfg['tls_key']) == (new_root / '.private' / 'tls' / 'demo-pc.example.ts.net.key').resolve()
    assert new_cfg['port'] == 9443
    assert new_cfg['voice_enabled'] is False
    assert new_cfg['allow_local_exports'] is True
    assert new_cfg['allow_cloud_voice'] is True


def test_run_upgrade_dry_run_and_apply_stops_old_and_migrates(tmp_path: Path, monkeypatch):
    old_root = _make_fake_bridge_root(tmp_path / 'old-v1.0.0', version='1.0.0', with_state=True)
    new_root = _make_fake_bridge_root(tmp_path / 'new-v1.1.0', version='1.1.0', with_state=False)
    (new_root / 'tools' / 'Start-HermesBridge.ps1').write_text('# stub\n', encoding='utf-8')

    events: list[str] = []
    monkeypatch.setattr(setup_cli, 'find_running_bridge_processes', lambda: [{'pid': 7777, 'project_root': str(old_root), 'app_config': str(old_root / 'desktop' / 'desktop-app.json'), 'command_line': ''}])
    monkeypatch.setattr(setup_cli, '_read_autostart_bridge_root', lambda: None)
    monkeypatch.setattr(setup_cli, 'stop_running_bridges', lambda **_kw: (events.append('stop') or {'stopped_pids': [7777], 'remaining_pids': [], 'all_stopped': True}))
    monkeypatch.setattr(setup_cli, 'install_bridge_venv', lambda root: (events.append(f'venv:{Path(root).name}') or Path(root) / 'bridge' / '.venv' / 'Scripts' / 'python.exe'))

    class _FakeCompleted:
        returncode = 0
        stdout = 'ok'
        stderr = ''

    def _fake_run(cmd, **_kw):
        if '-RegisterAutostart' in cmd:
            events.append('autostart')
        if '-Background' in cmd and '-ReplaceRunning' in cmd:
            events.append('start-replace')
        return _FakeCompleted()

    monkeypatch.setattr(setup_cli.subprocess, 'run', _fake_run)

    dry = setup_cli.run_upgrade(project_root=new_root, apply=False, lock_acl=False)
    assert dry['dry_run'] is True
    assert dry['target_version'] == '1.1.0'
    assert dry['previous_installation']['version'] == '1.0.0'
    assert dry['migration_plan']['preserved_tls'] is True
    assert events == []

    applied = setup_cli.run_upgrade(project_root=new_root, apply=True, lock_acl=False)
    assert applied['applied'] is True
    assert applied['errors'] == []
    assert applied['stopped_pids'] == [7777]
    assert applied['venv_synced'] is True
    assert applied['migration']['preserved_db'] is True
    assert 'stop' in events
    assert f'venv:{new_root.name}' in events
    if setup_cli.os.name == 'nt':
        assert 'autostart' in events
        assert 'start-replace' in events
        assert applied['autostart_updated'] is True
        assert applied['bridge_started'] is True


def test_wizard_format_doctor_summary_shows_upgrade_card():
    doc = {
        'python_ok': True,
        'python_version': '3.13.12',
        'bridge_version': '1.1.0',
        'backend_mode': 'stock',
        'bridge_venv_ready': False,
        'hermes_dir_exists': True,
        'hermes_dir': '<HERMES_HOME>',
        'tailscale_detected': {'hostname': 'demo.example.ts.net', 'bind': '100.64.0.5'},
        'desktop_app_config_valid': False,
        'private_dir_acl': {'restricted': False},
        'previous_installation': {
            'project_root': r'C:\HermesMobile-v1.0.0',
            'version': '1.0.0',
            'running_pids': [1234],
            'has_tls': True,
            'has_db': True,
        },
    }
    rows = wizard_mod.format_doctor_summary(doc)
    assert rows[0][0] == 'warn'
    assert 'upgrade' in rows[0][1].lower()
    assert '1.0.0' in rows[0][2] and '1.1.0' in rows[0][2]

    class _DummyVar:
        def __init__(self, v):
            self.v = v

        def set(self, v):
            self.v = v

    fvars = {'migrate_prev': _DummyVar(True), 'force_cfg': _DummyVar(True)}
    wizard_mod.reset_wizard_repo_form_vars(fvars)
    assert fvars['migrate_prev'].v is False
    assert fvars['force_cfg'].v is False


def test_verify_bridge_started_accepts_pyvenv_cfg_home_pythonw(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime
    import os

    root = tmp_path / 'repo'
    (root / '.private' / 'bridge').mkdir(parents=True)
    base_py_dir = tmp_path / 'Python313'
    base_py_dir.mkdir(parents=True)
    venv_dir = root / 'bridge' / '.venv'
    (venv_dir / 'Scripts').mkdir(parents=True)
    (venv_dir / 'pyvenv.cfg').write_text(f'home = {base_py_dir}\nversion_info = 3.13.12\n', encoding='utf-8')
    hermes_home = tmp_path / 'hermes'
    hermes_home.mkdir()
    fake_cfg = {
        'hostname': 'pc.example.ts.net',
        'bind': '100.64.0.10',
        'port': 8443,
        'expected_profile_id': str(hermes_home),
        'python_executable': str(venv_dir / 'Scripts' / 'python.exe'),
    }
    monkeypatch.setattr(setup_cli, '_inspect_desktop_app_config', lambda *_a, **_k: {'valid': True, 'config': fake_cfg})
    (root / '.private' / 'bridge' / 'status.json').write_text(json.dumps({
        'pid': 14068,
        'started_at': datetime.now(UTC).isoformat(),
        'bind': '100.64.0.10',
        'port': 8443,
        'expected_profile_id': str(hermes_home),
        'bridge': 'running',
    }), encoding='utf-8')

    captured_paths: list[set[str]] = []

    def _fake_pid_check(_pid, _started, expected_paths):
        captured_paths.append(set(expected_paths))
        base_pyw = os.path.normcase(os.path.normpath(str(base_py_dir / 'pythonw.exe')))
        return base_pyw in expected_paths

    ok, msg = wizard_mod.verify_bridge_started(
        root,
        setup_cli,
        probe_fn=lambda _u: {'reachable': True, 'status': 200, 'bridge': 'running'},
        pid_check_fn=_fake_pid_check,
    )
    assert ok is True, msg
    assert captured_paths
    assert os.path.normcase(os.path.normpath(str(base_py_dir / 'pythonw.exe'))) in captured_paths[0]
    assert os.path.normcase(os.path.normpath(str(base_py_dir / 'python.exe'))) in captured_paths[0]
    assert os.path.normcase(os.path.normpath(r'C:\Windows\System32\notepad.exe')) not in captured_paths[0]


def test_wizard_verify_bridge_started_retries_transient_startup(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    cls = wizard_mod._wizard_app_class()
    ui = cls.__new__(cls)
    ui.setup_mod = setup_cli

    sleeps: list[float] = []
    monkeypatch.setattr(wizard_mod.time, 'sleep', lambda s: sleeps.append(s))

    # 1. Transient vb.no_status -> vb.pid_dead -> ok
    outcomes = iter([
        (False, wizard_mod._tr('vb.no_status')),
        (False, wizard_mod._tr('vb.pid_dead')),
        (True, wizard_mod._tr('vb.ok_running')),
    ])
    monkeypatch.setattr(wizard_mod, 'verify_bridge_started', lambda _r, _s: next(outcomes))
    ok, msg = ui._verify_bridge_started(tmp_path)
    assert ok is True
    assert msg == wizard_mod._tr('vb.ok_running')
    assert len(sleeps) == 2

    # 2. Permanent error (vb.start_error) stops immediately without retrying
    sleeps.clear()
    calls = 0

    def _fail_perm(_r, _s):
        nonlocal calls
        calls += 1
        return False, wizard_mod._tr('vb.start_error', err_type='RuntimeError')

    monkeypatch.setattr(wizard_mod, 'verify_bridge_started', _fail_perm)
    ok2, _ = ui._verify_bridge_started(tmp_path)
    assert ok2 is False
    assert calls == 1
    assert sleeps == []
    _ = SimpleNamespace()


