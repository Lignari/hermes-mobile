"""Unit tests for Sprint F PC installer CLI and Pre-Open-Source Gate scanner (T-115, T-116)."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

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
audit_cli = _load_tool('pre_opensource_audit')


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_project(tmp_path: Path) -> Path:
    proj = tmp_path / 'project'
    plugin_src = proj / 'desktop-plugin' / 'plugin.js'
    plugin_src.parent.mkdir(parents=True, exist_ok=True)
    plugin_src.write_bytes(b'// hermes mobile plugin v0.2.33\nexport const version = "0.2.33";\n')
    return proj


def test_setup_doctor_dry_run_apply_status_and_rollback(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(setup_cli, '_is_hermes_running', lambda: False)
    proj = _make_fake_project(tmp_path)
    target = tmp_path / 'hermes-desktop'
    target.mkdir()
    original_plugin = b'// pre-existing desktop plugin\nconsole.log("orig");\n'
    (target / 'plugin.js').write_bytes(original_plugin)
    state_db_bytes = b'SQLite format 3\x00dummy-state'
    (target / 'state.db').write_bytes(state_db_bytes)
    backup_root = tmp_path / 'backups'

    # 1. Doctor (read-only) — strict ready requires full environment (venv, config, TLS, gateway)
    doc = setup_cli.run_doctor(project_root=proj, hermes_dir=target)
    assert doc['ready'] is False
    assert doc['desktop_plugin_source_present'] is True
    assert doc['hermes_dir_exists'] is True
    assert doc['installed_plugin_present'] is True

    # 2. Setup dry-run makes zero changes
    dry = setup_cli.run_setup(target_dir=target, backup_root=backup_root, project_root=proj, apply=False)
    assert dry['dry_run'] is True
    assert dry['applied'] is False
    assert (target / 'plugin.js').read_bytes() == original_plugin
    assert not (target / 'hermes-mobile.setup.json').exists()
    assert not backup_root.exists()

    # 3. Setup --apply writes plugin + manifest, creates SHA-256 backup, leaves state.db untouched
    applied = setup_cli.run_setup(target_dir=target, backup_root=backup_root, project_root=proj, apply=True)
    assert applied['applied'] is True
    assert (target / 'plugin.js').read_bytes() == (proj / 'desktop-plugin' / 'plugin.js').read_bytes()
    assert (target / 'hermes-mobile.setup.json').is_file()
    assert (target / 'state.db').read_bytes() == state_db_bytes

    backup_dir = Path(applied['backup_dir'])
    assert (backup_dir / 'manifest.json').is_file()

    # 4. Status lists the backup
    status = setup_cli.run_status(backup_root=backup_root, project_root=proj)
    assert len(status['backups']) == 1
    assert status['backups'][0]['backup_dir'] == str(backup_dir)
    assert status['backups'][0]['file_count'] == 2

    # 5. Rollback dry-run makes zero changes
    rb_dry = setup_cli.run_rollback(backup_dir=backup_dir, apply=False)
    assert rb_dry['dry_run'] is True
    assert (target / 'hermes-mobile.setup.json').is_file()

    # 6. Rollback --apply restores pre-existing plugin.js byte-for-byte and removes setup-added file
    rb_done = setup_cli.run_rollback(backup_dir=backup_dir, apply=True)
    assert rb_done['applied'] is True
    assert _sha256((target / 'plugin.js').read_bytes()) == _sha256(original_plugin)
    assert not (target / 'hermes-mobile.setup.json').exists()
    assert (target / 'state.db').read_bytes() == state_db_bytes


def test_setup_rejects_traversal_relative_and_root_paths(tmp_path: Path):
    proj = _make_fake_project(tmp_path)
    with pytest.raises(ValueError):
        setup_cli.run_setup(target_dir=Path('relative/dir'), project_root=proj, apply=False)
    with pytest.raises(ValueError):
        setup_cli.run_setup(target_dir=tmp_path / 'a' / '..' / 'b', project_root=proj, apply=False)
    with pytest.raises(ValueError):
        setup_cli.validate_safe_directory(Path(tmp_path.anchor))


def test_rollback_rejects_corrupted_backup_payload(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(setup_cli, '_is_hermes_running', lambda: False)
    proj = _make_fake_project(tmp_path)
    target = tmp_path / 'hermes-desktop'
    target.mkdir()
    (target / 'plugin.js').write_bytes(b'original content')
    backup_root = tmp_path / 'backups'

    applied = setup_cli.run_setup(target_dir=target, backup_root=backup_root, project_root=proj, apply=True)
    backup_dir = Path(applied['backup_dir'])
    (backup_dir / 'files' / 'plugin.js').write_bytes(b'tampered backup bytes')

    with pytest.raises(ValueError, match='Corrupted backup payload'):
        setup_cli.run_rollback(backup_dir=backup_dir, apply=True)


def _make_clean_oss_fixture(root: Path) -> None:
    (root / 'android' / 'signing.properties.example').parent.mkdir(parents=True, exist_ok=True)
    (root / 'android' / 'signing.properties.example').write_text('HERMES_RELEASE_STORE_FILE=\n', encoding='utf-8')
    (root / 'android' / 'app').mkdir(parents=True, exist_ok=True)
    (root / 'android' / 'app' / 'build.gradle.kts').write_text(
        'val appId = "HERMES_APP_ID"\nval store = "HERMES_RELEASE_STORE_FILE"\n',
        encoding='utf-8',
    )
    for rel in audit_cli.INSTALLER_FILES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes((PROJECT_ROOT / rel).read_bytes())
    (root / 'bridge' / 'src').mkdir(parents=True, exist_ok=True)
    (root / 'bridge' / 'src' / 'app.py').write_text('def hello(): return "ok"\n', encoding='utf-8')


def test_pre_opensource_audit_passes_on_clean_fixture(tmp_path: Path):
    _make_clean_oss_fixture(tmp_path)
    report = audit_cli.audit_repository(tmp_path, scan_dir_only=True)
    assert report['tracked_secrets_clean'] is True
    assert report['runtime_code_clean'] is True
    assert report['signing_template_ready'] is True
    assert report['installer_ready'] is True
    assert report['advisory_findings_count'] == 0
    assert report['open_source_gate_ready'] is True
    assert audit_cli.main(['--repo-root', str(tmp_path), '--scan-dir', '--strict', '--json']) == 0


def test_pre_opensource_audit_catches_keystore_and_runtime_secrets(tmp_path: Path):
    _make_clean_oss_fixture(tmp_path)
    (tmp_path / 'android' / 'release.keystore').write_bytes(b'dummy-keystore')
    (tmp_path / 'bridge' / 'src' / 'leak.py').write_text(
        'LOCAL_DIR = r"C:\\Us' + 'ers\\sampleuser\\secret"\nPEM = "-----BEGIN ' + 'PRIVATE KEY-----"\n',
        encoding='utf-8',
    )
    report = audit_cli.audit_repository(tmp_path, scan_dir_only=True)
    assert report['tracked_secrets_clean'] is False
    assert 'android/release.keystore' in report['forbidden_files']
    assert report['runtime_code_clean'] is False
    rules = {item['rule'] for item in report['runtime_findings']}
    assert 'private_win_path' in rules
    assert 'private_key_block' in rules
    assert report['open_source_gate_ready'] is False
    assert audit_cli.main(['--repo-root', str(tmp_path), '--scan-dir']) == 1


def test_pre_opensource_audit_separates_advisory_from_runtime(tmp_path: Path):
    _make_clean_oss_fixture(tmp_path)
    (tmp_path / 'docs').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'docs' / 'legacy.md').write_text('Old host: host.tail' + 'deadbeef.ts.net\n', encoding='utf-8')
    report = audit_cli.audit_repository(tmp_path, scan_dir_only=True)
    assert report['tracked_secrets_clean'] is True
    assert report['runtime_code_clean'] is True
    assert report['advisory_findings_count'] == 1
    assert report['open_source_gate_ready'] is False
    # Non-strict mode passes core gate; strict mode fails due to advisory finding
    assert audit_cli.main(['--repo-root', str(tmp_path), '--scan-dir']) == 0
    assert audit_cli.main(['--repo-root', str(tmp_path), '--scan-dir', '--strict']) == 1


@pytest.mark.parametrize('missing', [
    'setup.ps1', 'tools/hermes_mobile_wizard.py', 'tools/Start-HermesBridge.ps1',
    'tools/desktop_port_server.py', 'bridge/src/hermes_mobile_bridge/installation_options.py',
    'bridge/src/hermes_mobile_bridge/desktop_app.py', 'bridge/requirements-runtime.lock',
    'bridge/src/hermes_mobile_bridge/store.py', 'bridge/src/hermes_mobile_bridge/notifications.py',
])
def test_r17_36_missing_installer_dependency_blocks_export(tmp_path, missing):
    _make_clean_oss_fixture(tmp_path)
    (tmp_path / missing).unlink()
    report = audit_cli.audit_repository(tmp_path, scan_dir_only=True)
    assert report['installer_ready'] is False
    assert report['missing_installer_files'] == [missing]
    assert report['open_source_gate_ready'] is False
    assert audit_cli.main(['--repo-root', str(tmp_path), '--scan-dir', '--strict']) == 1


def test_r17_36_unpack_and_start_installer_help(tmp_path):
    import io
    import subprocess
    import tarfile

    source = PROJECT_ROOT / 'bridge' / 'src' / 'hermes_mobile_bridge'
    assert {p.relative_to(PROJECT_ROOT).as_posix() for p in source.glob('*.py')} <= set(audit_cli.INSTALLER_FILES)
    public = tmp_path / 'public'
    public.mkdir()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w') as bundle:
        for rel in audit_cli.INSTALLER_FILES:
            bundle.add(PROJECT_ROOT / rel, arcname=rel)
    exporter = _load_tool('export_public_snapshot')
    assert exporter._safe_extract_tar(archive.getvalue(), public) == len(audit_cli.INSTALLER_FILES)
    for tool, option in [('hermes_mobile_setup.py', 'apk-qr'), ('hermes_mobile_wizard.py', '--pair')]:
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-S', str(public / 'tools' / tool), '--help'],
            cwd=public, check=True, capture_output=True, text=True, timeout=15,
        )
        assert option in result.stdout


def test_lock_private_dir_acl_preserves_file_readability(tmp_path):
    """Regression: icacls (OI)(CI)(F) with /T on files stripped ACEs leaving TLS certs unreadable."""
    tls_dir = tmp_path / '.private' / 'tls'
    tls_dir.mkdir(parents=True)
    cert = tls_dir / 'host.example.ts.net.crt'
    key = tls_dir / 'host.example.ts.net.key'
    cert.write_text('CERT_CONTENT_OK\n', encoding='utf-8')
    key.write_text('KEY_CONTENT_OK\n', encoding='utf-8')

    res = setup_cli.lock_private_dir_acl(tmp_path)
    assert res.get('present') is True
    assert res.get('restricted') is True, res
    assert cert.read_text(encoding='utf-8') == 'CERT_CONTENT_OK\n'
    assert key.read_text(encoding='utf-8') == 'KEY_CONTENT_OK\n'
