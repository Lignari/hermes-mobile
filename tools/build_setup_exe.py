"""Build standalone single-file Windows GUI installer: artifacts/installer/HermesMobileSetup.exe.

Uses an isolated gitignored venv (artifacts/.build-venv) so bridge/.venv and .private/ stay clean.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUILD_VENV = PROJECT_ROOT / 'artifacts' / '.build-venv'
WORK_DIR = PROJECT_ROOT / 'artifacts' / '.build-work'
DIST_DIR = PROJECT_ROOT / 'artifacts' / 'installer'


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _parse_pinned_requirements(reqs_path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in reqs_path.read_text(encoding='utf-8').splitlines():
        m = re.match(r'^\s*([A-Za-z0-9._-]+)==([A-Za-z0-9._+-]+)', line)
        if m:
            pins[m.group(1).lower()] = m.group(2)
    return pins


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONSTARTUP', None)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def _assert_no_reparse(path: Path) -> None:
    import stat
    raw = str(path)
    if raw.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')) or '..' in path.parts:
        raise ValueError(f'Unsafe path rejected: {path}')
    for cur in (*reversed(path.parents), path):
        try:
            info = cur.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            raise ValueError(f'Symlink/reparse point rejected: {cur}')


def _bundled_setup_modules() -> tuple[Path, ...]:
    # The wizard loads these from the extraction directory before creating the Bridge venv.
    return (
        PROJECT_ROOT / 'tools' / 'hermes_mobile_setup.py',
        PROJECT_ROOT / 'tools' / 'wizard_i18n.py',
        PROJECT_ROOT / 'bridge' / 'src' / 'hermes_mobile_bridge' / 'installation_options.py',
    )


def build_exe() -> Path:
    import secrets
    _assert_no_reparse(BUILD_VENV)
    _assert_no_reparse(WORK_DIR)
    _assert_no_reparse(DIST_DIR)
    env = _clean_env()
    venv_py = BUILD_VENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not venv_py.is_file():
        BUILD_VENV.parent.mkdir(parents=True, exist_ok=True)
        base_py = sys.base_executable if getattr(sys, 'base_executable', None) else sys.executable
        subprocess.run([base_py, '-I', '-B', '-m', 'venv', str(BUILD_VENV)], cwd=str(BUILD_VENV.parent), env=env, check=True)
    _assert_no_reparse(venv_py)

    reqs = PROJECT_ROOT / 'tools' / 'build-requirements.txt'
    _assert_no_reparse(reqs)
    reqs_sha = _sha256(reqs)
    pins = _parse_pinned_requirements(reqs)
    stamp_file = BUILD_VENV / '.reqs-sha256'
    _assert_no_reparse(stamp_file)
    stamp_ok = stamp_file.is_file() and stamp_file.read_text(encoding='utf-8').strip() == reqs_sha
    ver_ok = False
    if stamp_ok and pins:
        check_code = (
            'import importlib.metadata as m, json, sys; '
            'pins = json.loads(sys.argv[1]); '
            'sys.exit(0 if all(m.version(k) == v for k, v in pins.items()) else 1)'
        )
        ver_check = subprocess.run(
            [str(venv_py), '-I', '-B', '-c', check_code, json.dumps(pins)],
            cwd=str(BUILD_VENV),
            env=env,
            capture_output=True,
        )
        ver_ok = ver_check.returncode == 0
    if not ver_ok:
        subprocess.run(
            [
                str(venv_py), '-I', '-B', '-m', 'pip', 'install', '-q',
                '--require-hashes', '--only-binary=:all:', '-r', str(reqs),
            ],
            cwd=str(BUILD_VENV),
            env=env,
            check=True,
        )
        _assert_no_reparse(stamp_file)
        tmp_stamp = BUILD_VENV / f'.reqs-sha256.{secrets.token_hex(4)}.tmp'
        try:
            with tmp_stamp.open('x', encoding='utf-8') as sf:
                sf.write(reqs_sha + '\n')
            os.replace(tmp_stamp, stamp_file)
        except BaseException:
            tmp_stamp.unlink(missing_ok=True)
            raise

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse(DIST_DIR)
    if WORK_DIR.exists():
        _assert_no_reparse(WORK_DIR)
        shutil.rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse(WORK_DIR)

    # Fail fast on syntax errors before the (slow) packaging step.
    import py_compile
    wizard = PROJECT_ROOT / 'tools' / 'hermes_mobile_wizard.py'
    modules = _bundled_setup_modules()
    for src in (wizard, *modules):
        _assert_no_reparse(src)
        py_compile.compile(str(src), doraise=True, cfile=str(WORK_DIR / (src.name + 'c')))

    sep = ';' if os.name == 'nt' else ':'
    cmd = [
        str(venv_py), '-I', '-B', '-m', 'PyInstaller',
        '--onefile',
        '--windowed',
        '--noconfirm',
        '--clean',
        '--name', 'HermesMobileSetup',
        '--hidden-import', 'segno',
        '--distpath', str(DIST_DIR),
        '--workpath', str(WORK_DIR / 'work'),
        '--specpath', str(WORK_DIR / 'spec'),
    ]
    for src in modules:
        cmd.extend(['--add-data', f'{src}{sep}.'])
    cmd.append(str(wizard))
    subprocess.run(cmd, cwd=str(WORK_DIR), env=env, check=True)

    out_exe = DIST_DIR / ('HermesMobileSetup.exe' if os.name == 'nt' else 'HermesMobileSetup')
    if not out_exe.is_file():
        raise FileNotFoundError(f'Build finished without output binary: {out_exe}')
    size_mb = out_exe.stat().st_size / (1024 * 1024)
    print(f'Built: {out_exe} ({size_mb:.2f} MiB, sha256={_sha256(out_exe)})')
    return out_exe


if __name__ == '__main__':
    build_exe()
