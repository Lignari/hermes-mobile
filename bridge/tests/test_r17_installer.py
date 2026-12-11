"""Regression tests for the Windows installer and the exported onboarding guide."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOST = 'pc.example.ts.net'


def load_tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load_tool('hermes_mobile_setup')
wizard = load_tool('hermes_mobile_wizard')


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """Keep discovery, gateway, Tailscale and Windows ACL operations synthetic."""
    host = {'cli_found': True, 'hostname': HOST, 'bind': '100.64.0.5', 'running': True}
    monkeypatch.setattr(setup, '_detect_tailscale', lambda: host)
    monkeypatch.setattr(setup, '_tailscale_status', lambda: host)
    monkeypatch.setattr(setup, '_check_private_dir_acl', lambda _: {'restricted': True, 'present': True})
    monkeypatch.setattr(setup, 'lock_private_dir_acl', setup._check_private_dir_acl)
    monkeypatch.setattr(setup, 'detect_default_hermes_dir', lambda **_: tmp_path / 'autodetected')
    monkeypatch.setattr(setup, '_probe_bridge_health', lambda _: {'reachable': False})
    monkeypatch.setattr(setup, 'probe_stock_hermes_gateway', lambda *_: {'reachable': True})
    return dict(project_root=tmp_path, hermes_home=tmp_path / 'configured', hostname=HOST,
                bind=host['bind'], apply=True)


@pytest.mark.parametrize('reset', [True, False])
def test_r17_29_host_change_keeps_old_configuration_until_tls_exists(pc, tmp_path, reset):
    path = Path(setup.run_init(**pc)['desktop_config_path'])
    original = path.read_bytes()
    pc['hostname'] = 'changed.example.ts.net'
    with pytest.raises(FileNotFoundError, match='--generate-tls'):
        setup.run_init(**pc, force=True, reset_options=reset)
    assert path.read_bytes() == original
    for extension in ('crt', 'key'):
        (tmp_path / '.private' / 'tls' / f'changed.example.ts.net.{extension}').touch()
    setup.run_init(**pc, force=True, reset_options=reset)
    assert json.loads(path.read_text(encoding='utf-8'))['hostname'] == pc['hostname']


@pytest.mark.parametrize('explicit, source', [(False, 'config'), (True, 'argument')])
def test_r17_30_diagnostics_use_same_home_as_stock(pc, tmp_path, monkeypatch, explicit, source):
    observed = []
    monkeypatch.setattr(setup, '_inspect_desktop_app_config', lambda *_: {
        'valid': True, 'present': True,
        'config': {'expected_profile_id': str(pc['hermes_home']), 'hostname': HOST, 'port': 8443},
        'error': None, 'tls_spki_pin': None,
    })
    monkeypatch.setattr(setup, 'probe_stock_hermes_gateway',
                        lambda home, *_: observed.append(home) or {'reachable': True})
    chosen = tmp_path / 'explicit' if explicit else None
    doc = setup.run_doctor(project_root=tmp_path, hermes_dir=chosen)
    repair = setup.run_repair_audit(project_root=tmp_path, hermes_dir=chosen)
    assert doc['ready'] is False and doc['bridge_state'] == 'not_checked'
    assert any('--bridge-url' in action for action in doc['next_actions'])
    assert observed == [chosen or pc['hermes_home']] * 2
    assert doc['hermes_dir_source'] == repair['hermes_dir_source'] == source


def test_r17_31_concurrent_init_excludes_other_process(pc, tmp_path, monkeypatch):
    # Run a second, independent installer while the first prepares its new config.
    script = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('setup', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m._detect_tailscale = lambda: {}
m._check_private_dir_acl = lambda _: {'restricted': True}
try:
    m.run_init(project_root=Path.cwd(), hermes_home=Path.cwd(), hostname='other.example.ts.net',
               bind='100.64.0.7', apply=True, lock_acl=False)
except FileExistsError:
    print('busy')
else:
    print('overwrote')
"""
    outcomes = []

    def competing_install(_):
        process = subprocess.run([sys.executable, '-I', '-B', '-c', script, setup.__file__],
                                 cwd=tmp_path, check=True, capture_output=True, text=True, timeout=15)
        outcomes.append(process.stdout.strip())
        return {'restricted': True}

    monkeypatch.setattr(setup, 'lock_private_dir_acl', competing_install)
    path = Path(setup.run_init(**pc)['desktop_config_path'])
    assert outcomes == ['busy']
    assert json.loads(path.read_text(encoding='utf-8'))['hostname'] == HOST


def test_r17_31_never_replace_a_file_created_during_init(pc, tmp_path, monkeypatch):
    path = tmp_path / 'desktop' / 'desktop-app.json'

    def external_writer(_):
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'first writer')
        return {'restricted': True}

    monkeypatch.setattr(setup, 'lock_private_dir_acl', external_writer)
    with pytest.raises(FileExistsError):
        setup.run_init(**pc)
    assert path.read_bytes() == b'first writer'
    assert not list(path.parent.glob('*.tmp'))


def test_r17_32_doctor_one_executable_init_after_interruption(pc, tmp_path, monkeypatch):
    monkeypatch.setattr(setup, '_check_private_dir_acl', lambda _: {'restricted': False, 'present': True})
    actions = setup.run_doctor(project_root=tmp_path)['next_actions']
    commands = [a.split('setup.ps1 ', 1)[1] for a in actions if 'setup.ps1 init ' in a]
    assert len(commands) == 1
    args = commands[0].split()
    assert {'--interactive', '--generate-tls', '--apply', '--lock-acl'} <= set(args)
    monkeypatch.setattr(setup, '_prompt', lambda _label, default: default)
    monkeypatch.setattr(setup, '_safe_which_exe', lambda *_: 'synthetic')
    real_init = setup.run_init
    monkeypatch.setattr(setup, 'run_init', lambda **kwargs: real_init(project_root=tmp_path, **kwargs))

    def issue(cmd, **_):
        for flag in ('--cert-file', '--key-file'):
            Path(cmd[cmd.index(flag) + 1]).touch()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(setup.subprocess, 'run', issue)
    assert setup.main(args) == 0
    cfg = json.loads((tmp_path / 'desktop' / 'desktop-app.json').read_text(encoding='utf-8'))
    assert Path(cfg['tls_cert']).is_file() and Path(cfg['tls_key']).is_file()


@pytest.mark.parametrize('probe, state', [
    ({'reachable': False, 'error': 'TimeoutError'}, 'unavailable'),
    ({'reachable': True, 'configured': True, 'connected': False}, 'waiting_for_hermes'),
    ({'reachable': True, 'configured': True, 'connected': True}, 'connected'),
])
def test_r17_33_connection_required_for_readiness(pc, tmp_path, monkeypatch, probe, state):
    monkeypatch.setattr(setup, '_resolve_bridge_python', lambda _: tmp_path / 'python.exe')
    monkeypatch.setattr(setup, '_probe_python_313', lambda _: (True, '3.13.0'))
    monkeypatch.setattr(setup, '_venv_import_failures', lambda *_a, **_kw: [])
    monkeypatch.setattr(setup, '_inspect_desktop_app_config', lambda *_: {
        'valid': True, 'present': True, 'config': {'hostname': HOST, 'port': 8443},
        'error': None, 'tls_spki_pin': 'synthetic',
    })
    monkeypatch.setattr(setup, '_probe_bridge_health', lambda _: probe)
    doc = setup.run_doctor(project_root=tmp_path, bridge_url=f'https://{HOST}:8443/mobile/v1/health')
    _, ready = wizard.build_done_summary(doc, 1, autostart_registered=True)
    assert ready == doc['ready'] == (state == 'connected')
    assert doc['bridge_state'] == state
    assert any('pair-ui' in a for a in doc['next_actions']) == ready


@pytest.fixture
def pairing(tmp_path, monkeypatch):
    dialogs, workers, buttons, windows = [], [], {}, []

    class Widget:
        def __init__(self, *_, **kw):
            if 'command' in kw:
                buttons[kw['text']] = kw['command']
            self.value = kw.get('value')

        def get(self):
            return self.value

        def winfo_exists(self):
            return True

        def __getattr__(self, name):
            return lambda *_a, **_kw: None

    messages = SimpleNamespace(**{name: lambda *args: dialogs.append(args)
                                  for name in ('showinfo', 'showerror', 'showwarning')})
    tk = SimpleNamespace(messagebox=messages, filedialog=None, scrolledtext=None,
                         Toplevel=lambda *_: windows.append(True) or Widget(),
                         Frame=Widget, Label=Widget, Radiobutton=Widget, Checkbutton=Widget,
                         IntVar=Widget, BooleanVar=lambda **_: Widget(value=True), Button=Widget)
    monkeypatch.setitem(sys.modules, 'tkinter', tk)
    monkeypatch.setattr(wizard, 'threading', SimpleNamespace(
        Thread=lambda *, target, daemon: SimpleNamespace(start=lambda: workers.append(target))))
    cls = wizard._wizard_app_class()
    ui = cls.__new__(cls)
    ui.root = SimpleNamespace(winfo_exists=lambda: True, after=lambda _delay, fn: fn())
    ui.project_root = tmp_path
    ui.step = 3
    ui._step_gen = ui._repo_gen = 0
    ui._approval_dialog_open = False
    ui._seen_pending_ids = set()
    ui._schedule_pending_poll = lambda: None
    ui.log = lambda _: None
    ui.setup_mod = setup
    ui._bridge_cli_ctx = lambda: (tmp_path, 'python', 'data', None, {}, None)
    ui.dialogs, ui.workers, ui.buttons, ui.windows = dialogs, workers, buttons, windows
    ui.status = SimpleNamespace(stdout=json.dumps({'pending_device_keys': [
        {'pairing_id': 'pending', 'fingerprint': 'a' * 64}]}))
    return ui


def test_r17_29_wizard_offers_new_host_certificate_unless_manually_overridden(pairing):
    ui = pairing
    ui.step = 0
    ui._doctor_gen = 0
    ui._edited_install_options = set()
    ui.var_host = SimpleNamespace(get=lambda: HOST)
    ui.var_create_venv = SimpleNamespace(set=lambda _: None)
    changes = []
    ui.var_gen_tls = SimpleNamespace(set=changes.append)
    ui.setup_mod = SimpleNamespace(run_doctor=lambda **_: {
        'configured_hostname': 'old.example.ts.net', 'desktop_app_config_valid': True,
    })
    ui._run_doctor_async()
    ui.workers.pop()()
    assert changes == [True]
    ui._edited_install_options.add('gen_tls')
    ui._run_doctor_async()
    ui.workers.pop()()
    assert changes == [True]


def test_r17_34_retry_transient_status_read_and_ignore_old_step(pairing, monkeypatch):
    ui = pairing
    replies = iter([ui.status, None, ui.status, ui.status, ui.status])

    def status(*_a, **_kw):
        response = next(replies)
        if response is None:
            raise OSError('transient')
        return response

    monkeypatch.setattr(wizard.subprocess, 'run', status)
    ui._poll_pending_once()
    ui.workers.pop(0)()
    ui.workers.pop(0)()
    assert not ui._seen_pending_ids and not ui.windows
    ui._poll_pending_once()
    ui.workers.pop(0)()
    ui.workers.pop(0)()
    assert ui._seen_pending_ids == {'pending'} and len(ui.windows) == 1
    ui._approval_dialog_open = False
    ui._approve_pending_async()
    ui._step_gen += 1
    ui.step = 4
    ui.workers.pop(0)()
    assert len(ui.windows) == 1


@pytest.mark.parametrize('apply', [True, False])
@pytest.mark.parametrize('busy', [True, False])
def test_r17_35_incomplete_integrity_check_never_reports_success(pc, tmp_path, monkeypatch, apply, busy):
    db = tmp_path / '.private' / 'bridge' / 'metadata.sqlite3'
    db.parent.mkdir(parents=True)
    db.touch()

    def fail(_):
        error = sqlite3.DatabaseError('unavailable')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY if busy else sqlite3.SQLITE_CORRUPT
        raise error

    monkeypatch.setattr(sqlite3, 'connect', lambda *_a, **_kw: SimpleNamespace(execute=fail, close=lambda: None))
    audit = setup.run_repair_audit(project_root=tmp_path)
    result = next(check for check in audit['checks'] if check['id'] == 'bridge_db')
    assert result['status'] == 'error'
    assert result['verification'] == ('busy' if busy else 'incomplete')
    # Isolate the exit code from other expected errors of an empty test project.
    only_db = {'checks': [result], 'summary': {'error': 1, 'ok': 0, 'warn': 0, 'auto_fixable': 0}}
    monkeypatch.setattr(setup, 'run_repair_audit', lambda **_: only_db)
    monkeypatch.setattr(setup, 'run_repair_fix', lambda **_: {'errors': [], 'audit_after': only_db})
    assert setup.main(['repair', '--json'] + (['--apply'] if apply else [])) == 2


def test_r17_42_grant_failure_does_not_hide_pairing_success(pairing, monkeypatch):
    ui = pairing
    calls = []

    def run(cmd, **_):
        if 'status' in cmd:
            return ui.status
        calls.append(cmd[cmd.index('data') + 1])
        if 'grant-local-profiles' in cmd:
            raise OSError('unavailable')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(wizard.subprocess, 'run', run)
    ui._approve_pending_async()
    ui.workers.pop()()
    ui.buttons['Approve selected device']()
    ui.workers.pop()()
    assert calls == ['approve-pairing', 'grant-local-profiles']
    text = ui.dialogs[-1][1]
    assert 'paired' in text and 'Manage devices' in text


def test_r17_37_local_ota_recipes_are_complete():
    text = (ROOT / 'docs' / 'INSTALL.md').read_text(encoding='utf-8')
    blocks = [part.split('```', 1)[0] for part in text.split('```powershell')[1:]]
    for task, apk, package in [('assembleDebug', 'app-debug.apk', 'org.hermesmobile.app.preview'),
                                ('assembleRelease', 'app-release.apk', 'org.hermesmobile.app')]:
        recipe = next(block for block in blocks if task in block and apk in block)
        assert f"$env:HERMES_OTA_PACKAGE_ID = '{package}'" in recipe
        assert '$env:HERMES_OTA_SIGNER_SHA256' in recipe
        assert recipe.index(task) < recipe.index('publish_ota_release.py') < recipe.index('Start-HermesBridge.ps1')
        assert recipe.index('Start-HermesBridge.ps1') < recipe.index('doctor --bridge-url') < recipe.index('apk-qr')


def test_r17_43_stock_instructions_use_installer_doctor():
    text = (ROOT / 'bridge' / 'README.md').read_text(encoding='utf-8')
    block = text.split('```powershell', 1)[1].split('```', 1)[0]
    assert 'hermes_mobile_bridge.cli doctor' not in block
    assert 'Set-Location ..' in block and r'.\setup.ps1 doctor' in block


def test_r17_44_guide_installs_before_pairing_and_notifications():
    text = (ROOT / 'docs' / 'INSTALL.md').read_text(encoding='utf-8')
    assert text.index('## Step 5 — Install') < text.index('## Step 6 — Pair')
    assert text.index('## Step 6 — Pair') < text.index('## Step 7 — Background Notifications')
    pl_text = (ROOT / 'docs' / 'i18n' / 'pl' / 'INSTALL.md').read_text(encoding='utf-8')
    assert pl_text.index('## Krok 5 — Instalacja') < pl_text.index('## Krok 6 — Parowanie')
    assert pl_text.index('## Krok 6 — Parowanie') < pl_text.index('## Krok 7 — Powiadomienia')
