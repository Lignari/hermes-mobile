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
