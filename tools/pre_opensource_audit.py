"""Pre-Open-Source Gate audit scanner for Hermes Mobile.

Scans tracked repository files (git ls-files, or --scan-dir for synthetic test fixtures) for:
1. Forbidden tracked sensitive files (keystores, PEMs, google-services*.json, .private/*, DBs, .env, local audits, *.pyc/__pycache__).
2. Private host paths, tailnet hostnames/IPs, signing hashes, and secret signatures across ALL
   text files (UTF-8 and UTF-16 BOM, including JSON keys/values & Base64 text payloads),
   PNG ancillary metadata chunks, and ZIP/JAR entry lists + text members.
3. Open-source build readiness (signing template and Stock installer entry points and dependencies).

Read-only tool: never modifies repository files or Git history.
"""
from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
import re
import stat
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Include every bundled Python module. The archive smoke test checks this list
# against the source package so a new dependency cannot silently escape the gate.
_BRIDGE_MODULES = (
    '__init__', 'admission', 'api', 'app_updates', 'artifact_http', 'attachments', 'backend_features',
    'channel_config', 'cli', 'desktop_app', 'device_auth', 'documents', 'export_cli', 'export_control',
    'exports', 'feature_api', 'feature_contracts', 'hermes_adapter', 'images', 'installation_options',
    'lifecycle', 'live_stream', 'local_profiles', 'mobile_delivery', 'mobile_view', 'notifications', 'polish_tts',
    'receipts', 'reply_media', 'secrets', 'session_metadata_gate', 'signal_contract', 'staging',
    'stock_backend', 'stock_control', 'store', 'tls_info', 'transcript', 'uploads', 'v4_features', 'view_projection',
    'voice_http', 'voice_inbox', 'voice_providers', 'voice_studio', 'voice_studio_worker',
)
INSTALLER_FILES = (
    'setup.ps1', 'tools/hermes_mobile_setup.py', 'tools/hermes_mobile_wizard.py', 'tools/wizard_i18n.py',
    'tools/Start-HermesBridge.ps1', 'tools/desktop_port_server.py',
    'bridge/pyproject.toml', 'bridge/uv.lock', 'bridge/requirements-runtime.lock',
    *(f'bridge/src/hermes_mobile_bridge/{name}.py' for name in _BRIDGE_MODULES),
)

FORBIDDEN_FILE_PATTERNS = (
    '*.keystore',
    '*.jks',
    '*.p12',
    '*.pfx',
    '*.pem',
    '*.key',
    '*.pyc',
    '*.pyo',
    '__pycache__/*',
    '*/__pycache__/*',
    '.pytest_cache/*',
    '*/.pytest_cache/*',
    'google-services*.json',
    'service-account*.json',
    'credentials.json',
    'secrets.json',
    'auth.json',
    '.env',
    '.env.*',
    '*.db',
    '*.db-wal',
    '*.db-shm',
    '*.sqlite',
    '*.sqlite3',
    '*.sqlite3-wal',
    '*.sqlite3-shm',
    'signing.properties',
    '*.signing.properties',
    'desktop-app.json',
    'firebase-*.json',
    '*-firebase-adminsdk-*.json',
    'security_audit_history.md',
    'audyty bezpieczenstwa/*',
    'audyt/*',
    '*/audyt/*',
    '*audyt*.json',
    '*_audyt.*',
)

RUNTIME_PREFIXES = (
    'setup.ps1',
    'android/app/src/',
    'android/app/build.gradle.kts',
    'bridge/src/',
    'tools/hermes_mobile_setup.py',
    'tools/hermes_mobile_wizard.py',
    'tools/Start-HermesBridge.ps1',
    'tools/desktop_port_server.py',
    'tools/publish_ota_release.py',
    'tools/build_setup_exe.py',
    'tools/export_public_snapshot.py',
    'tools/pre_opensource_audit.py',
)

PRIVATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('private_win_path', re.compile(r'(?<![A-Za-z0-9_])[A-Za-z]:(?:\\+|/(?!/))(?:Users(?:\\+|/(?!/))(?:(?!(?:<user>|example|test-user|alice|bob|dev|your)(?:[\\/]|$))[A-Za-z0-9._-]+)|Hermes\b)', re.IGNORECASE)),
    ('private_tailnet_host', re.compile(r'(?<![A-Za-z0-9-])(?:[a-z0-9-]+\.)+(?!example\.ts\.net\b)(?!test\.ts\.net\b)(?!synthetic\.ts\.net\b)[a-z0-9-]+\.ts\.net\b', re.IGNORECASE)),
    ('private_tailnet_ip', re.compile(r'\b100\.(?!100\.100\.100\b)(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.(?!0\.\d+\b)\d{1,3}\.\d{1,3}\b')),
    ('adb_device_serial', re.compile(r'\bR[0-9A-Z]{2}[A-Z0-9]{8}\b|\bSM_[A-Z0-9]{4,}\b')),
    ('windows_sid', re.compile(r'\bS-1-5-21-\d+-\d+-\d+-\d+\b')),
    ('private_key_block', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE ' + r'KEY-----')),
    ('google_api_key', re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b')),
    ('elevenlabs_or_sk_key', re.compile(r'\bsk_[0-9a-f]{24,}\b')),
    ('aws_access_key_id', re.compile(r'\bAKIA[0-9A-Z]{16}\b')),
    ('cloud_or_git_token', re.compile(r'\b(?:sk-proj-|sk-ant-|ghp_|github_pat_|tskey-|xox[baprs]-)[A-Za-z0-9_-]{8,}\b')),
)

_ALLOWED_PNG_CHUNKS = frozenset({
    b'IHDR', b'PLTE', b'tRNS', b'gAMA', b'cHRM', b'sRGB', b'iCCP', b'pHYs', b'IDAT', b'IEND',
})
_BASE64_CANDIDATE_RE = re.compile(r'^[A-Za-z0-9+/]{32,}={0,2}$')
_BINARY_MAGICS = (b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'%PDF-', b'PK\x03\x04', b'GIF87a', b'GIF89a', b'RIFF')
_ZIP_TEXT_SUFFIXES = frozenset({
    '.txt', '.json', '.xml', '.properties', '.cfg', '.ini', '.md',
    '.yml', '.yaml', '.py', '.kt', '.ps1', '.sh', '.env', '.mf',
})


def _safe_git_exe() -> str | None:
    if os.name == 'nt':
        pf = os.environ.get('ProgramFiles') or r'C:\Program Files'
        pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
        for cand in (Path(pf) / 'Git' / 'cmd' / 'git.exe', Path(pf86) / 'Git' / 'cmd' / 'git.exe'):
            if cand.is_file():
                try:
                    info = cand.lstat()
                    if not (stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)):
                        return str(cand)
                except OSError:
                    continue
        for entry in (os.environ.get('PATH') or '').split(os.pathsep):
            entry = entry.strip().strip('"')
            if not entry or entry in ('.', '.\\', './'):
                continue
            p = Path(entry)
            if not p.is_absolute():
                continue
            cand = p / 'git.exe'
            if cand.is_file():
                try:
                    info = cand.lstat()
                    if not (stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)):
                        return str(cand)
                except OSError:
                    continue
        return None
    for entry in (os.environ.get('PATH') or '').split(os.pathsep):
        entry = entry.strip()
        if not entry or not entry.startswith('/'):
            continue
        cand = Path(entry) / 'git'
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _load_local_extra_patterns(root: Path, *, scan_dir_only: bool = False) -> list[tuple[str, re.Pattern[str]]]:
    """Optional gitignored local denylist (.private/audit-local-patterns.txt) for machine-specific checks."""
    candidates = [root / '.private' / 'audit-local-patterns.txt']
    if PROJECT_ROOT != root:
        candidates.append(PROJECT_ROOT / '.private' / 'audit-local-patterns.txt')
    patterns: list[tuple[str, re.Pattern[str]]] = []
    seen_lines: set[str] = set()
    for extra_file in candidates:
        if not extra_file.is_file() or extra_file.is_symlink():
            continue
        try:
            for idx, raw in enumerate(extra_file.read_text(encoding='utf-8', errors='ignore').splitlines(), start=1):
                line = raw.strip()
                if not line or line.startswith('#'):
                    continue
                if line.lower().startswith('public:'):
                    if not scan_dir_only:
                        continue
                    line = line[7:].strip()
                if not line or line.lower() in seen_lines:
                    continue
                seen_lines.add(line.lower())
                patterns.append((f'local_denylist_{idx}', re.compile(r'\b' + re.escape(line) + r'\b', re.IGNORECASE)))
        except OSError:
            continue
    return patterns


def _list_repo_files(root: Path, *, scan_dir_only: bool = False) -> list[str]:
    if not scan_dir_only and (root / '.git').exists():
        git_exe = _safe_git_exe()
        if not git_exe:
            raise RuntimeError('git executable not found while auditing git repository')
        proc = subprocess.run(
            [git_exe, 'ls-files', '-z'],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f'git ls-files failed with exit code {proc.returncode}')
        raw = proc.stdout.decode('utf-8', errors='replace')
        return [entry for entry in raw.split('\x00') if entry]
    files = []
    for path in root.rglob('*'):
        try:
            st = path.lstat()
        except OSError:
            continue
        import stat as _stat
        if _stat.S_ISDIR(st.st_mode) and not _stat.S_ISLNK(st.st_mode) and not (getattr(st, 'st_file_attributes', 0) & 0x400):
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith('.git/'):
            continue
        files.append(rel)
    return sorted(files)


def _is_forbidden_file(rel: str) -> bool:
    norm = rel.replace('\\', '/').lower()
    if (
        norm.startswith('.private/')
        or norm.startswith('audyty bezpieczenstwa/')
        or norm.startswith('audyt/')
        or '/__pycache__/' in f'/{norm}'
        or '/.pytest_cache/' in f'/{norm}'
    ):
        return True
    name = Path(norm).name
    return any(fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(norm, pat) for pat in FORBIDDEN_FILE_PATTERNS)


def _is_runtime_file(rel: str) -> bool:
    norm = rel.replace('\\', '/')
    if norm.startswith('android/app/src/test/') or norm.startswith('android/app/src/androidTest/'):
        return False
    return any(norm == pref or norm.startswith(pref) for pref in RUNTIME_PREFIXES)


def _scan_png_chunks(path: Path) -> list[str]:
    """Return list of unexpected/metadata PNG chunks or structural anomalies (CRC, truncation, trailing bytes)."""
    bad: list[str] = []
    try:
        data = path.read_bytes()
    except OSError:
        return ['unreadable_png']
    if len(data) < 8 or data[:8] != b'\x89PNG\r\n\x1a\n':
        return ['invalid_png_header']
    pos = 8
    saw_iend = False
    while pos < len(data):
        if pos + 12 > len(data):
            bad.append('truncated_png')
            break
        length = struct.unpack('>I', data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        if pos + 12 + length > len(data):
            bad.append('truncated_png')
            break
        chunk_data = data[pos + 8:pos + 8 + length]
        expected_crc = struct.unpack('>I', data[pos + 8 + length:pos + 12 + length])[0]
        if (zlib.crc32(ctype + chunk_data) & 0xFFFFFFFF) != expected_crc:
            bad.append('invalid_png_crc')
        if ctype not in _ALLOWED_PNG_CHUNKS:
            bad.append(ctype.decode('ascii', errors='replace'))
        pos += 12 + length
        if ctype == b'IEND':
            if length != 0:
                bad.append('invalid_iend')
            saw_iend = True
            break
    if not saw_iend:
        bad.append('missing_iend')
    elif pos != len(data):
        bad.append('trailing_data_after_iend')
    return bad


def _scan_zip_entries(
    path: Path,
    active_patterns: tuple[tuple[str, re.Pattern[str]], ...] = (),
) -> list[str]:
    """Check archive member names and bounded text member contents for forbidden/sensitive data."""
    flagged: list[str] = []
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            text_checked = 0
            for info in zf.infolist():
                if _is_forbidden_file(info.filename):
                    flagged.append(info.filename)
                    continue
                if info.is_dir() or not active_patterns or text_checked >= 200:
                    continue
                member_suffix = Path(info.filename).suffix.lower()
                if member_suffix not in _ZIP_TEXT_SUFFIXES or info.file_size <= 0 or info.file_size > 512 * 1024:
                    continue
                text_checked += 1
                try:
                    raw = zf.read(info)
                except OSError:
                    continue
                if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
                    text = raw.decode('utf-16', errors='ignore')
                elif b'\x00' in raw[:1024]:
                    continue
                else:
                    text = raw.decode('utf-8', errors='ignore')
                for rule_name, pattern in active_patterns:
                    if pattern.search(text):
                        flagged.append(f'{info.filename}:{rule_name}')
                        break
    except (OSError, zipfile.BadZipFile):
        return ['corrupt_archive']
    return flagged


def _iter_json_strings(obj, limit: int = 4000):
    stack = [obj]
    seen = 0
    while stack and seen < limit:
        cur = stack.pop()
        if isinstance(cur, str):
            seen += 1
            yield cur
        elif isinstance(cur, dict):
            for k, v in cur.items():
                stack.append(v)
                if isinstance(k, str):
                    stack.append(k)
        elif isinstance(cur, list):
            stack.extend(cur)


def _scan_text_lines(rel: str, text: str, active_patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> list[dict]:
    hits: list[dict] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in active_patterns:
            if pattern.search(line):
                hits.append({'file': rel, 'line': idx, 'rule': rule_name})
                break
    return hits


def _scan_json_decoded(rel: str, text: str, active_patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> list[dict]:
    hits: list[dict] = []
    try:
        parsed = json.loads(text)
    except ValueError:
        return hits
    for s in _iter_json_strings(parsed):
        # Normalized string value (JSON already unescapes \\ -> \)
        for rule_name, pattern in active_patterns:
            if pattern.search(s):
                hits.append({'file': rel, 'line': 0, 'rule': f'{rule_name}:json_decoded'})
                return hits
        # Bounded Base64 text inspection (skip binary payloads like PNG/JPEG/PDF)
        if 32 <= len(s) <= 262144 and len(s) % 4 == 0 and _BASE64_CANDIDATE_RE.fullmatch(s):
            try:
                raw = base64.b64decode(s, validate=True)
            except ValueError:
                continue
            if any(raw.startswith(m) for m in _BINARY_MAGICS) or b'\x00' in raw[:1024]:
                continue
            try:
                decoded = raw.decode('utf-8')
            except UnicodeDecodeError:
                continue
            for rule_name, pattern in active_patterns:
                if pattern.search(decoded):
                    hits.append({'file': rel, 'line': 0, 'rule': f'{rule_name}:base64_decoded'})
                    return hits
    return hits


def audit_repository(root: Path, *, scan_dir_only: bool = False) -> dict:
    tracked = _list_repo_files(root, scan_dir_only=scan_dir_only)
    active_patterns = (*PRIVATE_PATTERNS, *_load_local_extra_patterns(root, scan_dir_only=scan_dir_only))
    forbidden_files: list[str] = []
    runtime_findings: list[dict] = []
    advisory_findings: list[dict] = []
    files_read = 0
    files_unreadable: list[str] = []

    for rel in tracked:
        if _is_forbidden_file(rel):
            forbidden_files.append(rel)
            continue
        path = root / rel
        import stat as _stat
        try:
            st = path.lstat()
        except OSError:
            files_unreadable.append(rel)
            continue
        if _stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400) or not _stat.S_ISREG(st.st_mode):
            files_unreadable.append(rel)
            continue
        is_rt = _is_runtime_file(rel)
        target_bucket = runtime_findings if is_rt else advisory_findings
        suffix = path.suffix.lower()

        if suffix == '.png':
            try:
                path.open('rb').close()
            except OSError:
                files_unreadable.append(rel)
                continue
            files_read += 1
            bad_chunks = _scan_png_chunks(path)
            if bad_chunks:
                target_bucket.append({'file': rel, 'line': 0, 'rule': f'png_metadata_chunks:{",".join(bad_chunks[:5])}'})
            continue

        if suffix in ('.jar', '.zip'):
            try:
                path.open('rb').close()
            except OSError:
                files_unreadable.append(rel)
                continue
            files_read += 1
            bad_entries = _scan_zip_entries(path, active_patterns)
            if bad_entries:
                target_bucket.append({'file': rel, 'line': 0, 'rule': f'archive_forbidden_entry:{bad_entries[0]}'})
            continue

        try:
            raw_bytes = path.read_bytes()
        except OSError:
            files_unreadable.append(rel)
            continue
        files_read += 1
        head = raw_bytes[:8192]
        if head.startswith((b'\xff\xfe', b'\xfe\xff')):
            text = raw_bytes.decode('utf-16', errors='ignore')
        elif b'\x00' in head:
            target_bucket.append({'file': rel, 'line': 0, 'rule': 'unexpected_binary_file'})
            continue
        else:
            text = raw_bytes.decode('utf-8', errors='ignore')

        line_hits = _scan_text_lines(rel, text, active_patterns)
        if line_hits:
            target_bucket.extend(line_hits)
        elif suffix == '.json':
            json_hits = _scan_json_decoded(rel, text, active_patterns)
            if json_hits:
                target_bucket.extend(json_hits)

    signing_example = (root / 'android' / 'signing.properties.example').is_file()
    gradle_path = root / 'android' / 'app' / 'build.gradle.kts'
    gradle_text = gradle_path.read_text(encoding='utf-8', errors='ignore') if gradle_path.is_file() else ''
    signing_template_ready = (
        signing_example
        and 'HERMES_RELEASE_STORE_FILE' in gradle_text
        and 'HERMES_APP_ID' in gradle_text
    )
    included = set(tracked) - set(files_unreadable)
    missing_installer_files = [rel for rel in INSTALLER_FILES if rel not in included or not (root / rel).is_file()]
    installer_ready = not missing_installer_files

    tracked_secrets_clean = len(forbidden_files) == 0
    runtime_code_clean = len(runtime_findings) == 0
    all_files_readable = len(files_unreadable) == 0
    open_source_gate_ready = (
        tracked_secrets_clean
        and runtime_code_clean
        and all_files_readable
        and signing_template_ready
        and installer_ready
        and len(advisory_findings) == 0
    )

    return {
        'repo_root': str(root),
        'tracked_files_scanned': len(tracked),
        'files_read': files_read,
        'files_unreadable_count': len(files_unreadable),
        'files_unreadable': files_unreadable[:50],
        'tracked_secrets_clean': tracked_secrets_clean,
        'forbidden_files': forbidden_files,
        'runtime_code_clean': runtime_code_clean,
        'runtime_findings': runtime_findings,
        'signing_template_ready': signing_template_ready,
        'installer_ready': installer_ready,
        'missing_installer_files': missing_installer_files,
        'advisory_findings_count': len(advisory_findings),
        'advisory_findings': advisory_findings[:50],
        'open_source_gate_ready': open_source_gate_ready,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='pre-opensource-audit', description='PRD §12.1 Pre-Open-Source Gate scanner')
    parser.add_argument('--repo-root', type=Path, default=PROJECT_ROOT)
    parser.add_argument('--scan-dir', action='store_true', help='Scan directory directly without git ls-files')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--strict', action='store_true', help='Fail if advisory findings also exist')
    args = parser.parse_args(argv)

    report = audit_repository(args.repo_root, scan_dir_only=args.scan_dir)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Pre-Open-Source Audit ({report['tracked_files_scanned']} tracked files):")
        print(f"  tracked_secrets_clean : {report['tracked_secrets_clean']} (forbidden={len(report['forbidden_files'])})")
        print(f"  runtime_code_clean    : {report['runtime_code_clean']} (findings={len(report['runtime_findings'])})")
        print(f"  files_unreadable      : {report.get('files_unreadable_count', 0)}")
        print(f"  signing_template_ready: {report['signing_template_ready']}")
        print(f"  installer_ready       : {report['installer_ready']}")
        print(f"  advisory_findings     : {report['advisory_findings_count']} (legacy tools/docs/tests)")
        print(f"  open_source_gate_ready: {report['open_source_gate_ready']}")
        if report.get('missing_installer_files'):
            print('  INSTALLER MISSING:', ', '.join(report['missing_installer_files']))
        if report.get('files_unreadable'):
            print('  UNREADABLE:', ', '.join(report['files_unreadable'][:10]))
        if report['forbidden_files']:
            print('  FORBIDDEN:', ', '.join(report['forbidden_files'][:10]))
        if report['runtime_findings']:
            for item in report['runtime_findings'][:10]:
                print(f"  RUNTIME: {item['file']}:{item['line']} ({item['rule']})")

        if args.strict:
            for item in report['advisory_findings'][:10]:
                print(f"  ADVISORY: {item['file']}:{item['line']} ({item['rule']})")
            if report['advisory_findings_count'] > 10:
                print('  More advisory findings are available with --json.')

    core_ok = (
        report['tracked_secrets_clean']
        and report['runtime_code_clean']
        and report.get('files_unreadable_count', 0) == 0
        and report['signing_template_ready']
        and report['installer_ready']
    )
    if args.strict:
        return 0 if report['open_source_gate_ready'] else 1
    return 0 if core_ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
