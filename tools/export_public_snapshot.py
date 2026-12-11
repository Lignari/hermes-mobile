"""Export a 100% clean, standalone public-release snapshot from Git HEAD.

Uses `git archive HEAD` so ONLY tracked files are exported (zero `.git/`, zero `.private/`,
zero `desktop-app.json`, zero `google-services.json`, zero keystores/databases/artifacts),
extracts into a temporary sibling staging directory first, verifies it with
`tools/pre_opensource_audit.py --scan-dir --strict`, and atomically swaps into the target
directory only after all checks pass.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / 'artifacts' / 'public-release-export'
_SAFE_REF_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/@~^-]{0,127}$')

# Internal dev/prototype files kept in the local workspace & history, but omitted
# from the clean, squashed public-release snapshot (Windows + Stock Hermes only).
PUBLIC_EXPORT_EXCLUDE_FILES = frozenset({
    'AGENTS.md',
    'docs/ODBIOR.md',
    'docs/PLAN_AGENTOWY.md',
    'docs/PRD.md',
    'docs/TECH_STACK.md',
    'docs/UI_DESIGN_SYSTEM.md',
    'tools/PIPELINE.md',
    'tools/Build-Preview.ps1',
    'tools/Set-BridgeAutostart.ps1',
    'tools/Start-BridgeOnce.ps1',
    'tools/Start-Preview.ps1',
    'tools/Unify-CoreMobileView.ps1',
    'tools/unify_core_mobile_view.py',
    'tools/package_preview.py',
    'tools/prepare_test_avd.py',
    'tools/mobile_bridge.py',
    'tests/test_sdk_race.py',
    'tests/test_pipeline.py',
    'tests/test_launcher_dns.py',
    'tests/test_core_runtime_provenance.py',
    'tests/test_unify_core_mobile_view.py',
    'tests/test_deploy_etap2_pc.py',
    'tests/test_pc_postflight.py',
    'tests/test_desktop_normal_entry.py',
    'tests/test_runtime_mobile_bootstrap.py',
    'tests/test_snapshot_private_exclusion.py',
    'tests/test_mobile_bridge_control.py',
    'tests/test_mobile_bridge_lifecycle_control.py',
    'tests/test_native_control_budget.py',
    'tests/test_delivery_policy.py',
    'tests/test_app_branding.py',
    'bridge/tests/test_build_native_helper.py',
    'bridge/tests/image_plugin_test.mjs',
    'bridge/tests/list_metadata_test.mjs',
    'bridge/tests/image_mustfix_test.mjs',
    'bridge/tests/image_owner_harness.mjs',
    'bridge/tests/sdk_public_error_diagnostic_test.mjs',
})
PUBLIC_EXPORT_EXCLUDE_PREFIXES = (
    'docs/operations/',
    'tools/performance/',
    'tools/runtime/',
    'Audyty bezpieczenstwa/',
)


def _is_excluded_from_public_export(member_name: str) -> bool:
    norm = member_name.replace('\\', '/')
    while norm.startswith('./'):
        norm = norm[2:]
    norm = norm.lstrip('/')
    low = norm.lower()
    if (
        low.endswith(('.pyc', '.pyo'))
        or '/__pycache__/' in f'/{low}'
        or '/.pytest_cache/' in f'/{low}'
    ):
        return True
    if norm in PUBLIC_EXPORT_EXCLUDE_FILES:
        return True
    return any(norm.startswith(prefix) or norm + '/' == prefix for prefix in PUBLIC_EXPORT_EXCLUDE_PREFIXES)


def _is_reparse_or_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _assert_no_reparse_chain(path: Path, label: str) -> None:
    p = path if path.is_absolute() else (Path.cwd() / path)
    for cur in (*reversed(p.parents), p):
        if _is_reparse_or_link(cur):
            raise ValueError(f'Refused symlink/reparse {label} path: {cur}')


def _safe_git_exe() -> str:
    if os.name == 'nt':
        pf = os.environ.get('ProgramFiles') or r'C:\Program Files'
        pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
        for cand in (Path(pf) / 'Git' / 'cmd' / 'git.exe', Path(pf86) / 'Git' / 'cmd' / 'git.exe'):
            if cand.is_file() and not _is_reparse_or_link(cand):
                return str(cand)
        for entry in (os.environ.get('PATH') or '').split(os.pathsep):
            entry = entry.strip().strip('"')
            if not entry or entry in ('.', '.\\', './'):
                continue
            p = Path(entry)
            if not p.is_absolute():
                continue
            cand = p / 'git.exe'
            if cand.is_file() and not _is_reparse_or_link(cand):
                return str(cand)
        raise FileNotFoundError('git.exe not found in canonical or absolute PATH directories')
    for entry in (os.environ.get('PATH') or '').split(os.pathsep):
        entry = entry.strip()
        if not entry or not entry.startswith('/'):
            continue
        cand = Path(entry) / 'git'
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    raise FileNotFoundError('git not found in absolute PATH directories')


def _validate_safe_output_dir(out: Path, repo: Path) -> None:
    """Refuse dangerous destinations that could wipe the repo, parents, drive roots, or user home."""
    _assert_no_reparse_chain(repo, 'repo')
    _assert_no_reparse_chain(repo / 'artifacts', 'artifacts')
    _assert_no_reparse_chain(out, 'output')
    resolved = out.resolve()
    repo_res = repo.resolve()
    home_res = Path.home().resolve()
    artifacts_root = (repo_res / 'artifacts').resolve()

    if resolved == Path(resolved.anchor):
        raise ValueError(f'Refused drive/filesystem root as output directory: {resolved}')
    if resolved == repo_res or resolved in repo_res.parents:
        raise ValueError(f'Refused repository or parent directory as output: {resolved}')
    if resolved == home_res:
        raise ValueError(f'Refused user home directory as output: {resolved}')
    if resolved.name == '.git' or '.git' in resolved.parts:
        raise ValueError(f'Refused .git path as output: {resolved}')
    if resolved.exists():
        if _is_reparse_or_link(resolved) or not resolved.is_dir():
            raise ValueError(f'Unsafe existing output path: {resolved}')
        is_under_artifacts = artifacts_root in resolved.parents
        has_any_entries = any(resolved.iterdir())
        if has_any_entries and not is_under_artifacts:
            raise ValueError(
                f'Refused to overwrite non-empty directory outside artifacts/: {resolved}'
            )


def _safe_extract_tar(raw_tar: bytes, dest_dir: Path) -> int:
    dest_resolved = dest_dir.resolve()
    count = 0
    with tarfile.open(fileobj=io.BytesIO(raw_tar), mode='r:') as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise ValueError(f'Refused symlink/hardlink in archive: {member.name}')
            if _is_excluded_from_public_export(member.name):
                continue
            target = (dest_resolved / member.name).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f'Path traversal detected in archive: {member.name}')
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                target.write_bytes(extracted.read())
                count += 1
    return count


def export_public_snapshot(
    *,
    repo_root: Path = PROJECT_ROOT,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    ref: str = 'HEAD',
) -> dict:
    if not isinstance(ref, str) or not _SAFE_REF_RE.fullmatch(ref):
        raise ValueError(f'Invalid git ref: {ref!r}')
    _validate_safe_output_dir(output_dir, repo_root)
    repo = repo_root.resolve()
    out = output_dir.resolve()

    git_exe = _safe_git_exe()
    proc = subprocess.run(
        [git_exe, 'archive', '--format=tar', ref],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'git archive failed ({proc.returncode}): {err}')

    out.parent.mkdir(parents=True, exist_ok=True)
    staging = out.parent / f'.{out.name}.staging-{secrets.token_hex(4)}'
    staging.mkdir(parents=True, exist_ok=False)
    try:
        exported_files = _safe_extract_tar(proc.stdout, staging)

        audit_script = Path(__file__).resolve().parent / 'pre_opensource_audit.py'
        audit_env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONSTARTUP'}}
        audit_env['PYTHONDONTWRITEBYTECODE'] = '1'
        audit_proc = subprocess.run(
            [sys.executable, '-I', '-B', str(audit_script), '--repo-root', str(staging), '--scan-dir', '--strict', '--json'],
            cwd=str(staging),
            env=audit_env,
            capture_output=True,
            text=True,
            check=False,
        )
        audit_parse_error: str | None = None
        audit_stderr = (audit_proc.stderr or '').strip()[:500]
        if audit_proc.stdout.strip():
            try:
                parsed_audit = json.loads(audit_proc.stdout)
                audit_report = parsed_audit if isinstance(parsed_audit, dict) else {'open_source_gate_ready': False}
                if not isinstance(parsed_audit, dict):
                    audit_parse_error = 'audit JSON root is not an object'
            except json.JSONDecodeError as exc:
                audit_report = {'open_source_gate_ready': False}
                audit_parse_error = f'JSONDecodeError: {exc.msg}'
        else:
            audit_report = {'open_source_gate_ready': False}
            if audit_proc.returncode != 0:
                audit_parse_error = 'empty stdout from pre_opensource_audit.py'

        # Sanity check: ensure no excluded private/vcs/bytecode directories leaked into export
        leaked_dirs = [
            name for name in ('.git', '.private', 'artifacts', 'audyt', 'Audyty bezpieczenstwa')
            if (staging / name).exists()
        ]
        if any(staging.rglob('__pycache__')):
            leaked_dirs.append('__pycache__')
        leaked_files = [
            rel for rel in (
                'desktop/desktop-app.json',
                'android/app/google-services.json',
                'android/signing.properties',
                'docs/SECURITY_AUDIT_HISTORY.md',
            )
            if (staging / rel).exists()
        ]
        leaked_files.extend(
            p.relative_to(staging).as_posix()
            for p in list(staging.rglob('*.pyc'))[:10]
        )

        failure_reasons: list[str] = []
        if audit_parse_error or audit_proc.returncode != 0 and not audit_report.get('tracked_files_scanned'):
            failure_reasons.append('audit_subprocess_error')
        if audit_report.get('tracked_secrets_clean') is False:
            failure_reasons.append('forbidden_files')
        if audit_report.get('runtime_code_clean') is False:
            failure_reasons.append('runtime_findings')
        if int(audit_report.get('files_unreadable_count') or 0) > 0:
            failure_reasons.append('unreadable_files')
        if audit_report.get('signing_template_ready') is False:
            failure_reasons.append('signing_template_not_ready')
        if audit_report.get('installer_ready') is False:
            failure_reasons.append('installer_not_ready')
        if int(audit_report.get('advisory_findings_count') or 0) > 0:
            failure_reasons.append('advisory_findings')
        if leaked_dirs:
            failure_reasons.append('leaked_dirs')
        if leaked_files:
            failure_reasons.append('leaked_files')
        if not failure_reasons and (audit_proc.returncode != 0 or not bool(audit_report.get('open_source_gate_ready'))):
            failure_reasons.append('open_source_gate_not_ready')

        passed = (
            audit_proc.returncode == 0
            and audit_parse_error is None
            and bool(audit_report.get('open_source_gate_ready'))
            and not leaked_dirs
            and not leaked_files
        )
        if passed:
            backup = None
            if out.exists():
                backup = out.parent / f'.{out.name}.prev-{secrets.token_hex(4)}'
                out.rename(backup)
            try:
                staging.rename(out)
            except BaseException:
                if backup is not None and backup.exists() and not out.exists():
                    try:
                        backup.rename(out)
                    except OSError:
                        # Preserve backup intact if restoration fails; never delete it.
                        pass
                raise
            # Delete previous backup ONLY after staging.rename(out) succeeded.
            if backup is not None and backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        else:
            shutil.rmtree(staging, ignore_errors=True)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    audit_summary: dict = {
        'returncode': audit_proc.returncode,
        'tracked_files_scanned': audit_report.get('tracked_files_scanned'),
        'files_read': audit_report.get('files_read'),
        'files_unreadable_count': audit_report.get('files_unreadable_count'),
        'files_unreadable': list(audit_report.get('files_unreadable') or [])[:50],
        'tracked_secrets_clean': audit_report.get('tracked_secrets_clean'),
        'runtime_code_clean': audit_report.get('runtime_code_clean'),
        'signing_template_ready': audit_report.get('signing_template_ready'),
        'installer_ready': audit_report.get('installer_ready'),
        'missing_installer_files': list(audit_report.get('missing_installer_files') or []),
        'advisory_findings_count': audit_report.get('advisory_findings_count'),
        'forbidden_files': list(audit_report.get('forbidden_files') or [])[:50],
        'runtime_findings': list(audit_report.get('runtime_findings') or [])[:50],
        'advisory_findings': list(audit_report.get('advisory_findings') or [])[:50],
        'open_source_gate_ready': audit_report.get('open_source_gate_ready'),
    }
    if audit_parse_error:
        audit_summary['parse_error'] = audit_parse_error
    if audit_stderr:
        audit_summary['stderr'] = audit_stderr

    return {
        'passed': passed,
        'ref': ref,
        'output_dir': str(out),
        'exported_files': exported_files,
        'leaked_dirs': leaked_dirs,
        'leaked_files': leaked_files,
        'failure_reasons': failure_reasons,
        'audit': audit_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='export-public-snapshot', description='Export & verify clean public-release folder')
    parser.add_argument('--repo-root', type=Path, default=PROJECT_ROOT)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument('--ref', type=str, default='HEAD')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    result = export_public_snapshot(repo_root=args.repo_root, output_dir=args.output, ref=args.ref)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        status = 'PASS' if result['passed'] else 'FAIL'
        aud = result['audit']
        print(f"Public Release Export [{status}]: {result['exported_files']} files -> {result['output_dir']}")
        print(f"  open_source_gate_ready : {aud['open_source_gate_ready']}")
        print(f"  tracked_secrets_clean  : {aud['tracked_secrets_clean']}")
        print(f"  runtime_code_clean     : {aud['runtime_code_clean']}")
        print(f"  files_unreadable_count : {aud.get('files_unreadable_count')}")
        print(f"  signing_template_ready : {aud.get('signing_template_ready')}")
        print(f"  installer_ready        : {aud.get('installer_ready')}")
        print(f"  advisory_findings_count: {aud['advisory_findings_count']}")
        if result.get('failure_reasons'):
            print(f"  FAILURE_REASONS: {', '.join(result['failure_reasons'])}")
        if aud.get('missing_installer_files'):
            print('  INSTALLER MISSING:', ', '.join(aud['missing_installer_files']))
        if aud.get('files_unreadable'):
            print(f"  UNREADABLE: {', '.join(aud['files_unreadable'][:10])}")
        if aud.get('forbidden_files'):
            print(f"  FORBIDDEN: {', '.join(aud['forbidden_files'][:10])}")
        if aud.get('runtime_findings'):
            for item in aud['runtime_findings'][:10]:
                print(f"  RUNTIME: {item.get('file')}:{item.get('line')} ({item.get('rule')})")
        if aud.get('advisory_findings'):
            for item in aud['advisory_findings'][:10]:
                print(f"  ADVISORY: {item.get('file')}:{item.get('line')} ({item.get('rule')})")
        if aud.get('parse_error') or aud.get('stderr'):
            print(f"  AUDIT_ERROR: rc={aud.get('returncode')} parse_error={aud.get('parse_error')} stderr={aud.get('stderr')}")
        if result['leaked_dirs'] or result['leaked_files']:
            print(f"  LEAKED: dirs={result['leaked_dirs']} files={result['leaked_files']}")
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
