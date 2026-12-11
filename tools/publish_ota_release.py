"""Verify a signed Hermes Mobile APK and publish it atomically to .private/ota/.

Usage:
    python tools/publish_ota_release.py <apk_path> [--notes "Opis zmian"]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BRIDGE_SRC = REPO / 'bridge' / 'src'
if str(BRIDGE_SRC) not in sys.path:
    sys.path.insert(0, str(BRIDGE_SRC))

from hermes_mobile_bridge.app_updates import (  # noqa: E402
    MAX_APK_BYTES,
    SAFE_APK_NAME,
    SAFE_PACKAGE_ID,
    AppUpdateStore,
    resolve_expected_package_id,
    resolve_expected_signer,
    safe_unlink_verified_apk,
)

from hermes_mobile_bridge.installation_options import resolve_ota_directory  # noqa: E402

DEFAULT_OTA_DIR = REPO / '.private' / 'ota'
DEFAULT_SDK = Path(
    os.environ.get('ANDROID_HOME')
    or os.environ.get('ANDROID_SDK_ROOT')
    or (Path.home() / 'AppData' / 'Local' / 'Android' / 'Sdk')
)
DEFAULT_JAVA = Path('C:/Program Files/Android/Android Studio/jbr/bin/java.exe')


def _is_unc_or_device(raw: Path | str) -> bool:
    s = str(raw)
    return s.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\'))


def _is_reparse_or_link(path: Path) -> bool:
    if _is_unc_or_device(path):
        return True
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _assert_no_reparse_chain(path: Path) -> None:
    if _is_unc_or_device(path):
        raise ValueError(f'UNC or device path rejected: {path}')
    p = Path(path)
    if '..' in p.parts:
        raise ValueError(f'Path traversal rejected: {path}')
    for cur in (*reversed(p.parents), p):
        if _is_reparse_or_link(cur):
            raise ValueError(f'Symlink/reparse point rejected: {cur}')


def _safe_java_exe(java: Path | str | None) -> str:
    if java is not None:
        cand = Path(java)
        _assert_no_reparse_chain(cand)
        if cand.is_file():
            return str(cand)
        raise ValueError(f'Java executable not found: {cand}')
    candidates: list[Path] = []
    java_home = os.environ.get('JAVA_HOME', '').strip()
    if java_home:
        candidates.append(Path(java_home) / 'bin' / ('java.exe' if os.name == 'nt' else 'java'))
    candidates.append(DEFAULT_JAVA)
    for cand in candidates:
        if not _is_reparse_or_link(cand) and cand.is_file():
            return str(cand)
    try:
        cwd_norm = os.path.normcase(str(Path.cwd().resolve()))
    except OSError:
        cwd_norm = ''
    exe_name = 'java.exe' if os.name == 'nt' else 'java'
    for raw_dir in os.environ.get('PATH', '').split(os.pathsep):
        raw_dir = raw_dir.strip().strip('"')
        if not raw_dir or raw_dir == '.':
            continue
        d = Path(raw_dir)
        if not d.is_absolute() or any(part.lower() == 'windowsapps' for part in d.parts):
            continue
        if _is_reparse_or_link(d) or not d.is_dir():
            continue
        try:
            if cwd_norm and os.path.normcase(str(d.resolve())) == cwd_norm:
                continue
        except OSError:
            continue
        cand = d / exe_name
        if not _is_reparse_or_link(cand) and cand.is_file():
            return str(cand)
    raise ValueError('Java executable not found')


def _latest_build_tools(sdk: Path) -> Path:
    _assert_no_reparse_chain(sdk)
    bt_dir = sdk / 'build-tools'
    _assert_no_reparse_chain(bt_dir)
    candidates = sorted(
        bt_dir.glob('*'),
        key=lambda p: tuple(int(x) for x in p.name.split('.'))
        if all(x.isdigit() for x in p.name.split('.'))
        else (),
    )
    if not candidates:
        raise ValueError(f'Android SDK build-tools not found under {sdk}')
    chosen = candidates[-1]
    _assert_no_reparse_chain(chosen)
    return chosen


def verify_and_extract(
    apk_path: Path,
    *,
    sdk: Path = DEFAULT_SDK,
    java: Path | str | None = None,
    expected_package: str | None = None,
    expected_signer: str | None = None,
    ota_dir: Path = DEFAULT_OTA_DIR,
) -> dict:
    resolved_package = (
        expected_package
        if expected_package is not None
        else resolve_expected_package_id(ota_dir)
    ).strip()
    if not SAFE_PACKAGE_ID.fullmatch(resolved_package):
        raise ValueError(f'Invalid expected OTA package_id: {resolved_package!r}')
    expected_package = resolved_package
    resolved_signer = (expected_signer or resolve_expected_signer(ota_dir)).strip().lower()
    if not resolved_signer:
        raise ValueError('Missing expected OTA signer SHA-256 (set HERMES_OTA_SIGNER_SHA256 or .private/ota-signer.sha256)')
    expected_signer = resolved_signer
    raw_apk = Path(apk_path)
    _assert_no_reparse_chain(raw_apk)
    apk = raw_apk.resolve()
    if not apk.is_file():
        raise FileNotFoundError(f'APK not found: {apk}')
    st = apk.stat()
    if st.st_size <= 0 or st.st_size > MAX_APK_BYTES:
        raise ValueError(f'APK size out of bounds: {st.st_size} bytes')

    java_bin = _safe_java_exe(java)

    tools = _latest_build_tools(Path(sdk))
    suffix = '.exe' if os.name == 'nt' else ''
    apksigner = tools / 'lib' / 'apksigner.jar'
    aapt2 = tools / ('aapt2' + suffix)
    zipalign = tools / ('zipalign' + suffix)
    for req in (apksigner, aapt2, zipalign):
        if not req.is_file() or _is_reparse_or_link(req):
            raise ValueError(f'Missing Android SDK tool: {req}')

    sig = subprocess.run(
        [java_bin, '-jar', str(apksigner), 'verify', '--verbose', '--print-certs', '--min-sdk-version', '24', '--Werr', str(apk)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if sig.returncode != 0:
        raise ValueError(f'apksigner verification failed: {sig.stderr or sig.stdout}')
    if not re.search(r'^Verified using v[23] scheme \(APK Signature Scheme v[23]\): true\s*$', sig.stdout, re.M):
        raise ValueError('APK must be verified using APK Signature Scheme v2 or v3')
    certs = re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]{64})\s*$', sig.stdout, re.M)
    if len(certs) != 1 or certs[0].lower() != expected_signer.lower():
        raise ValueError(f'APK signer mismatch: got {certs}, expected [{expected_signer}]')

    badging = subprocess.run(
        [str(aapt2), 'dump', 'badging', str(apk)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if badging.returncode != 0:
        raise ValueError(f'aapt2 dump badging failed: {badging.stderr or badging.stdout}')
    match = re.search(r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'", badging.stdout, re.M)
    if not match:
        raise ValueError('Failed to parse package/versionCode/versionName from APK')
    package_id, version_code_str, version_name = match.group(1), match.group(2), match.group(3)
    if package_id != expected_package:
        raise ValueError(f'Unexpected package_id: {package_id} != {expected_package}')
    if re.search(r'^application-debuggable(?:\s|$)', badging.stdout, re.M):
        raise ValueError('Refusing to publish debuggable APK')

    align = subprocess.run(
        [str(zipalign), '-c', '-P', '16', '4', str(apk)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if align.returncode != 0:
        raise ValueError(f'zipalign 16 KB check failed: {align.stderr or align.stdout}')

    h = hashlib.sha256()
    total = 0
    with apk.open('rb') as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_APK_BYTES:
                raise ValueError(f'APK exceeds MAX_APK_BYTES ({MAX_APK_BYTES})')
            h.update(chunk)
    return {
        'package_id': package_id,
        'version_code': int(version_code_str),
        'version_name': version_name,
        'apk_size': total,
        'apk_sha256': h.hexdigest(),
        'signer_sha256': certs[0].lower(),
    }


def write_release(
    apk_path: Path,
    meta: dict,
    *,
    ota_dir: Path = DEFAULT_OTA_DIR,
    notes: str = '',
    allow_downgrade: bool = False,
) -> Path:
    from hermes_mobile_bridge.app_updates import (
        inspect_ota_manifest_state,
        managed_apk_filename,
        ota_publish_lock,
    )

    raw_src = Path(apk_path)
    raw_dest_dir = Path(ota_dir)
    _assert_no_reparse_chain(raw_src)
    _assert_no_reparse_chain(raw_dest_dir)
    src = raw_src.resolve()

    apk_filename = managed_apk_filename(str(meta['version_name']), int(meta['version_code']), str(meta['apk_sha256']))

    manifest = {
        'schema_version': 1,
        'package_id': meta['package_id'],
        'version_code': int(meta['version_code']),
        'version_name': str(meta['version_name']),
        'apk_filename': apk_filename,
        'apk_sha256': str(meta['apk_sha256']).lower(),
        'apk_size': int(meta['apk_size']),
        'signer_sha256': str(meta['signer_sha256']).lower(),
        'release_notes': notes.strip(),
        'published_at': datetime.now(UTC).isoformat().replace('+00:00', 'Z'),
    }

    raw_dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest_dir = raw_dest_dir.resolve()
    staging_dir = resolved_dest_dir / f'.staging-{secrets.token_hex(6)}'
    staging_dir.mkdir(parents=True, exist_ok=False)
    try:
        staged_apk = staging_dir / apk_filename
        h = hashlib.sha256()
        total = 0
        if src.parent.parent == resolved_dest_dir and src.parent.name.startswith('.verify-'):
            with src.open('rb') as in_f:
                while True:
                    chunk = in_f.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_APK_BYTES:
                        raise ValueError(f'APK exceeds MAX_APK_BYTES ({MAX_APK_BYTES}) during staging')
                    h.update(chunk)
            if total != manifest['apk_size'] or h.hexdigest() != manifest['apk_sha256']:
                raise ValueError('APK changed between verification and staging')
            os.replace(src, staged_apk)
        else:
            with src.open('rb') as in_f, staged_apk.open('xb') as out_f:
                while True:
                    chunk = in_f.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_APK_BYTES:
                        raise ValueError(f'APK exceeds MAX_APK_BYTES ({MAX_APK_BYTES}) during staging')
                    h.update(chunk)
                    out_f.write(chunk)
                out_f.flush()
                os.fsync(out_f.fileno())
            if total != manifest['apk_size'] or h.hexdigest() != manifest['apk_sha256']:
                raise ValueError('APK changed between verification and staging')

        staged_manifest = staging_dir / 'manifest.json'
        with staged_manifest.open('x', encoding='utf-8') as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())

        # Offline self-verification in isolated staging dir before taking the shared publish lock.
        store = AppUpdateStore(
            staging_dir,
            expected_package_id=manifest['package_id'],
            expected_signer_sha256=manifest['signer_sha256'],
            github_repo='',
            check_github_updates=False,
        )
        verified = store.latest()
        if verified.get('available') is not True:
            raise ValueError(f'Published OTA release failed self-verification: {verified}')
        verified_rel, verified_bytes = store.read_apk()
        if (
            verified_rel.get('apk_sha256') != manifest['apk_sha256']
            or len(verified_bytes) != manifest['apk_size']
        ):
            raise ValueError('Staged OTA APK payload mismatch during self-verification')

        with ota_publish_lock(raw_dest_dir) as dest_dir:
            prev_apk_name: str | None = None
            prev_apk_sha: str | None = None
            manifest_path = dest_dir / 'manifest.json'
            cur_state, cur_vc, cur_sha, cur_fname = inspect_ota_manifest_state(dest_dir)
            if not allow_downgrade:
                if cur_state == 'error':
                    raise ValueError('Existing OTA manifest is unreadable; pass --allow-downgrade to overwrite explicitly')
                if cur_state == 'valid' and cur_vc is not None:
                    if cur_vc > manifest['version_code']:
                        raise ValueError(
                            f'Refusing OTA downgrade from versionCode {cur_vc} to {manifest["version_code"]} '
                            '(pass --allow-downgrade to override)'
                        )
                    if cur_vc == manifest['version_code'] and cur_sha != manifest['apk_sha256']:
                        raise ValueError(
                            f'Refusing to overwrite existing OTA release with same versionCode {cur_vc} '
                            'and different SHA-256 (pass --allow-downgrade to override)'
                        )
            if (
                cur_state == 'valid'
                and isinstance(cur_fname, str)
                and SAFE_APK_NAME.fullmatch(cur_fname)
                and isinstance(cur_sha, str)
                and os.path.normcase(cur_fname) != os.path.normcase(apk_filename)
            ):
                prev_apk_name = cur_fname
                prev_apk_sha = cur_sha

            apk_dest = dest_dir / apk_filename
            prev_backup: Path | None = None
            if apk_dest.is_file() and not _is_reparse_or_link(apk_dest):
                prev_backup = staging_dir / '.prev.apk'
                shutil.copy2(apk_dest, prev_backup)
            os.replace(staged_apk, apk_dest)
            try:
                os.replace(staged_manifest, manifest_path)
            except BaseException:
                if prev_backup is not None and prev_backup.is_file():
                    try:
                        os.replace(prev_backup, apk_dest)
                    except OSError:
                        pass
                raise

            # Remove ONLY the previous managed APK named in the previous manifest when its bytes match cur_sha.
            if prev_apk_name and prev_apk_sha:
                safe_unlink_verified_apk(dest_dir, prev_apk_name, prev_apk_sha, keep_path=apk_dest)
            return manifest_path
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk', type=Path, help='Path to signed APK')
    parser.add_argument('--notes', default='', help='Short release notes shown on the phone')
    parser.add_argument('--ota-dir', type=Path, help='Destination (default: HERMES_OTA_DIR or .private/ota)')
    parser.add_argument('--android-sdk', type=Path, default=DEFAULT_SDK)
    parser.add_argument('--java', type=Path, default=None)
    parser.add_argument('--expected-package', default=None)
    parser.add_argument('--expected-signer', default=None)
    parser.add_argument('--allow-downgrade', action='store_true', help='Explicitly permit replacing a newer or corrupt OTA manifest')
    args = parser.parse_args(argv)

    # Stage ONE bounded copy before verification so apksigner, aapt2, zipalign, SHA-256, and write_release
    # all operate on the exact same immutable bytes (eliminates TOCTOU between verification and staging).
    raw_src = Path(args.apk)
    raw_ota = args.ota_dir if args.ota_dir is not None else resolve_ota_directory(REPO)
    _assert_no_reparse_chain(raw_src)
    _assert_no_reparse_chain(raw_ota)
    ota_resolved = raw_ota.resolve()
    ota_resolved.mkdir(parents=True, exist_ok=True)
    verify_stage = ota_resolved / f'.verify-{secrets.token_hex(6)}'
    verify_stage.mkdir(parents=True, exist_ok=False)
    try:
        staged_input = verify_stage / 'candidate.apk'
        total = 0
        with raw_src.resolve().open('rb') as in_f, staged_input.open('xb') as out_f:
            while True:
                chunk = in_f.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_APK_BYTES:
                    raise ValueError(f'APK exceeds MAX_APK_BYTES ({MAX_APK_BYTES})')
                out_f.write(chunk)
            out_f.flush()
            os.fsync(out_f.fileno())
        meta = verify_and_extract(
            staged_input,
            sdk=args.android_sdk,
            java=args.java,
            expected_package=args.expected_package,
            expected_signer=args.expected_signer,
            ota_dir=ota_resolved,
        )
        manifest_path = write_release(
            staged_input,
            meta,
            ota_dir=ota_resolved,
            notes=args.notes,
            allow_downgrade=args.allow_downgrade,
        )
    finally:
        shutil.rmtree(verify_stage, ignore_errors=True)
    print(f"PUBLISHED OTA RELEASE: {meta['version_name']} (versionCode={meta['version_code']})")
    print(f"  package={meta['package_id']}")
    print(f"  apk_sha256={meta['apk_sha256']}")
    print(f"  bytes={meta['apk_size']}")
    print(f"  manifest={manifest_path}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
