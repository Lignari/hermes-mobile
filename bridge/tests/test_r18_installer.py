"""Functional installer regression tests. No real network, process startup or publishing."""
import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_r17_installer import ROOT, setup, wizard
from test_r17_installer import pairing as pairing
from test_r17_installer import pc as pc

from hermes_mobile_bridge import desktop_app, stock_control


@pytest.mark.parametrize('launcher', [False, True])
def test_r18_37_frozen_python_search_skips_wrong_interpreter(tmp_path, monkeypatch, launcher):
    if launcher and os.name != 'nt':
        pytest.skip('Windows launcher')
    early, late = tmp_path / 'early', tmp_path / 'late'
    early.mkdir()
    late.mkdir()
    exe = 'python.exe' if os.name == 'nt' else 'python3'
    old = early / exe
    good = late / ('py.exe' if launcher else exe)
    old.touch()
    good.touch()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setenv('PATH', os.pathsep.join(map(str, [early, late])))
    calls = []

    def probe(cmd, **_):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout='3.13.2' if cmd[0] == str(good) else '3.12.1')

    monkeypatch.setattr(setup.subprocess, 'run', probe)
    assert setup._system_python() == str(good)
    assert [cmd[0] for cmd in calls] == [str(old), str(good)]
    if launcher:
        assert calls[-1][1] == '-3.13'


def test_r18_37_no_compatible_python_does_not_create_venv(tmp_path, monkeypatch):
    (tmp_path / 'bridge').mkdir()
    monkeypatch.setattr(setup, '_safe_which_exe', lambda *_a, **_kw: None)
    monkeypatch.setattr(setup, '_probe_python_313', lambda _: (False, '3.12.1'))
    monkeypatch.setenv('PATH', str(tmp_path))
    calls = Mock(side_effect=AssertionError('must not run venv with 3.12'))
    monkeypatch.setattr(setup.subprocess, 'run', calls)
    with pytest.raises(FileNotFoundError, match='3.13'):
        setup.install_bridge_venv(tmp_path)
    calls.assert_not_called()
    assert not (tmp_path / 'bridge' / '.venv').exists()


def test_r18_38_manual_root_and_install_recheck_required_files(pairing, tmp_path, monkeypatch):
    ui = pairing
    ui.busy = False
    chosen = tmp_path / 'parent'
    chosen.mkdir()
    tk = sys.modules['tkinter']
    monkeypatch.setattr(tk, 'filedialog', SimpleNamespace(askdirectory=lambda **_: str(chosen)))
    # The class captures filedialog when created.
    cls = wizard._wizard_app_class()
    cls._pick_repo(ui)
    assert ui.project_root == tmp_path and ui.dialogs
    assert 'pyproject.toml' in ui.dialogs[-1][1]
    assert wizard.find_project_root(ROOT) == ROOT
    ui.project_root = chosen
    ui.dialogs.clear()
    ui._execute_install_async()
    assert ui.dialogs and not ui.workers and not list(chosen.iterdir())


def test_r18_39_preview_instruction_uses_separate_ota_channel(tmp_path):
    text = wizard.format_missing_apk_instructions(tmp_path / 'ota')
    assert 'docs/INSTALL.md' in text and 'ota-preview' in text and 'HERMES_OTA_DIR' in text
    assert 'Set-Content' not in text and 'publish_ota_release.py' not in text
    guide = (ROOT / 'docs' / 'INSTALL.md').read_text(encoding='utf-8')
    preview = guide.split('### Local preview build', 1)[1].split('### Local release build', 1)[0]
    assert "'.private\\ota-preview'" in preview
    assert preview.index('HERMES_OTA_DIR') < preview.index('publish_ota_release.py')
    assert preview.index('publish_ota_release.py') < preview.index('Start-HermesBridge.ps1') < preview.index('apk-qr')


def test_r18_40_diagnostics_reject_missing_and_outdated_dependencies(pc, tmp_path):
    root = tmp_path / 'bridge'
    venv = root / '.venv'
    sp = venv / 'Lib' / 'site-packages'
    py = venv / 'Scripts' / 'python.exe'
    py.parent.mkdir(parents=True)
    py.touch()
    (venv / 'pyvenv.cfg').write_text('version = 3.13.4\n')
    for mod in ('fastapi', 'uvicorn', 'httpx', 'cryptography', 'python_multipart', 'websockets',
                'hermes_mobile_bridge', 'starlette'):
        (sp / mod).mkdir(parents=True)
        (sp / mod / '__init__.py').touch()
    pins = root / 'requirements-runtime.lock'
    pins.write_text('pydantic==2.14.1 \\\n    --hash=sha256:' + 'a' * 64 + '\n', encoding='utf-8')

    def check(expected):
        doc = setup.run_doctor(project_root=tmp_path)
        repair = setup.run_repair_audit(project_root=tmp_path)
        item = next(i for i in repair['checks'] if i['id'] == 'bridge_venv')
        assert doc['bridge_venv_ready'] is expected
        assert (item['status'] == 'ok') is expected
        if not expected:
            assert 'pydantic' in item['detail'] and item['auto_fixable']

    check(False)
    (sp / 'pydantic').mkdir()
    (sp / 'pydantic' / '__init__.py').touch()
    info = sp / 'pydantic-2.14.1.dist-info'
    info.mkdir()
    metadata = info / 'METADATA'
    metadata.write_text('Name: pydantic\nVersion: 1.9.0\n')
    check(False)
    metadata.write_text('Name: pydantic\nVersion: 2.14.1\n')
    check(True)
    (sp / 'pydantic' / '__init__.py').unlink()
    check(False)


def test_r18_41_follow_uses_one_snapshot_across_hermes_restarts(tmp_path, monkeypatch):
    config = dict(expected_profile_id=str(tmp_path / 'old'), data_dir=str(tmp_path / 'data'),
                  bind='100.64.0.6', port=8443, hostname='pc.example.ts.net',
                  tls_cert='synthetic', tls_key='synthetic')
    watched, served = [], []

    def present(home):
        watched.append(home)
        config['expected_profile_id'] = str(tmp_path / 'new')
        return len(watched) > 1

    class StopLoop(Exception):
        pass

    async def serve_locked(snapshot, **_):
        served.append(snapshot['expected_profile_id'])
        if len(served) == 2:
            raise StopLoop

    async def no_delay(_):
        pass

    import hermes_mobile_bridge.cli as cli
    monkeypatch.setattr(desktop_app, 'load_config', lambda _: dict(config))
    monkeypatch.setattr(stock_control, 'is_hermes_gateway_present', present)
    monkeypatch.setattr(cli, 'validate_server', lambda *_: None)
    monkeypatch.setattr(desktop_app, '_serve_locked', serve_locked)
    monkeypatch.setattr(desktop_app.asyncio, 'sleep', no_delay)
    with pytest.raises(StopLoop):
        asyncio.run(desktop_app.serve_following_hermes(tmp_path / 'synthetic.json'))
    assert watched == [tmp_path / 'old'] * 3
    assert served == [str(tmp_path / 'old')] * 2


@pytest.mark.parametrize('moved', ['project_root', 'python_executable', 'server_script', 'data_dir'])
def test_r18_42_diagnostics_reject_copied_installation(pc, tmp_path, moved):
    source, target = tmp_path / 'old', tmp_path / 'new'
    configs = []
    for root in (source, target):
        root.mkdir()
        path = Path(setup.run_init(**{**pc, 'project_root': root})['desktop_config_path'])
        config = json.loads(path.read_text(encoding='utf-8'))
        for key in ('python_executable', 'server_script', 'tls_cert', 'tls_key'):
            item = Path(config[key])
            item.parent.mkdir(parents=True, exist_ok=True)
            item.touch()
        configs.append(config)
    assert setup._inspect_desktop_app_config(target, None)['valid']
    configs[1][moved] = configs[0][moved]
    path.write_text(json.dumps(configs[1]), encoding='utf-8')
    assert not setup.run_doctor(project_root=target)['desktop_app_config_valid']
    repair = setup.run_repair_audit(project_root=target)
    item = next(i for i in repair['checks'] if i['id'] == 'desktop_config')
    assert item['status'] == 'error' and 'Overwrite' in item['fix_hint']


def test_r18_47_leave_step_and_expiry_invalidate_pair_copy(pairing, monkeypatch):
    ui = pairing
    copied = []
    ui.root.clipboard_clear = lambda: None
    ui.root.clipboard_append = copied.append
    ui._pair_qr_gen = 0
    ui._poll_after_id = None
    ui._clear_content = lambda: None
    ui.lbl_subtitle = ui.btn_back = ui.btn_next = Mock()
    ui._render_step_done = lambda: None
    ui.last_pair = {'pair_uri': 'initial'}
    ui._pair_expires_at = float('inf')
    ui._show_step(4)
    assert not ui.last_pair
    ui.step = 3
    ui.last_pair = {'pair_uri': 'current'}
    ui._pair_expires_at = 20.0
    monkeypatch.setattr(wizard, 'time', SimpleNamespace(monotonic=lambda: 19.0))
    ui._copy_value('pair_uri')
    monkeypatch.setattr(wizard, 'time', SimpleNamespace(monotonic=lambda: 20.0))
    ui._copy_value('pair_uri')
    assert copied == ['current'] and not ui.last_pair


@pytest.mark.parametrize('older_error', [True, False])
def test_r18_48_only_latest_done_check_paints(pairing, monkeypatch, older_error):
    ui = pairing
    ui._done_check_gen = 0
    ui.step = 4
    ui.setup_mod = SimpleNamespace(_inspect_desktop_app_config=lambda *_: {'valid': False},
                                   _resolve_bridge_python=lambda _: None,
                                   run_status=lambda **_: {'backups': []})
    ui.setup_mod.run_doctor = Mock(side_effect=[{'fresh': True}, RuntimeError('stale') if older_error else {'fresh': False}])
    monkeypatch.setattr(wizard, 'is_bridge_autostart_registered', lambda: False)
    paints, statuses = [], []
    ui._paint_done_summary = lambda doc, *_a, **_kw: paints.append(doc['fresh'])
    ui._update_done_conn_status = lambda text, _: statuses.append(text)
    ui._check_done_connection_async()
    ui._check_done_connection_async()
    ui.workers.pop()()
    after_fresh = list(statuses)
    ui.workers.pop()()
    assert paints == [True] and statuses == after_fresh


@pytest.mark.parametrize('auto_failed', [True, False])
def test_r18_49_skipped_start_never_claims_running(auto_failed):
    def report(failed):
        return wizard.format_install_completion_message(autostart_failed=auto_failed, bridge_start_failed=failed)
    assert 'skipped' in report(None).lower()
    assert 'Bridge is running' not in report(None)
    assert 'skipped' not in report(True).lower()
    assert 'Bridge is running' not in report(True)
    assert 'Bridge is running' in report(False)


def test_po_repair_finished_guards_destroyed_scan_button(pairing, monkeypatch):
    ui = pairing
    ui.busy = False
    ui._repo_gen = 0
    ui._repair_gen = 0
    ui.repair_scan_btn = Mock()
    ui.repair_scan_btn.winfo_exists.return_value = False
    ui.setup_mod = SimpleNamespace(run_repair_fix=lambda **_: {'actions': [], 'errors': [], 'audit_after': {}})
    ui._paint_repair = lambda: None
    monkeypatch.setattr('tkinter.messagebox.askyesno', lambda *_: True, raising=False)
    monkeypatch.setattr('tkinter.messagebox.showerror', lambda *_: None, raising=False)
    ui._apply_repair_async()
    ui.workers.pop()()
    assert ui.busy is False
    # configure(state='disabled') was called at start, never re-called after winfo_exists() == False.
    assert [call.kwargs for call in ui.repair_scan_btn.configure.call_args_list] == [{'state': 'disabled'}]


@pytest.mark.parametrize(('cfg_ok', 'bridge_state', 'expected'), [
    (False, 'not_checked', 'incomplete_config'),
    (True, 'unavailable', 'config_saved_bridge_offline'),
    (True, 'waiting_for_hermes', 'waiting_for_hermes'),
    (True, 'connected', 'ready_for_pairing'),
])
def test_r16_34_doctor_and_wizard_distinguish_readiness_states(pc, tmp_path, monkeypatch, cfg_ok, bridge_state, expected):
    root = tmp_path / expected
    root.mkdir()
    if cfg_ok:
        path = Path(setup.run_init(**{**pc, 'project_root': root})['desktop_config_path'])
        cfg = json.loads(path.read_text(encoding='utf-8'))
        for key in ('python_executable', 'server_script', 'tls_cert', 'tls_key'):
            item = Path(cfg[key])
            item.parent.mkdir(parents=True, exist_ok=True)
            item.touch()
        monkeypatch.setattr(setup, '_venv_import_failures', lambda *_, **__: [])
        monkeypatch.setattr(setup, '_resolve_bridge_python', lambda _: Path(cfg['python_executable']))
        monkeypatch.setattr(setup, '_probe_python_313', lambda _: (True, '3.13.0'))
        monkeypatch.setattr(setup, '_check_private_dir_acl', lambda _: {'restricted': True})
    monkeypatch.setattr(setup, '_bridge_connection_state', lambda *_: bridge_state)
    doc = setup.run_doctor(project_root=root)
    assert doc['readiness_state'] == expected
    assert doc['readiness_summary']
    items, all_ok = wizard.build_done_summary(doc, approved_devices=1, autostart_registered=True)
    bridge_row = next(row for row in items if 'Bridge' in row[0] and 'Hermes Desktop' in row[0])
    assert all_ok is (expected == 'ready_for_pairing')
    if expected == 'ready_for_pairing':
        assert bridge_row[2] == 'ok'
    elif expected == 'waiting_for_hermes':
        assert bridge_row[2] == 'warn'
    else:
        assert bridge_row[2] == 'err'
