"""Headless installer regressions. All runtime state belongs to pytest's temporary directory."""
from __future__ import annotations

import importlib.util
import json
import runpy
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_mobile_bridge import desktop_app


ROOT = Path(__file__).resolve().parents[2]


def load_tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / f'{name}.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


setup = load_tool('hermes_mobile_setup')
wizard = load_tool('hermes_mobile_wizard')


@pytest.fixture
def app(monkeypatch, tmp_path):
    """Exercise actual wizard callbacks, with deferred workers and no Tk display."""
    pending = []
    dialogs = []
    messages = SimpleNamespace(askyesno=lambda *_: True, showerror=lambda *args: dialogs.append(args))
    fake_tk = SimpleNamespace(messagebox=messages, filedialog=None, scrolledtext=None)
    monkeypatch.setitem(sys.modules, 'tkinter', fake_tk)
    monkeypatch.setattr(wizard, 'threading', SimpleNamespace(
        Thread=lambda *, target, daemon: SimpleNamespace(start=lambda: pending.append(target)),
    ))
    cls = wizard._wizard_app_class()
    ui = cls.__new__(cls)
    ui.project_root = tmp_path
    ui._repo_gen = ui._step_gen = ui._repair_gen = ui._apk_qr_gen = ui._doctor_gen = 0
    ui.busy = False
    ui.pending = pending
    ui.dialogs = dialogs
    ui.log = lambda *_: None
    ui._ui_call = lambda fn: fn()
    ui.setup_mod = SimpleNamespace()
    return ui


def test_r16_31_standalone_source_and_bundled_setup(tmp_path, monkeypatch):
    # No project imports on sys.path, no venv installation or GUI startup.
    source = ROOT / 'tools' / 'hermes_mobile_setup.py'
    probe = subprocess.run([sys.executable, '-I', '-B', '-S', str(source), '--help'],
                           cwd=tmp_path, text=True, capture_output=True, timeout=15, check=True)
    assert 'apk-qr' in probe.stdout
    bundle = load_tool('build_setup_exe')
    for module in bundle._bundled_setup_modules():
        (tmp_path / module.name).write_bytes(module.read_bytes())
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    monkeypatch.setenv('HERMES_OTA_DIR', str(tmp_path / 'alternate'))
    monkeypatch.setitem(sys.modules, 'hermes_mobile_setup_gui', None)
    packed = wizard._load_setup_module(tmp_path / 'unrelated')
    assert packed.resolve_ota_directory(tmp_path) == tmp_path / 'alternate'
    assert packed.normalize_github_repo('  owner/repo  ') == 'owner/repo'


def test_r16_31_apk_qr_passes_selected_directory(tmp_path, monkeypatch):
    target = tmp_path / 'custom'
    target.mkdir()
    monkeypatch.setenv('HERMES_OTA_DIR', str(target))
    monkeypatch.setattr(setup, '_resolve_bridge_python', lambda _: tmp_path / 'python.exe')
    monkeypatch.setattr(setup, '_inspect_desktop_app_config', lambda *_: {
        'present': True, 'valid': True, 'config': {'hostname': 'pc.example.ts.net', 'port': 8443},
    })
    seen = []

    def run(argv, **_):
        seen.append(argv[argv.index('--ota-dir') + 1])
        return SimpleNamespace(returncode=0, stdout='{"token": "test"}')

    monkeypatch.setattr(setup.subprocess, 'run', run)
    setup.run_apk_qr(project_root=tmp_path)
    assert seen == [str(target)]
    assert setup.resolve_ota_directory(tmp_path) == target
    monkeypatch.delenv('HERMES_OTA_DIR')
    assert setup.resolve_ota_directory(tmp_path) == tmp_path / '.private' / 'ota'


def test_r16_32_running_on_old_home_requires_bridge_restart(tmp_path, monkeypatch):
    status = tmp_path / '.private' / 'bridge' / 'status.json'
    status.parent.mkdir(parents=True)
    cfg = dict(hostname='pc.example.ts.net', port=8443, bind='100.64.0.5', expected_profile_id=str(tmp_path / 'new'))
    monkeypatch.setattr(setup, '_inspect_desktop_app_config', lambda *_: {'valid': True, 'config': cfg})

    def verify(home):
        status.write_text(json.dumps({
            **cfg, 'expected_profile_id': str(home), 'bridge': 'running',
            'pid': 101, 'started_at': datetime.now(UTC).isoformat(),
        }), encoding='utf-8')
        return wizard.verify_bridge_started(
            tmp_path, setup, pid_check_fn=lambda *_: True,
            probe_fn=lambda _: {'reachable': True, 'status': 200, 'bridge': 'running'},
        )

    ok, info = verify(tmp_path / 'old')
    assert not ok and 'Bridge' in info and 'Restart' in info
    assert verify(tmp_path / 'new')[0]


def test_r16_33_failed_second_start_keeps_owner_status(tmp_path, monkeypatch, capsys):
    runner = tmp_path / 'tools' / 'desktop_port_server.py'
    runner.parent.mkdir()
    runner.write_bytes((ROOT / 'tools' / runner.name).read_bytes())
    (tmp_path / 'bridge' / 'src').mkdir(parents=True)
    status = tmp_path / '.private' / 'bridge' / 'status.json'
    status.parent.mkdir(parents=True)
    original = b'{"pid":101,"bridge":"running"}'
    status.write_bytes(original)
    bad_config = tmp_path / 'bad.json'
    bad_config.write_text('{', encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', [str(runner), '--app-config', str(bad_config)])
    monkeypatch.setattr(sys, 'path', list(sys.path))
    owner = desktop_app._acquire_bridge_instance_lock(status.parent)
    assert owner is not None
    try:
        with pytest.raises(SystemExit) as failure:
            runpy.run_path(str(runner), run_name='__main__')
        assert failure.value.code == 3
        assert json.loads(capsys.readouterr().out)['result'] == 'refused'
        assert status.read_bytes() == original
    finally:
        desktop_app._release_bridge_instance_lock(owner)


@pytest.mark.parametrize('fail', [False, True])
def test_r16_35_github_choice_supersedes_local_qr(app, fail):
    app.step = 2
    app.apk_text = app.apk_qr_canvas = SimpleNamespace(winfo_exists=lambda: True)
    drawn = []
    app._draw_qr_on = lambda _, data: drawn.append(data)
    app._set_apk_info = lambda _: None

    def generate(**_):
        if fail:
            raise RuntimeError('obsolete')
        return {'apk_url': 'local'}

    app.setup_mod.run_apk_qr = generate
    app._generate_apk_qr_async()
    app._show_apk_url('public', 'GitHub Releases')
    app.pending.pop()()
    assert drawn == ['public'] and app.last_apk_url == 'public'
    assert not app.dialogs


def test_r16_36_rescan_during_repair_keeps_final_result(app):
    states = []
    app.repair_scan_btn = SimpleNamespace(configure=lambda **kw: states.append(kw['state']))
    app._paint_repair = lambda: None
    app.setup_mod.run_repair_fix = lambda **_: {'audit_after': {'ok': True}}
    app._apply_repair_async()
    app._run_repair_async()
    assert len(app.pending) == 1
    app.pending.pop()()
    assert app.repair_audit == {'ok': True}
    assert states == ['disabled', 'normal'] and not app.busy


@pytest.mark.parametrize('present, reason, hint', [
    (False, 'missing', 'init --interactive --generate-tls --apply'),
    (True, 'tls_cert_or_key_missing', 'repair --apply'),
    (True, 'invalid_port', 'invalid_port'),
])
def test_r16_37_pair_offers_specific_recovery(tmp_path, monkeypatch, present, reason, hint):
    monkeypatch.setattr(setup, '_resolve_bridge_python', lambda _: tmp_path / 'python.exe')
    monkeypatch.setattr(setup, '_inspect_desktop_app_config', lambda *_: {
        'present': present, 'valid': False, 'error': reason,
    })
    with pytest.raises(FileNotFoundError) as failure:
        setup.run_pair(project_root=tmp_path)
    assert hint in str(failure.value)
    assert 'init --interactive --apply' not in str(failure.value)


def test_r16_38_integrity_error_points_to_recovery_not_backup(tmp_path, monkeypatch):
    db = tmp_path / '.private' / 'bridge' / 'metadata.sqlite3'
    db.parent.mkdir(parents=True)
    db.touch()
    monkeypatch.setattr(setup, '_check_private_dir_acl', lambda *_: {'present': False})
    monkeypatch.setattr(setup, '_tailscale_status', lambda: {})
    monkeypatch.setattr(setup, 'probe_stock_hermes_gateway', lambda *_: {'reachable': False})
    con = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: ('corrupt',)), close=lambda: None)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: con)
    checks = setup.run_repair_audit(project_root=tmp_path, hermes_dir=tmp_path)['checks']
    result = next(c for c in checks if c['id'] == 'bridge_db')
    assert result['status'] == 'error'
    assert 'cli backup' not in result['fix_hint']
    assert 'docs/INSTALL.md' in result['fix_hint']
    assert 'Recovering the Bridge database' in (ROOT / 'docs' / 'INSTALL.md').read_text(encoding='utf-8')
    assert 'Odzyskiwanie bazy Bridge' in (ROOT / 'docs' / 'i18n' / 'pl' / 'INSTALL.md').read_text(encoding='utf-8')


def test_r16_45_late_doctor_respects_user_options(app):
    app._edited_install_options = set()
    app.step = 0
    app.var_create_venv = SimpleNamespace(set=lambda value: setattr(app, 'venv', value))
    app.var_gen_tls = SimpleNamespace(set=lambda value: setattr(app, 'tls', value))
    app.setup_mod.run_doctor = lambda **_: {'bridge_venv_ready': False, 'desktop_app_config_valid': False}
    app._run_doctor_async()
    app.step = 1
    app.venv = False
    app._edited_install_options.add('create_venv')
    app.pending.pop()()
    assert app.venv is False and app.tls is True


def test_r16_46_preview_output_is_in_apk_folder(tmp_path):
    preview = tmp_path / 'android' / 'app' / 'build' / 'outputs' / 'apk' / 'debug'
    preview.mkdir(parents=True)
    assert wizard.apk_output_directory(tmp_path) == preview.parent


@pytest.mark.parametrize('slug, valid, canonical', [
    ('  owner/repo  ', True, 'owner/repo'),
    ('', True, ''),
    (None, True, None),
    ('a' * 64 + '/' + 'b' * 100, True, 'a' * 64 + '/' + 'b' * 100),
    ('a' * 65 + '/test', False, None),
    ('owner/' + 'b' * 101, False, None),
    (42, False, None),
])
def test_r16_47_shared_repo_validation_and_preservation(tmp_path, monkeypatch, slug, valid, canonical):
    from test_desktop_app import configuration

    path, cfg = configuration(tmp_path)
    cfg['github_updates_repo'] = slug
    path.write_text(json.dumps(cfg), encoding='utf-8')
    assert setup._validate_desktop_config_dict(cfg)[0] is valid
    if valid:
        assert desktop_app.load_config(path, project_root=tmp_path)['github_updates_repo'] == canonical
    else:
        with pytest.raises(ValueError):
            desktop_app.load_config(path, project_root=tmp_path)
    path.rename(tmp_path / 'desktop' / 'desktop-app.json')
    monkeypatch.setattr(setup, '_detect_tailscale', lambda: {})
    preview = setup.run_init(project_root=tmp_path, hermes_home=tmp_path, hostname=cfg['hostname'],
                             bind=cfg['bind'], force=True)['config_preview']
    assert ('github_updates_repo' in preview) is valid
    assert preview.get('github_updates_repo') == canonical


def test_r16_49_strict_reports_advisory_locations(monkeypatch, capsys):
    gate = load_tool('pre_opensource_audit')
    monkeypatch.setattr(gate, 'audit_repository', lambda *_a, **_kw: {
        'tracked_files_scanned': 1, 'tracked_secrets_clean': True, 'forbidden_files': [],
        'runtime_code_clean': True, 'runtime_findings': [], 'signing_template_ready': True,
        'installer_ready': True, 'advisory_findings_count': 1, 'open_source_gate_ready': False,
        'advisory_findings': [{'file': 'docs/sample.md', 'line': 8, 'rule': 'sample'}],
    })
    assert gate.main(['--strict']) == 1
    assert 'ADVISORY: docs/sample.md:8 (sample)' in capsys.readouterr().out
