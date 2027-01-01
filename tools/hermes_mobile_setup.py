"""One-command PC installer, configuration wizard, diagnostics, pairing helper, and reversible rollback CLI.

Pure Python stdlib. Never modifies state.db, .env, or auth.json, and never kills/restarts Hermes.exe.
All file writes require explicit --apply and create SHA-256 verified backups for rollback.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_TARGET_NAMES = frozenset({'state.db', 'state.db-wal', 'state.db-shm', '.env', 'auth.json'})
_NO_WINDOW_KW = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW') else {}
DEFAULT_CHANNEL_GATES = {
    'appearance': True,
    'branch': False,
    'cancel': True,
    'clarify': True,
    'documents': True,
    'export': False,
    'history': True,
    'inventory': True,
    'layout': True,
    'metadata': True,
    'presentation': True,
    'projects': True,
    'workspace': False,
}
SDK_CONFIG_PREFIX = 'globalThis.__HERMES_MOBILE_SDK_CONFIG__ ='


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _is_unc_or_device(raw: Path | str) -> bool:
    s = str(raw)
    return s.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\'))


def _is_reparse_or_link(path: Path) -> bool:
    if _is_unc_or_device(path):
        return True
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def validate_safe_directory(raw: Path | str, *, must_exist: bool = False) -> Path:
    if _is_unc_or_device(raw):
        raise ValueError(f'UNC or device path rejected: {raw}')
    p = Path(raw)
    if '..' in p.parts:
        raise ValueError(f'Path traversal rejected: {raw}')
    if not p.is_absolute():
        raise ValueError(f'Absolute path required: {raw}')
    if p.anchor.startswith('\\\\') or p == Path(p.anchor):
        raise ValueError(f'Refused filesystem root or UNC path: {raw}')
    for cur in (*reversed(p.parents), p):
        if _is_reparse_or_link(cur):
            raise ValueError(f'Symlink/reparse point rejected: {cur}')
    if must_exist and not p.is_dir():
        raise FileNotFoundError(f'Directory does not exist: {p}')
    return p


def _resolve_plugin_source(project_root: Path) -> Path | None:
    for rel in (('desktop', 'plugin.js'), ('desktop-plugin', 'plugin.js')):
        candidate = project_root.joinpath(*rel)
        if _is_reparse_or_link(candidate):
            continue
        if candidate.is_file():
            return candidate
    return None


def _has_reparse_between(base: Path, target: Path) -> bool:
    cur = base
    try:
        rel_parts = target.relative_to(base).parts
    except ValueError:
        return True
    if _is_reparse_or_link(cur):
        return True
    for part in rel_parts:
        cur = cur / part
        if _is_reparse_or_link(cur):
            return True
    return False


def _load_installation_options():
    # setup.ps1 uses Python -I before the venv exists. Keep imports independent of cwd
    # and never load code from the project selected in the frozen wizard.
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base = Path(sys._MEIPASS)
        path = base / 'installation_options.py'
    else:
        base = PROJECT_ROOT
        path = base / 'bridge' / 'src' / 'hermes_mobile_bridge' / 'installation_options.py'
    if _has_reparse_between(base, path) or not path.is_file():
        raise FileNotFoundError('Brak prawidłowego modułu installation_options.py w instalatorze.')
    spec = importlib.util.spec_from_file_location('hermes_installation_options', path)
    if spec is None or spec.loader is None:
        raise ImportError('Nie można wczytać modułu installation_options.py.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_installation_options = _load_installation_options()
resolve_ota_directory = _installation_options.resolve_ota_directory
normalize_github_repo = _installation_options.normalize_github_repo


def _load_wizard_i18n():
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base = Path(sys._MEIPASS)
        path = base / 'wizard_i18n.py'
    else:
        base = Path(__file__).resolve().parent
        path = base / 'wizard_i18n.py'
    if _has_reparse_between(base, path) or not path.is_file():
        raise FileNotFoundError('Missing valid wizard_i18n.py module in installer.')
    existing = sys.modules.get('hermes_wizard_i18n')
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location('hermes_wizard_i18n', path)
    if spec is None or spec.loader is None:
        raise ImportError('Could not load wizard_i18n.py module.')
    module = importlib.util.module_from_spec(spec)
    sys.modules['hermes_wizard_i18n'] = module
    spec.loader.exec_module(module)
    return module


_i18n = _load_wizard_i18n()
SUPPORTED_LANGUAGES = _i18n.SUPPORTED_LANGUAGES
set_language = _i18n.set_language
get_language = _i18n.get_language
_tr = _i18n.tr


def _resolve_bridge_python(project_root: Path) -> Path | None:
    for rel in (('bridge', '.venv', 'Scripts', 'python.exe'), ('bridge', '.venv', 'bin', 'python')):
        candidate = project_root.joinpath(*rel)
        if _has_reparse_between(project_root, candidate):
            continue
        if candidate.is_file():
            return candidate
    return None


class AmbiguousHermesHomeError(ValueError):
    """Raised when live Hermes discovery finds multiple installations or a truncated scan."""


def _has_reparse_in_chain_path(path_obj: Path) -> bool:
    for p in (*reversed(path_obj.parents), path_obj):
        if p == Path(p.anchor):
            continue
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400):
            return True
    return False


def _validate_local_hermes_home_path(raw: str | Path, *, must_exist: bool = False) -> Path:
    s = str(raw).strip()
    if (
        not s
        or len(s) > 4096
        or any(ord(c) < 32 or ord(c) == 127 for c in s)
        or s.startswith('~')
        or s.replace('/', '\\').startswith(('\\\\', '\\\\?\\', '\\\\.\\'))
    ):
        raise ValueError('Nieprawidłowa lub niebezpieczna ścieżka HERMES_HOME')
    raw_path = Path(s)
    if (
        raw_path.anchor.replace('/', '\\').startswith('\\\\')
        or '..' in raw_path.parts
        or not raw_path.is_absolute()
        or raw_path == Path(raw_path.anchor)
    ):
        raise ValueError('Nieprawidłowa lub niebezpieczna ścieżka HERMES_HOME')
    if os.name == 'nt' and not (
        len(raw_path.drive) == 2 and raw_path.drive[1] == ':' and raw_path.drive[0].isalpha()
    ):
        raise ValueError('Nieprawidłowa lub niebezpieczna ścieżka HERMES_HOME')
    if _has_reparse_in_chain_path(raw_path):
        raise ValueError('Ścieżka HERMES_HOME zawiera symlink lub punkt ponownej analizy (reparse point)')
    resolved = raw_path.resolve(strict=False)
    res_str = str(resolved)
    if (
        res_str.replace('/', '\\').startswith(('\\\\', '\\\\?\\', '\\\\.\\'))
        or resolved.anchor.replace('/', '\\').startswith('\\\\')
        or '..' in resolved.parts
        or not resolved.is_absolute()
        or resolved == Path(resolved.anchor)
        or _has_reparse_in_chain_path(resolved)
    ):
        raise ValueError('Nieprawidłowa lub niebezpieczna ścieżka HERMES_HOME')
    if os.name == 'nt' and not (
        len(resolved.drive) == 2 and resolved.drive[1] == ':' and resolved.drive[0].isalpha()
    ):
        raise ValueError('Nieprawidłowa lub niebezpieczna ścieżka HERMES_HOME')
    if must_exist and not resolved.is_dir():
        raise ValueError('Katalog HERMES_HOME nie istnieje')
    return resolved


def _discover_live_windows_hermes_home(timeout: float = 1.0) -> Path | None:
    """Pure-stdlib read-only discovery of a running same-user Hermes 1.0 gateway on Windows."""
    if os.name != 'nt':
        return None
    import ctypes
    import ctypes.wintypes as wt
    import time as _time

    pipe_re = re.compile(r'^hermes-gateway-([0-9a-f]{16})$', re.IGNORECASE)
    try:
        entries = os.listdir(r'\\.\pipe')
    except OSError:
        return None

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_FLAG_OVERLAPPED = 0x40000000
    SECURITY_SQOS_PRESENT = 0x00100000
    SECURITY_IDENTIFICATION = 0x00010000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_IO_PENDING = 997
    WAIT_OBJECT_0 = 0
    SE_KERNEL_OBJECT = 6
    OWNER_SECURITY_INFORMATION = 0x00000001
    TOKEN_QUERY = 0x0008
    TokenUser = 1

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ('Internal', ctypes.c_size_t),
            ('InternalHigh', ctypes.c_size_t),
            ('Offset', wt.DWORD),
            ('OffsetHigh', wt.DWORD),
            ('hEvent', wt.HANDLE),
        ]

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateEventW.restype = wt.HANDLE
    kernel32.ResetEvent.argtypes = [wt.HANDLE]
    kernel32.ResetEvent.restype = wt.BOOL
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(_OVERLAPPED)]
    kernel32.WriteFile.restype = wt.BOOL
    kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(_OVERLAPPED)]
    kernel32.ReadFile.restype = wt.BOOL
    kernel32.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OVERLAPPED), ctypes.POINTER(wt.DWORD), wt.BOOL]
    kernel32.GetOverlappedResult.restype = wt.BOOL
    kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(_OVERLAPPED)]
    kernel32.CancelIoEx.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    advapi32.GetSecurityInfo.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = wt.DWORD
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    advapi32.GetTokenInformation.restype = wt.BOOL
    advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    advapi32.EqualSid.restype = wt.BOOL

    def _same_owner(handle: int) -> bool:
        owner_sid = ctypes.c_void_p()
        sd = ctypes.c_void_p()
        if advapi32.GetSecurityInfo(
            ctypes.c_void_p(handle), SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION,
            ctypes.byref(owner_sid), None, None, None, ctypes.byref(sd),
        ) != 0:
            return False
        token = wt.HANDLE()
        try:
            if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
                return False
            needed = wt.DWORD(0)
            advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(needed))
            if not (0 < needed.value <= 65536):
                return False
            buf = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(token, TokenUser, buf, needed.value, ctypes.byref(needed)):
                return False
            user_sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p)).contents
            return bool(owner_sid.value and user_sid and advapi32.EqualSid(owner_sid, user_sid))
        finally:
            if token.value:
                kernel32.CloseHandle(token)
            if sd.value:
                kernel32.LocalFree(sd)

    def _is_loopback_origin(raw_origin: str) -> bool:
        from urllib.parse import urlsplit
        try:
            u = urlsplit(raw_origin)
        except ValueError:
            return False
        return (
            u.scheme == 'http'
            and u.hostname in ('127.0.0.1', 'localhost', '::1')
            and u.port is not None
            and 1 <= u.port <= 65535
            and u.path in ('', '/')
            and not u.query
            and not u.fragment
            and not u.username
            and not u.password
        )

    req_bytes = b'{"protocol": 1, "verb": "identify", "id": 1}\n'
    flags = FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
    probed = 0
    scanned = 0
    overall_deadline = _time.monotonic() + max(2.0, float(timeout) * 3.0)
    discovered: list[Path] = []
    seen_homes: set[str] = set()
    truncated = False
    matching_pipes = [n for n in sorted(entries) if pipe_re.match(n)]
    for idx, name in enumerate(matching_pipes):
        if _time.monotonic() > overall_deadline or scanned >= 128 or probed >= 16:
            if idx < len(matching_pipes):
                truncated = True
            break
        match = pipe_re.match(name)
        if not match:
            continue
        scanned += 1
        pipe_hex = match.group(1).lower()
        pipe_path = rf'\\.\pipe\{name}'
        handle = kernel32.CreateFileW(pipe_path, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, flags, None)
        if handle == INVALID_HANDLE_VALUE or handle is None:
            continue
        event = kernel32.CreateEventW(None, True, False, None)
        if not event:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            continue
        try:
            if not _same_owner(handle):
                continue
            probed += 1
            deadline = min(overall_deadline, _time.monotonic() + max(0.3, float(timeout)))
            kernel32.ResetEvent(event)
            ov_w = _OVERLAPPED(hEvent=event)
            written = wt.DWORD(0)
            ok = kernel32.WriteFile(ctypes.c_void_p(handle), req_bytes, len(req_bytes), ctypes.byref(written), ctypes.byref(ov_w))
            if not ok:
                if ctypes.get_last_error() != ERROR_IO_PENDING:
                    continue
                rem_s = deadline - _time.monotonic()
                if rem_s <= 0:
                    kernel32.CancelIoEx(ctypes.c_void_p(handle), ctypes.byref(ov_w))
                    kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_w), ctypes.byref(written), True)
                    continue
                rem_ms = max(1, int(rem_s * 1000))
                if kernel32.WaitForSingleObject(event, rem_ms) != WAIT_OBJECT_0:
                    kernel32.CancelIoEx(ctypes.c_void_p(handle), ctypes.byref(ov_w))
                    kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_w), ctypes.byref(written), True)
                    continue
                if not kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_w), ctypes.byref(written), False):
                    continue
            if written.value != len(req_bytes):
                continue
            chunks = bytearray()
            buf = ctypes.create_string_buffer(4096)
            while len(chunks) < 65536:
                rem_s = deadline - _time.monotonic()
                if rem_s <= 0:
                    break
                kernel32.ResetEvent(event)
                ov_r = _OVERLAPPED(hEvent=event)
                got = wt.DWORD(0)
                ok_r = kernel32.ReadFile(ctypes.c_void_p(handle), buf, 4096, ctypes.byref(got), ctypes.byref(ov_r))
                if not ok_r:
                    if ctypes.get_last_error() != ERROR_IO_PENDING:
                        break
                    rem_s = deadline - _time.monotonic()
                    if rem_s <= 0:
                        kernel32.CancelIoEx(ctypes.c_void_p(handle), ctypes.byref(ov_r))
                        kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_r), ctypes.byref(got), True)
                        break
                    rem_ms = max(1, int(rem_s * 1000))
                    if kernel32.WaitForSingleObject(event, rem_ms) != WAIT_OBJECT_0:
                        kernel32.CancelIoEx(ctypes.c_void_p(handle), ctypes.byref(ov_r))
                        kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_r), ctypes.byref(got), True)
                        break
                    if not kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov_r), ctypes.byref(got), False):
                        break
                if got.value == 0:
                    break
                chunks.extend(buf.raw[:got.value])
                if b'\n' in chunks:
                    break
            if b'\n' not in chunks or len(chunks) > 65536:
                continue
            line = bytes(chunks).split(b'\n', 1)[0]
            parsed = json.loads(line.decode('utf-8'))
            if (
                not isinstance(parsed, dict)
                or parsed.get('ok') is not True
                or type(parsed.get('protocol')) is not int
                or parsed.get('protocol') != 1
            ):
                continue
            result = parsed.get('result')
            if not isinstance(result, dict):
                continue
            if (
                type(result.get('runtime_protocol')) is not int
                or result.get('runtime_protocol') != 1
                or result.get('state') != 'ready'
            ):
                continue
            inst_id = result.get('instance_id')
            epoch = result.get('authority_epoch')
            if (
                not isinstance(inst_id, str)
                or not inst_id
                or len(inst_id) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in inst_id)
                or type(epoch) is not int
                or epoch < 0
            ):
                continue
            raw_origin = result.get('api_origin')
            if not isinstance(raw_origin, str) or not _is_loopback_origin(raw_origin):
                continue
            raw_home = result.get('hermes_home')
            if not isinstance(raw_home, str):
                continue
            try:
                cand = _validate_local_hermes_home_path(raw_home, must_exist=True)
            except ValueError:
                continue
            cand_str = str(cand)
            digest = hashlib.sha256(os.path.normcase(cand_str).encode('utf-8')).hexdigest()[:16]
            if digest == pipe_hex:
                norm_k = os.path.normcase(cand_str)
                if norm_k not in seen_homes:
                    seen_homes.add(norm_k)
                    discovered.append(cand)
        except Exception:
            continue
        finally:
            kernel32.CloseHandle(event)
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    if len(discovered) > 1 or truncated:
        raise AmbiguousHermesHomeError(
            'Wykryto wiele lub niejednoznaczne instalacje Hermes — podaj jawnie --hermes-home lub HERMES_HOME'
        )
    return discovered[0] if len(discovered) == 1 else None


def detect_default_hermes_dir(*, strict: bool = False) -> Path | None:
    env_home = os.environ.get('HERMES_HOME', '').strip()
    if env_home:
        try:
            return _validate_local_hermes_home_path(env_home, must_exist=True)
        except ValueError:
            if strict:
                raise
            return None
    try:
        live = _discover_live_windows_hermes_home()
    except AmbiguousHermesHomeError:
        if strict:
            raise
        return None
    if live is not None:
        return live
    candidates: list[Path] = []
    local_app = os.environ.get('LOCALAPPDATA', '').strip()
    if local_app:
        candidates.append(Path(local_app) / 'hermes')
        candidates.append(Path(local_app) / 'Hermes')
    candidates.append(Path.home() / '.hermes')
    for candidate in candidates:
        try:
            return _validate_local_hermes_home_path(candidate, must_exist=True)
        except ValueError:
            continue
    return None


def default_plugin_install_dir(hermes_dir: Path | None = None) -> Path | None:
    base = hermes_dir or detect_default_hermes_dir()
    if base is None:
        return None
    return base / 'desktop-plugins' / 'hermes-mobile-bridge'


def _is_hermes_running() -> bool:
    if os.name != 'nt':
        return False
    try:
        out = subprocess.check_output(
            [_system32_exe('tasklist.exe'), '/FI', 'IMAGENAME eq Hermes.exe', '/FO', 'CSV', '/NH'],
            stderr=subprocess.DEVNULL,
            timeout=4,
            **_NO_WINDOW_KW,
        ).decode('cp852', errors='replace')
        return 'Hermes.exe' in out
    except Exception:
        # Fail-closed: if process inspection fails, refuse to modify Hermes files.
        return True


_TS_HOSTNAME_RE = re.compile(r'^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net$')
_BROAD_WINDOWS_SIDS = frozenset({'S-1-1-0', 'S-1-5-11', 'S-1-5-32-545'})
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
ALLOWED_ROLLBACK_FILENAMES = frozenset({
    'plugin.js',
    'hermes-mobile.setup.json',
})


def _tailscale_canonical_paths() -> tuple[Path, ...]:
    if os.name != 'nt':
        return (Path('/usr/bin/tailscale'), Path('/usr/local/bin/tailscale'))
    pf = os.environ.get('ProgramFiles') or r'C:\Program Files'
    pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
    return (Path(pf) / 'Tailscale' / 'tailscale.exe', Path(pf86) / 'Tailscale' / 'tailscale.exe')


def _safe_which_exe(names: tuple[str, ...], canonical_paths: tuple[Path, ...] = ()) -> str | None:
    return next(_safe_exe_candidates(names, canonical_paths), None)


def _safe_exe_candidates(names: tuple[str, ...], canonical_paths: tuple[Path, ...] = ()):
    """Yield local executable candidates in order, excluding CWD and WindowsApps stubs."""
    for cand in canonical_paths:
        if _is_reparse_or_link(cand):
            continue
        if cand.is_file():
            yield str(cand)
    try:
        cwd_norm = os.path.normcase(str(Path.cwd().resolve()))
    except OSError:
        cwd_norm = ''
    for raw_dir in os.environ.get('PATH', '').split(os.pathsep):
        raw_dir = raw_dir.strip().strip('"')
        if not raw_dir or raw_dir == '.':
            continue
        d = Path(raw_dir)
        if not d.is_absolute():
            continue
        if any(part.lower() == 'windowsapps' for part in d.parts):
            continue
        try:
            if _is_reparse_or_link(d) or not d.is_dir():
                continue
            if cwd_norm and os.path.normcase(str(d.resolve())) == cwd_norm:
                continue
        except OSError:
            continue
        for name in names:
            if os.name == 'nt' and not name.lower().endswith('.exe'):
                continue
            cand = d / name
            try:
                if _is_reparse_or_link(cand):
                    continue
                if cand.is_file():
                    yield str(cand)
            except OSError:
                continue


def _is_tailscale_host_or_ip(host: str) -> bool:
    h = host.strip().lower().rstrip('.')
    if _TS_HOSTNAME_RE.fullmatch(h):
        return True
    try:
        ip_obj = ipaddress.ip_address(h)
        return ip_obj.version == 4 and ip_obj in ipaddress.ip_network('100.64.0.0/10')
    except ValueError:
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _system32_exe(name: str) -> str:
    sys_root = os.environ.get('SYSTEMROOT') or r'C:\Windows'
    return str(Path(sys_root) / 'System32' / name)


def _current_user_sid_windows() -> str | None:
    if os.name != 'nt':
        return None
    import ctypes
    import ctypes.wintypes as wt
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wt.HANDLE
    advapi.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi.OpenProcessToken.restype = wt.BOOL
    advapi.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    advapi.GetTokenInformation.restype = wt.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.ConvertSidToStringSidW.restype = wt.BOOL
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    token = wt.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        return None
    try:
        needed = wt.DWORD(0)
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not needed.value:
            return None
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buf, needed.value, ctypes.byref(needed)):
            return None
        sid_ptr = ctypes.c_void_p.from_buffer(buf)
        str_sid = ctypes.c_wchar_p()
        if not advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
            return None
        try:
            sid = str_sid.value or ''
        finally:
            kernel.LocalFree(str_sid)
        return sid if sid.startswith('S-1-') else None
    finally:
        kernel.CloseHandle(token)


def _inspect_windows_dacl_broad_sids(path: Path) -> list[str] | None:
    """Locale-independent binary SID DACL inspection via Win32 GetNamedSecurityInfoW."""
    if os.name != 'nt':
        return []
    import ctypes
    import ctypes.wintypes as wt
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    SE_FILE_OBJECT = 1
    DACL_SECURITY_INFORMATION = 0x00000004
    AclSizeInformation = 2
    ACCESS_ALLOWED_ACE_TYPE = 0

    class ACL_SIZE_INFORMATION(ctypes.Structure):
        _fields_ = [('AceCount', wt.DWORD), ('AclBytesInUse', wt.DWORD), ('AclBytesFree', wt.DWORD)]

    class ACE_HEADER(ctypes.Structure):
        _fields_ = [('AceType', ctypes.c_ubyte), ('AceFlags', ctypes.c_ubyte), ('AceSize', ctypes.c_ushort)]

    advapi.GetNamedSecurityInfoW.argtypes = [
        ctypes.c_wchar_p, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetNamedSecurityInfoW.restype = wt.DWORD
    advapi.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, wt.DWORD]
    advapi.GetAclInformation.restype = wt.BOOL
    advapi.GetAce.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetAce.restype = wt.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.ConvertSidToStringSidW.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]

    dacl = ctypes.c_void_p()
    sec_desc = ctypes.c_void_p()
    rc = advapi.GetNamedSecurityInfoW(
        str(path), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
        None, None, ctypes.byref(dacl), None, ctypes.byref(sec_desc),
    )
    if rc != 0:
        return None
    try:
        if not dacl.value:
            # NULL DACL grants Everyone full access.
            return ['S-1-1-0']
        info = ACL_SIZE_INFORMATION()
        if not advapi.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), AclSizeInformation):
            return None
        broad: list[str] = []
        for idx in range(info.AceCount):
            ace_ptr = ctypes.c_void_p()
            if not advapi.GetAce(dacl, idx, ctypes.byref(ace_ptr)):
                return None
            hdr = ACE_HEADER.from_address(ace_ptr.value)
            if hdr.AceType in (1, 6, 10):  # ACCESS_DENIED / OBJECT / CALLBACK DENY ACEs
                continue
            if hdr.AceType != ACCESS_ALLOWED_ACE_TYPE:
                # Fail closed on unrecognized/conditional ALLOW ACE types.
                return None
            # ACCESS_ALLOWED_ACE: ACE_HEADER (4 bytes) + ACCESS_MASK (4 bytes) + SidStart
            sid_ptr = ctypes.c_void_p(ace_ptr.value + 8)
            str_sid = ctypes.c_wchar_p()
            if advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
                try:
                    sid_s = str_sid.value or ''
                finally:
                    kernel.LocalFree(str_sid)
                if sid_s in _BROAD_WINDOWS_SIDS and sid_s not in broad:
                    broad.append(sid_s)
        return broad
    finally:
        if sec_desc.value:
            kernel.LocalFree(sec_desc)


def _probe_bridge_health(url: str) -> dict:
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname:
            return {'reachable': False, 'error': 'INVALID_URL_SCHEME'}
        if not _is_tailscale_host_or_ip(parsed.hostname):
            return {'reachable': False, 'error': 'DISALLOWED_HOST'}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
        req = urllib.request.Request(url, method='GET')
        with opener.open(req, timeout=4) as resp:
            raw = resp.read(4096)
            out: dict = {'reachable': False, 'status': resp.status}
            if resp.status == 200:
                try:
                    body = json.loads(raw.decode('utf-8'))
                    if isinstance(body, dict) and isinstance(body.get('bridge'), str):
                        out['reachable'] = True
                        out['bridge'] = body.get('bridge')
                        out['configured'] = bool(body.get('configured'))
                        out['connected'] = bool(body.get('connected'))
                    else:
                        out['error'] = 'UNEXPECTED_RESPONSE'
                except Exception:
                    out['error'] = 'UNEXPECTED_RESPONSE'
            return out
    except urllib.error.HTTPError as exc:
        return {'reachable': False, 'status': int(exc.code), 'error': 'HTTPError'}
    except urllib.error.URLError as exc:
        reason = getattr(exc, 'reason', None)
        err_name = type(reason).__name__ if isinstance(reason, BaseException) else type(exc).__name__
        return {'reachable': False, 'error': err_name}
    except Exception as exc:
        return {'reachable': False, 'error': type(exc).__name__}


def _inspect_windows_dacl_unexpected_sids(path: Path, allowed_sids: frozenset[str]) -> list[str] | None:
    """Return any ALLOW ACE SIDs not in the positive allowlist, or None if inspection failed."""
    if os.name != 'nt':
        return []
    if _is_reparse_or_link(path):
        return ['REPARSE_POINT']
    import ctypes
    import ctypes.wintypes as wt

    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    SE_FILE_OBJECT = 1
    DACL_SECURITY_INFORMATION = 0x00000004
    AclSizeInformation = 2
    ACCESS_ALLOWED_ACE_TYPE = 0

    class ACL_SIZE_INFORMATION(ctypes.Structure):
        _fields_ = [('AceCount', wt.DWORD), ('AclBytesInUse', wt.DWORD), ('AclBytesFree', wt.DWORD)]

    class ACE_HEADER(ctypes.Structure):
        _fields_ = [('AceType', ctypes.c_ubyte), ('AceFlags', ctypes.c_ubyte), ('AceSize', wt.WORD)]

    advapi.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetNamedSecurityInfoW.restype = wt.DWORD
    advapi.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, wt.DWORD]
    advapi.GetAclInformation.restype = wt.BOOL
    advapi.GetAce.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetAce.restype = wt.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.ConvertSidToStringSidW.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]

    dacl = ctypes.c_void_p()
    sec_desc = ctypes.c_void_p()
    rc = advapi.GetNamedSecurityInfoW(
        str(path), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
        None, None, ctypes.byref(dacl), None, ctypes.byref(sec_desc),
    )
    if rc != 0 or not dacl.value:
        if sec_desc.value:
            kernel.LocalFree(sec_desc)
        return None
    try:
        info = ACL_SIZE_INFORMATION()
        if not advapi.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), AclSizeInformation):
            return None
        unexpected: list[str] = []
        for idx in range(info.AceCount):
            ace_ptr = ctypes.c_void_p()
            if not advapi.GetAce(dacl, idx, ctypes.byref(ace_ptr)):
                return None
            hdr = ACE_HEADER.from_address(ace_ptr.value)
            if hdr.AceType in (1, 6, 10):  # ACCESS_DENIED / OBJECT / CALLBACK DENY ACEs
                continue
            if hdr.AceType != ACCESS_ALLOWED_ACE_TYPE:
                # Fail closed on unrecognized/conditional ALLOW ACE types.
                return None
            sid_ptr = ctypes.c_void_p(ace_ptr.value + 8)
            str_sid = ctypes.c_wchar_p()
            if not advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
                return None
            try:
                sid_s = str_sid.value or ''
            finally:
                kernel.LocalFree(str_sid)
            if not sid_s:
                return None
            if sid_s not in allowed_sids and sid_s not in unexpected:
                unexpected.append(sid_s)
        return unexpected
    finally:
        if sec_desc.value:
            kernel.LocalFree(sec_desc)


def _check_private_dir_acl(project_root: Path) -> dict:
    """Locale-independent positive-SID verification on .private/ and all descendants."""
    priv = project_root / '.private'
    if _is_reparse_or_link(priv):
        return {'present': True, 'restricted': False, 'broad_principals': ['REPARSE_POINT']}
    if not priv.is_dir():
        return {'present': False, 'restricted': True, 'broad_principals': []}
    if os.name != 'nt':
        mode = priv.stat().st_mode & 0o777
        broad = ['group_or_other'] if (mode & 0o077) else []
        return {'present': True, 'restricted': not broad, 'broad_principals': broad, 'mode': oct(mode)}
    owner_sid = _current_user_sid_windows()
    if not owner_sid:
        return {'present': True, 'restricted': False, 'broad_principals': [], 'error': 'USER_SID_UNAVAILABLE'}
    allowed_sids = frozenset({owner_sid, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4'})
    targets: list[Path] = [priv]
    walk_errors: list[str] = []

    def _on_walk_err(exc: OSError) -> None:
        walk_errors.append(type(exc).__name__)

    for dirpath, dirnames, filenames in os.walk(priv, followlinks=False, onerror=_on_walk_err):
        dp = Path(dirpath)
        for name in dirnames:
            targets.append(dp / name)
        for name in filenames:
            targets.append(dp / name)
    if walk_errors:
        return {'present': True, 'restricted': False, 'broad_principals': [], 'error': f'WALK_ERROR:{walk_errors[0]}'}
    unexpected: list[str] = []
    for target in targets:
        found = _inspect_windows_dacl_unexpected_sids(target, allowed_sids)
        if found is None:
            return {'present': True, 'restricted': False, 'broad_principals': unexpected, 'error': 'DACL_INSPECT_FAILED'}
        for sid in found:
            if sid not in unexpected:
                unexpected.append(sid)
    return {'present': True, 'restricted': len(unexpected) == 0, 'broad_principals': unexpected}


def _subtree_has_reparse(root: Path) -> bool:
    if _is_reparse_or_link(root):
        return True
    if not root.is_dir():
        return False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for name in (*dirnames, *filenames):
            if _is_reparse_or_link(dp / name):
                return True
    return False


def lock_private_dir_acl(project_root: Path) -> dict:
    priv = project_root / '.private'
    if _subtree_has_reparse(priv):
        return {'present': True, 'restricted': False, 'error': 'REPARSE_POINT_REFUSED'}
    priv.mkdir(parents=True, exist_ok=True)
    if os.name != 'nt':
        os.chmod(priv, 0o700)
        return _check_private_dir_acl(project_root)
    user_sid = _current_user_sid_windows()
    if not user_sid:
        return {'present': True, 'restricted': False, 'error': 'USER_SID_UNAVAILABLE'}
    icacls = _system32_exe('icacls.exe')
    # Apply (OI)(CI)(F) strictly to the .private directory itself (NOT /T), because
    # Windows rejects (OI)(CI) inheritance flags on regular files and with /T /C would
    # strip inherited ACEs without granting new ones, leaving .crt/.key unreadable!
    proc = subprocess.run(
        [
            icacls,
            str(priv),
            '/inheritance:r',
            '/grant:r',
            f'*{user_sid}:(OI)(CI)(F)',
            '*S-1-5-18:(OI)(CI)(F)',
            '*S-1-5-32-544:(OI)(CI)(F)',
            '/L',
        ],
        capture_output=True,
        timeout=20,
        check=False,
        **_NO_WINDOW_KW,
    )
    checked = _check_private_dir_acl(project_root)
    if not checked.get('restricted') and checked.get('broad_principals'):
        for sid in list(checked['broad_principals']):
            if sid.startswith('S-1-'):
                subprocess.run(
                    [icacls, str(priv), '/remove:g', f'*{sid}', '/L'],
                    capture_output=True,
                    timeout=20,
                    check=False,
                    **_NO_WINDOW_KW,
                )
        checked = _check_private_dir_acl(project_root)
    # Reset explicit ACLs on existing descendants so subdirectories and files cleanly
    # inherit the locked .private ACL (owner + SYSTEM + Administrators, zero broad users).
    if checked.get('restricted'):
        try:
            children = list(priv.iterdir())
        except OSError:
            children = []
        for child in children:
            if _is_reparse_or_link(child):
                continue
            subprocess.run(
                [icacls, str(child), '/reset', '/T', '/C', '/L'],
                capture_output=True,
                timeout=20,
                check=False,
                **_NO_WINDOW_KW,
            )
    if proc.returncode != 0 and not checked.get('restricted'):
        checked['restricted'] = False
        checked['error'] = f'ICACLS_EXIT_{proc.returncode}'
    return checked


def _detect_tailscale() -> dict:
    ts_bin = _safe_which_exe(('tailscale.exe',) if os.name == 'nt' else ('tailscale',), _tailscale_canonical_paths())
    if not ts_bin:
        return {'cli_found': False, 'hostname': None, 'bind': None}
    try:
        proc = subprocess.run(
            [ts_bin, 'status', '--json'],
            capture_output=True,
            timeout=4,
            check=False,
            **_NO_WINDOW_KW,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {'cli_found': True, 'hostname': None, 'bind': None}
        data = json.loads(proc.stdout.decode('utf-8', errors='replace'))
        self_node = data.get('Self') or {}
        dns = str(self_node.get('DNSName') or '').rstrip('.').lower()
        hostname = dns if _TS_HOSTNAME_RE.fullmatch(dns) else None
        bind = None
        for raw_ip in self_node.get('TailscaleIPs') or []:
            try:
                ip_obj = ipaddress.ip_address(str(raw_ip))
                if ip_obj.version == 4 and ip_obj in ipaddress.ip_network('100.64.0.0/10'):
                    bind = str(ip_obj)
                    break
            except ValueError:
                continue
        return {'cli_found': True, 'hostname': hostname, 'bind': bind}
    except Exception:
        return {'cli_found': True, 'hostname': None, 'bind': None}


def _python_313_cmd_prefix(exe: str | Path) -> list[str]:
    """Return interpreter command prefix selecting Python 3.13 when invoked via Windows py.exe."""
    exe_str = str(exe)
    if Path(exe_str).name.lower() == 'py.exe':
        return [exe_str, '-3.13']
    return [exe_str]


def _probe_python_313(exe: str | Path | None) -> tuple[bool, str | None]:
    """Check whether the given Python executable is Python 3.13.x (reads pyvenv.cfg first to avoid executing project .venv)."""
    if not exe:
        return False, None
    try:
        exe_path = Path(exe)
        cfg_file = exe_path.parent.parent / 'pyvenv.cfg'
        if cfg_file.is_file() and not _is_reparse_or_link(cfg_file) and cfg_file.lstat().st_size <= 8192:
            for line in cfg_file.read_text(encoding='utf-8', errors='replace').splitlines():
                if '=' not in line:
                    continue
                k, v = line.split('=', 1)
                if k.strip().lower() in ('version', 'version_info'):
                    ver = v.strip().split()[0]
                    parts = ver.split('.')
                    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                        return (int(parts[0]) == 3 and int(parts[1]) == 13), ver
    except Exception:
        pass
    cmd = [
        *_python_313_cmd_prefix(exe),
        '-I', '-B', '-c',
        'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")',
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False, **_NO_WINDOW_KW)
        if proc.returncode != 0:
            return False, None
        ver = (proc.stdout or '').strip().splitlines()[0].strip()
        parts = ver.split('.')
        if len(parts) >= 2 and int(parts[0]) == 3 and int(parts[1]) == 13:
            return True, ver
        return False, ver
    except Exception:
        return False, None


def _system_python() -> str | None:
    """Interpreter for helper subprocesses. In a frozen .exe sys.executable is the installer itself, never reuse it."""
    if not getattr(sys, 'frozen', False) and _probe_python_313(sys.executable)[0]:
        return sys.executable
    names = ('python.exe', 'py.exe') if os.name == 'nt' else ('python3', 'python')
    for candidate in _safe_exe_candidates(names):
        if _probe_python_313(candidate)[0]:
            return candidate
    return None


def _der_read_tlv(data: bytes, offset: int) -> tuple[int, int, int, int]:
    """Read one ASN.1 DER TLV at offset -> (tag, val_start, val_end, next_offset)."""
    if offset >= len(data):
        raise ValueError('Truncated DER tag')
    tag = data[offset]
    pos = offset + 1
    if pos >= len(data):
        raise ValueError('Truncated DER length')
    first_len = data[pos]
    pos += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or pos + num_octets > len(data):
            raise ValueError('Invalid DER length')
        length = int.from_bytes(data[pos:pos + num_octets], 'big')
        pos += num_octets
    val_end = pos + length
    if val_end > len(data):
        raise ValueError('DER value exceeds buffer')
    return tag, pos, val_end, val_end


def _der_parse_time(tag: int, raw: bytes) -> dt.datetime:
    text = raw.decode('ascii')
    if tag == 0x17:  # UTCTime: YYMMDDHHMMSSZ
        if not text.endswith('Z') or len(text) != 13:
            raise ValueError('Invalid UTCTime')
        yy = int(text[0:2])
        year = 2000 + yy if yy < 50 else 1900 + yy
        return dt.datetime(
            year, int(text[2:4]), int(text[4:6]),
            int(text[6:8]), int(text[8:10]), int(text[10:12]),
            tzinfo=dt.timezone.utc,
        )
    if tag == 0x18:  # GeneralizedTime: YYYYMMDDHHMMSSZ
        if not text.endswith('Z') or len(text) < 15:
            raise ValueError('Invalid GeneralizedTime')
        return dt.datetime(
            int(text[0:4]), int(text[4:6]), int(text[6:8]),
            int(text[8:10]), int(text[10:12]), int(text[12:14]),
            tzinfo=dt.timezone.utc,
        )
    raise ValueError(f'Unexpected ASN.1 time tag: {tag:#x}')


def _parse_pem_x509_der(cert_path: Path) -> dict | None:
    """Pure-Python stdlib X.509 PEM/DER parser (zero subprocesses): returns spki_pin, not_after, days_left, san."""
    if _is_reparse_or_link(cert_path) or not cert_path.is_file():
        return None
    try:
        st = cert_path.stat()
        if st.st_size > 262_144:
            return None
        pem_text = cert_path.read_text(encoding='ascii', errors='ignore')
        m = re.search(r'-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END CERTIFICATE-----', pem_text)
        if not m:
            return None
        der = base64.b64decode(m.group(1), validate=False)
        # Certificate ::= SEQUENCE { tbsCertificate, signatureAlgorithm, signatureValue }
        tag, cert_start, cert_end, _ = _der_read_tlv(der, 0)
        if tag != 0x30:
            return None
        tbs_tag, tbs_start, tbs_end, _ = _der_read_tlv(der, cert_start)
        if tbs_tag != 0x30:
            return None

        pos = tbs_start
        # Optional [0] EXPLICIT version
        t, _, _, nxt = _der_read_tlv(der, pos)
        if t == 0xA0:
            pos = nxt
        # serialNumber, signature, issuer
        for _ in range(3):
            _, _, _, pos = _der_read_tlv(der, pos)
        # validity ::= SEQUENCE { notBefore, notAfter }
        v_tag, v_start, v_end, pos = _der_read_tlv(der, pos)
        if v_tag != 0x30:
            return None
        _, _, _, na_off = _der_read_tlv(der, v_start)
        na_tag, na_start, na_end, _ = _der_read_tlv(der, na_off)
        not_after_dt = _der_parse_time(na_tag, der[na_start:na_end])
        # subject
        _, _, _, pos = _der_read_tlv(der, pos)
        # subjectPublicKeyInfo (keep full TLV bytes for SPKI SHA-256)
        spki_start = pos
        spki_tag, _, _, spki_end = _der_read_tlv(der, pos)
        if spki_tag != 0x30:
            return None
        spki_der = der[spki_start:spki_end]
        spki_pin = 'sha256/' + base64.b64encode(hashlib.sha256(spki_der).digest()).decode('ascii')
        pos = spki_end

        # Optional [1] issuerUniqueID, [2] subjectUniqueID, [3] EXPLICIT extensions
        san_dns: list[str] = []
        while pos < tbs_end:
            f_tag, f_start, f_end, pos = _der_read_tlv(der, pos)
            if f_tag != 0xA3:
                continue
            ext_seq_tag, ext_pos, ext_end, _ = _der_read_tlv(der, f_start)
            if ext_seq_tag != 0x30:
                break
            while ext_pos < ext_end:
                e_tag, e_start, e_end, ext_pos = _der_read_tlv(der, ext_pos)
                if e_tag != 0x30:
                    continue
                oid_tag, oid_s, oid_e, cur = _der_read_tlv(der, e_start)
                if oid_tag != 0x06 or der[oid_s:oid_e] != b'\x55\x1d\x11':  # 2.5.29.17 SAN
                    continue
                n_tag, n_s, n_e, cur = _der_read_tlv(der, cur)
                if n_tag == 0x01:  # optional critical BOOLEAN
                    n_tag, n_s, n_e, cur = _der_read_tlv(der, cur)
                if n_tag != 0x04:  # extnValue OCTET STRING
                    continue
                gn_tag, gn_pos, gn_end, _ = _der_read_tlv(der, n_s)
                if gn_tag != 0x30:
                    continue
                while gn_pos < gn_end:
                    item_tag, item_s, item_e, gn_pos = _der_read_tlv(der, gn_pos)
                    if item_tag == 0x82:  # dNSName [2] IMPLICIT IA5String
                        san_dns.append(der[item_s:item_e].decode('ascii', errors='ignore'))

        now = dt.datetime.now(dt.timezone.utc)
        return {
            'spki_pin': spki_pin,
            'not_after': not_after_dt.isoformat(),
            'days_left': (not_after_dt - now).days,
            'san': san_dns,
        }
    except Exception:
        return None


def _compute_spki_pin(cert_path: Path, bridge_python: Path | None = None) -> str | None:
    _ = bridge_python
    parsed = _parse_pem_x509_der(cert_path)
    if parsed is None:
        return None
    pin = parsed.get('spki_pin')
    return pin if isinstance(pin, str) and pin.startswith('sha256/') and len(pin) == 51 else None


_ALLOWED_OPTIONAL_CONFIG_KEYS = frozenset({
    'voice_studio_dir', 'allow_cloud_voice', 'reply_media_allow_workspace',
    'reply_media_workspace_max_age_seconds', 'github_updates_repo',
    'check_github_updates', 'apk_release_url', 'fcm_project', 'fcm_credentials',
    'channel_gates_file',
})
_PRESERVABLE_OPTIONAL_CONFIG_KEYS = (
    'voice_studio_dir', 'allow_cloud_voice', 'reply_media_allow_workspace',
    'reply_media_workspace_max_age_seconds', 'github_updates_repo',
    'check_github_updates', 'apk_release_url',
)


def _json_no_dup_pairs(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError(f'duplicate_key:{k}')
        out[k] = v
    return out


def _validate_desktop_config_dict(raw: dict) -> tuple[bool, str | None]:
    """Strict schema/type validator mirroring bridge desktop_app.load_config (R14-59)."""
    backend_mode = raw.get('backend_mode', 'stock')
    if backend_mode != 'stock':
        return False, f'invalid_backend_mode:{backend_mode}'
    required = {
        'version', 'profile', 'project_root', 'python_executable', 'server_script',
        'expected_profile_id', 'hostname', 'bind', 'port', 'data_dir', 'tls_cert', 'tls_key',
        'voice_enabled', 'allow_mutations', 'allow_images', 'allow_local_exports',
    }
    allowed = required | {'backend_mode'} | _ALLOWED_OPTIONAL_CONFIG_KEYS
    unknown = sorted(set(raw) - allowed)
    if unknown:
        return False, f'unknown_keys:{",".join(unknown)}'
    missing = sorted(required - set(raw))
    if missing:
        return False, f'missing_keys:{",".join(missing)}'
    if type(raw.get('version')) is not int or raw['version'] != 1:
        return False, 'invalid_version'
    if raw.get('profile') != 'default':
        return False, 'invalid_profile'
    for bkey in ('voice_enabled', 'allow_mutations', 'allow_images', 'allow_local_exports'):
        if type(raw.get(bkey)) is not bool:
            return False, f'invalid_bool:{bkey}'
    for bkey in ('allow_cloud_voice', 'reply_media_allow_workspace', 'check_github_updates'):
        if bkey in raw and type(raw[bkey]) is not bool:
            return False, f'invalid_bool:{bkey}'
    if raw['allow_images'] and not raw['allow_mutations']:
        return False, 'allow_images_requires_allow_mutations'
    if 'reply_media_workspace_max_age_seconds' in raw:
        max_age = raw['reply_media_workspace_max_age_seconds']
        if type(max_age) is not int or not (60 <= max_age <= 86400):
            return False, 'invalid_reply_media_workspace_max_age_seconds'
    for skey in ('voice_studio_dir', 'apk_release_url'):
        if skey in raw and raw[skey] is not None and not isinstance(raw[skey], str):
            return False, f'invalid_str:{skey}'
    if 'github_updates_repo' in raw and raw['github_updates_repo'] is not None:
        try:
            normalize_github_repo(raw['github_updates_repo'])
        except ValueError:
            return False, 'invalid_github_updates_repo'
    for skey in ('fcm_project', 'fcm_credentials'):
        if skey in raw and not isinstance(raw[skey], str):
            return False, f'invalid_str:{skey}'
    exp_id = raw.get('expected_profile_id')
    if (
        not isinstance(exp_id, str)
        or not (1 <= len(exp_id) <= 4096)
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in exp_id)
    ):
        return False, 'invalid_expected_profile_id'
    port = raw.get('port')
    if type(port) is not int or not (1 <= port <= 65535):
        return False, 'invalid_port'
    bind = raw.get('bind')
    try:
        ip_obj = ipaddress.ip_address(bind) if isinstance(bind, str) else None
    except ValueError:
        ip_obj = None
    if ip_obj is None or ip_obj.version != 4 or ip_obj not in ipaddress.ip_network('100.64.0.0/10'):
        return False, 'invalid_bind'
    host = raw.get('hostname')
    if (
        not isinstance(host, str)
        or not host.endswith('.ts.net')
        or any(ch in host for ch in '/:?#@ \r\n\t')
        or not _TS_HOSTNAME_RE.fullmatch(host)
    ):
        return False, 'invalid_hostname'
    return True, None


def _inspect_desktop_app_config(project_root: Path, bridge_python: Path | None) -> dict:
    cfg_path = project_root / 'desktop' / 'desktop-app.json'
    if any(_is_reparse_or_link(p) for p in (*reversed(cfg_path.parents), cfg_path)):
        return {'present': True, 'valid': False, 'error': 'reparse_point', 'config': None, 'tls_spki_pin': None, 'backend_mode': 'stock'}
    if not cfg_path.is_file():
        return {'present': False, 'valid': False, 'error': 'missing', 'config': None, 'tls_spki_pin': None, 'backend_mode': 'stock'}
    try:
        st = cfg_path.lstat()
        if st.st_size > 16384:
            return {'present': True, 'valid': False, 'error': 'file_too_large', 'config': None, 'tls_spki_pin': None, 'backend_mode': 'stock'}
        raw = json.loads(cfg_path.read_text(encoding='utf-8'), object_pairs_hook=_json_no_dup_pairs)
        if not isinstance(raw, dict):
            return {'present': True, 'valid': False, 'error': 'not_object', 'config': None, 'tls_spki_pin': None, 'backend_mode': 'stock'}
    except Exception as exc:
        return {'present': True, 'valid': False, 'error': type(exc).__name__, 'config': None, 'tls_spki_pin': None, 'backend_mode': 'stock'}
    backend_mode = str(raw.get('backend_mode') or ('desktop_link' if 'channel_gates_file' in raw else 'stock'))
    schema_ok, schema_err = _validate_desktop_config_dict(raw)
    if not schema_ok:
        return {'present': True, 'valid': False, 'error': schema_err, 'config': raw, 'tls_spki_pin': None, 'backend_mode': backend_mode}
    # Match desktop_app.load_config even if all files in an older installation still exist.
    expected = {
        'project_root': project_root,
        'python_executable': project_root / 'bridge' / '.venv' / 'Scripts' / 'python.exe',
        'server_script': project_root / 'tools' / 'desktop_port_server.py',
        'data_dir': project_root / '.private' / 'bridge',
    }
    for key, target in expected.items():
        if not isinstance(raw[key], str) or Path(raw[key]) != target:
            return {'present': True, 'valid': False, 'error': f'foreign_path:{key}',
                    'config': None, 'tls_spki_pin': None, 'backend_mode': backend_mode}
    raw_cert = str(raw.get('tls_cert') or '').strip()
    raw_key = str(raw.get('tls_key') or '').strip()
    tls_cert = Path(raw_cert) if raw_cert else Path()
    tls_key = Path(raw_key) if raw_key else Path()
    tls_ok = (
        bool(raw_cert)
        and bool(raw_key)
        and not _is_unc_or_device(raw_cert)
        and not _is_unc_or_device(raw_key)
        and tls_cert.is_absolute()
        and tls_key.is_absolute()
        and not any(_is_reparse_or_link(p) for p in (*reversed(tls_cert.parents), tls_cert))
        and not any(_is_reparse_or_link(p) for p in (*reversed(tls_key.parents), tls_key))
        and tls_cert.is_file()
        and tls_key.is_file()
    )
    pin = _compute_spki_pin(tls_cert, bridge_python) if tls_ok else None
    valid = bool(schema_ok and tls_ok)
    err = None if valid else 'tls_cert_or_key_missing'
    return {'present': True, 'valid': valid, 'error': err, 'config': raw, 'tls_spki_pin': pin, 'backend_mode': backend_mode}


def probe_stock_hermes_gateway(hermes_home: Path | None, bridge_python: Path | None = None, project_root: Path = PROJECT_ROOT) -> dict:
    """Read-only, in-process probe of stock Hermes local control pipe/socket (NEVER executes project .venv code)."""
    _ = (bridge_python, project_root)
    if hermes_home is None:
        return {'reachable': False, 'reason': 'hermes_home_missing'}
    home_str = os.path.normcase(str(Path(hermes_home).expanduser().resolve(strict=False)))
    home_digest = hashlib.sha256(home_str.encode('utf-8')).hexdigest()[:16]
    if os.name == 'nt':
        import ctypes
        import ctypes.wintypes as wt
        pipe_path = rf'\\.\pipe\hermes-gateway-{home_digest}'
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.WaitNamedPipeW.argtypes = [wt.LPCWSTR, wt.DWORD]
        kernel32.WaitNamedPipeW.restype = wt.BOOL
        if kernel32.WaitNamedPipeW(pipe_path, 250):
            return {'reachable': True, 'pipe_detected': True}
        return {'reachable': False, 'reason': 'gateway_not_running'}
    sock_path = Path(hermes_home) / 'gateway.sock'
    if sock_path.exists():
        return {'reachable': True, 'pipe_detected': True}
    return {'reachable': False, 'reason': 'gateway_not_running'}


def _diagnostic_home(override: Path | None, cfg_info: dict) -> tuple[Path | None, str]:
    if override is not None:
        return override, 'argument'
    if cfg_info.get('valid') or cfg_info.get('error') == 'tls_cert_or_key_missing':
        home = (cfg_info.get('config') or {}).get('expected_profile_id')
        if isinstance(home, str) and home:
            try:
                return _validate_local_hermes_home_path(home), 'config'
            except ValueError:
                return None, 'invalid_config'
    return detect_default_hermes_dir(), 'autodetect'


def _bridge_connection_state(health: dict | None, stock: dict | None) -> str:
    if health is None:
        return 'waiting_for_hermes' if stock and not stock.get('reachable') else 'not_checked'
    if health.get('reachable') and health.get('configured') and not health.get('error'):
        return 'connected' if health.get('connected') else 'waiting_for_hermes'
    if health.get('error') == 'ConnectionRefusedError' and stock and not stock.get('reachable'):
        return 'waiting_for_hermes'
    return 'unavailable'


def read_bridge_version(project_root: Path) -> str | None:
    """Safely read Bridge version from bridge/pyproject.toml (pure stdlib)."""
    try:
        pyproject = project_root / 'bridge' / 'pyproject.toml'
        if _has_reparse_between(project_root, pyproject) or not pyproject.is_file():
            return None
        st = pyproject.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return None
        raw = pyproject.read_bytes()
        data = tomllib.loads(raw.decode('utf-8'))
        proj = data.get('project') if isinstance(data, dict) else None
        ver = proj.get('version') if isinstance(proj, dict) else None
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except Exception:
        pass
    return None


def _bridge_lock_fingerprint(project_root: Path) -> str | None:
    """Compute SHA-256 fingerprint of bridge lockfile(s) to detect outdated .venv dependencies."""
    bridge_dir = project_root / 'bridge'
    for name in ('uv.lock', 'requirements-runtime.lock'):
        cand = bridge_dir / name
        try:
            if not _has_reparse_between(project_root, cand) and cand.is_file():
                return f'{name}:{sha256_file(cand)}'
        except OSError:
            continue
    return None


def _write_bridge_venv_lock_stamp(project_root: Path) -> None:
    fp = _bridge_lock_fingerprint(project_root)
    if not fp:
        return
    venv_dir = project_root / 'bridge' / '.venv'
    if not venv_dir.is_dir() or _has_reparse_between(project_root, venv_dir):
        return
    stamp = venv_dir / '.hermes-lock.sha256'
    if _is_reparse_or_link(stamp):
        return
    try:
        stamp.write_text(fp + '\n', encoding='utf-8')
    except OSError:
        pass


def _is_bridge_venv_outdated(project_root: Path, bridge_venv: Path | None) -> bool:
    if bridge_venv is None:
        return False
    expected = _bridge_lock_fingerprint(project_root)
    if not expected:
        return False
    stamp = project_root / 'bridge' / '.venv' / '.hermes-lock.sha256'
    try:
        if _has_reparse_between(project_root, stamp) or not stamp.is_file():
            return False
        current = stamp.read_text(encoding='utf-8').strip()
        return bool(current and current != expected)
    except OSError:
        return False


def _extract_bridge_paths_from_cmdline(cmdline: str) -> tuple[str | None, str | None]:
    """Extract (project_root, app_config) from a desktop_port_server.py command line."""
    if not cmdline:
        return None, None
    app_config: str | None = None
    m_cfg = re.search(r'--app-config\s+(?:"([^"]+)"|\'([^\']+)\'|(\S+))', cmdline)
    if m_cfg:
        app_config = next((g for g in m_cfg.groups() if g), None)
    proj_root: str | None = None
    if app_config and not _is_unc_or_device(app_config):
        cfg_p = Path(app_config)
        if cfg_p.name.lower() == 'desktop-app.json' and cfg_p.parent.name.lower() == 'desktop':
            proj_root = str(cfg_p.parent.parent)
    if not proj_root:
        m_srv = re.search(r'(?:"([^"]*desktop_port_server\.py)"|\'([^\']*desktop_port_server\.py)\'|(\S*desktop_port_server\.py))', cmdline, re.IGNORECASE)
        if m_srv:
            srv_raw = next((g for g in m_srv.groups() if g), None)
            if srv_raw and not _is_unc_or_device(srv_raw):
                srv_p = Path(srv_raw)
                if srv_p.parent.name.lower() == 'tools':
                    proj_root = str(srv_p.parent.parent)
    return proj_root, app_config


def find_running_bridge_processes() -> list[dict]:
    """Return same-user running Hermes Mobile Bridge processes (python/pythonw desktop_port_server.py)."""
    if os.name != 'nt':
        return []
    ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
    if not Path(ps_exe).is_file():
        return []
    ps_script = (
        "$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name; "
        "$meShort = $env:USERNAME; "
        "$out = @(); "
        "$procs = Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" -ErrorAction SilentlyContinue; "
        "foreach ($p in $procs) { "
        "  $cmd = [string]$p.CommandLine; "
        "  if (-not $cmd -or ($cmd -notlike '*desktop_port_server.py*') -or ($cmd -notlike '*--app-config*')) { continue }; "
        "  $ok = $false; "
        "  try { "
        "    $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction Stop; "
        "    if ($o -and $o.ReturnValue -eq 0 -and $o.User) { "
        "      $full = if ($o.Domain) { \"$($o.Domain)\\$($o.User)\" } else { [string]$o.User }; "
        "      if (($me -and ($full -ieq $me)) -or ($meShort -and ($o.User -ieq $meShort) -and (-not $o.Domain))) { $ok = $true } "
        "    } "
        "  } catch { $ok = $false }; "
        "  if ($ok) { $out += [PSCustomObject]@{ pid = [int]$p.ProcessId; command_line = $cmd } } "
        "}; "
        "if ($out.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $out -Compress }"
    )
    try:
        proc = subprocess.run(
            [ps_exe, '-NoProfile', '-NonInteractive', '-Command', ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            **_NO_WINDOW_KW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        parsed = json.loads(proc.stdout.strip())
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            return []
        results: list[dict] = []
        for item in parsed:
            if not isinstance(item, dict) or not isinstance(item.get('pid'), int):
                continue
            cmd = str(item.get('command_line') or '')
            proj_root, app_cfg = _extract_bridge_paths_from_cmdline(cmd)
            results.append({
                'pid': item['pid'],
                'project_root': proj_root,
                'app_config': app_cfg,
                'command_line': cmd,
            })
        return results
    except Exception:
        return []


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop_running_bridges(timeout_s: float = 5.0, *, target_root: Path | None = None) -> dict:
    """Stop same-user running Hermes Mobile Bridge processes (never touches Hermes.exe)."""
    procs = find_running_bridge_processes()
    target_norm = os.path.normcase(str(Path(target_root).resolve())) if target_root is not None else None
    pids: list[int] = []
    my_pid = os.getpid()
    for p in procs:
        pid = p.get('pid')
        if not isinstance(pid, int) or pid <= 0 or pid == my_pid:
            continue
        if target_norm is not None:
            pr = p.get('project_root')
            if not pr or os.path.normcase(str(Path(pr).resolve(strict=False))) != target_norm:
                continue
        if pid not in pids:
            pids.append(pid)
    if not pids:
        return {'stopped_pids': [], 'remaining_pids': [], 'all_stopped': True}

    if os.name == 'nt':
        ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
        pid_csv = ','.join(str(pid) for pid in pids)
        try:
            subprocess.run(
                [ps_exe, '-NoProfile', '-NonInteractive', '-Command', f'Stop-Process -Id {pid_csv} -Force -ErrorAction SilentlyContinue'],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                **_NO_WINDOW_KW,
            )
        except Exception:
            pass
    else:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    deadline = time.monotonic() + max(0.5, float(timeout_s))
    remaining = list(pids)
    while remaining and time.monotonic() < deadline:
        remaining = [pid for pid in remaining if _is_pid_alive(pid)]
        if not remaining:
            break
        time.sleep(0.2)
    remaining = [pid for pid in remaining if _is_pid_alive(pid)]
    stopped = [pid for pid in pids if pid not in remaining]
    return {'stopped_pids': stopped, 'remaining_pids': remaining, 'all_stopped': len(remaining) == 0}


def _read_autostart_bridge_root(startup_dir: Path | None = None) -> Path | None:
    """Read previous Bridge project root from Windows Startup HermesMobileBridge.lnk."""
    if os.name != 'nt':
        return None
    if startup_dir is None:
        appdata = os.environ.get('APPDATA')
        if not appdata:
            return None
        startup_dir = Path(appdata) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup'
    lnk = startup_dir / 'HermesMobileBridge.lnk'
    try:
        if _is_reparse_or_link(lnk) or not lnk.is_file():
            return None
    except OSError:
        return None
    ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
    if not Path(ps_exe).is_file():
        return None
    escaped = str(lnk).replace("'", "''")
    ps_script = (
        "$sh = New-Object -ComObject WScript.Shell; "
        f"$sc = $sh.CreateShortcut('{escaped}'); "
        "ConvertTo-Json -InputObject ([PSCustomObject]@{ wd = [string]$sc.WorkingDirectory; args = [string]$sc.Arguments }) -Compress"
    )
    try:
        proc = subprocess.run(
            [ps_exe, '-NoProfile', '-NonInteractive', '-Command', ps_script],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            **_NO_WINDOW_KW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        info = json.loads(proc.stdout.strip())
        if not isinstance(info, dict):
            return None
        args_root, _ = _extract_bridge_paths_from_cmdline(str(info.get('args') or ''))
        for raw_cand in (args_root, str(info.get('wd') or '').strip()):
            if not raw_cand:
                continue
            try:
                cand = validate_safe_directory(raw_cand, must_exist=True).resolve()
                if (cand / 'tools' / 'desktop_port_server.py').is_file():
                    return cand
            except (ValueError, OSError):
                continue
    except Exception:
        return None
    return None


def _inspect_previous_root_metadata(cand_resolved: Path, *, source: str, running_pids: list[int]) -> dict | None:
    """Safely inspect a candidate previous Bridge installation directory for migratable state."""
    cfg_path = cand_resolved / 'desktop' / 'desktop-app.json'
    priv_dir = cand_resolved / '.private'
    db_path = priv_dir / 'bridge' / 'metadata.sqlite3'
    tls_dir = priv_dir / 'tls'
    has_config = cfg_path.is_file() and not _has_reparse_between(cand_resolved, cfg_path)
    has_db = db_path.is_file() and not _has_reparse_between(cand_resolved, db_path)
    has_tls = False
    cfg: dict = {}
    if has_config:
        try:
            st = cfg_path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_size <= 65536:
                loaded = json.loads(cfg_path.read_text(encoding='utf-8'), object_pairs_hook=_json_no_dup_pairs)
                if isinstance(loaded, dict):
                    cfg = loaded
        except Exception:
            cfg = {}
    raw_cert = str(cfg.get('tls_cert') or '').strip()
    raw_key = str(cfg.get('tls_key') or '').strip()
    if raw_cert and raw_key and not _is_unc_or_device(raw_cert) and not _is_unc_or_device(raw_key):
        cert_p, key_p = Path(raw_cert), Path(raw_key)
        try:
            if cert_p.is_file() and key_p.is_file() and not _is_reparse_or_link(cert_p) and not _is_reparse_or_link(key_p):
                has_tls = True
        except OSError:
            pass
    if not has_tls and tls_dir.is_dir() and not _has_reparse_between(cand_resolved, tls_dir):
        try:
            crts = [p for p in tls_dir.iterdir() if p.suffix.lower() == '.crt' and p.is_file() and not _is_reparse_or_link(p)]
            keys = [p for p in tls_dir.iterdir() if p.suffix.lower() == '.key' and p.is_file() and not _is_reparse_or_link(p)]
            has_tls = bool(crts and keys)
        except OSError:
            pass
    if not (has_config or has_db or has_tls or running_pids):
        return None
    return {
        'project_root': str(cand_resolved),
        'version': read_bridge_version(cand_resolved),
        'source': source,
        'running_pids': list(running_pids),
        'hostname': cfg.get('hostname') if isinstance(cfg.get('hostname'), str) else None,
        'bind': cfg.get('bind') if isinstance(cfg.get('bind'), str) else None,
        'port': cfg.get('port') if type(cfg.get('port')) is int else None,
        'hermes_home': cfg.get('expected_profile_id') if isinstance(cfg.get('expected_profile_id'), str) else None,
        'has_config': has_config,
        'has_tls': has_tls,
        'has_db': has_db,
        'has_ota': (priv_dir / 'ota').is_dir() and not _has_reparse_between(cand_resolved, priv_dir / 'ota'),
    }


def detect_previous_bridge_installation(
    current_root: Path,
    *,
    running_processes: list[dict] | None = None,
    autostart_root: Path | None = None,
) -> dict | None:
    """Detect an existing Bridge installation in another folder (running process or Windows Autostart)."""
    try:
        current_resolved = Path(current_root).resolve()
    except OSError:
        return None
    current_norm = os.path.normcase(str(current_resolved))
    procs = running_processes if running_processes is not None else find_running_bridge_processes()
    candidates: list[tuple[Path, str]] = []
    seen: set[str] = {current_norm}

    pids_by_norm: dict[str, list[int]] = {}
    for proc in procs:
        pr = proc.get('project_root')
        pid = proc.get('pid')
        if not pr or not isinstance(pid, int):
            continue
        try:
            cand = validate_safe_directory(pr, must_exist=True).resolve()
        except (ValueError, OSError):
            continue
        norm = os.path.normcase(str(cand))
        pids_by_norm.setdefault(norm, []).append(pid)
        if norm not in seen:
            seen.add(norm)
            candidates.append((cand, 'running'))

    auto = autostart_root if autostart_root is not None else _read_autostart_bridge_root()
    if auto is not None:
        try:
            auto_res = validate_safe_directory(auto, must_exist=True).resolve()
            norm = os.path.normcase(str(auto_res))
            if norm not in seen:
                seen.add(norm)
                candidates.append((auto_res, 'autostart'))
        except (ValueError, OSError):
            pass

    for cand, src in candidates:
        norm = os.path.normcase(str(cand))
        meta = _inspect_previous_root_metadata(cand, source=src, running_pids=pids_by_norm.get(norm, []))
        if meta is not None:
            return meta
    return None


def _rewrite_migrated_desktop_config(prev_cfg: dict, prev_root: Path, target_root: Path) -> dict:
    """Rewrite directory-bound paths in desktop-app.json while preserving all user settings."""
    out = dict(prev_cfg)
    py_exe = target_root / 'bridge' / '.venv' / 'Scripts' / 'python.exe'
    if not py_exe.is_file() and (target_root / 'bridge' / '.venv' / 'bin' / 'python').is_file():
        py_exe = target_root / 'bridge' / '.venv' / 'bin' / 'python'
    out['project_root'] = str(target_root)
    out['python_executable'] = str(py_exe)
    out['server_script'] = str(target_root / 'tools' / 'desktop_port_server.py')
    out['data_dir'] = str(target_root / '.private' / 'bridge')
    if not out.get('backend_mode'):
        out['backend_mode'] = 'stock'

    prev_tls_norm = os.path.normcase(str((prev_root / '.private' / 'tls').resolve(strict=False)))
    for key in ('tls_cert', 'tls_key'):
        raw_val = out.get(key)
        if isinstance(raw_val, str) and raw_val.strip() and not _is_unc_or_device(raw_val):
            p = Path(raw_val)
            p_parent_norm = os.path.normcase(str(p.parent.resolve(strict=False)))
            if p_parent_norm == prev_tls_norm:
                out[key] = str(target_root / '.private' / 'tls' / p.name)
    raw_gates = out.get('channel_gates_file')
    if isinstance(raw_gates, str) and raw_gates.strip() and not _is_unc_or_device(raw_gates):
        gp = Path(raw_gates)
        try:
            rel = gp.resolve(strict=False).relative_to(prev_root.resolve(strict=False))
            out['channel_gates_file'] = str(target_root / rel)
        except ValueError:
            pass
    return out


def migrate_previous_bridge_state(
    prev_root: Path,
    target_root: Path,
    *,
    apply: bool = False,
    stop_first: bool = True,
    lock_acl: bool = True,
) -> dict:
    """Safely copy TLS cert/key, paired-device SQLite DB, DPAPI keys, OTA & desktop-app.json to a newer Bridge folder."""
    prev = validate_safe_directory(prev_root, must_exist=True).resolve()
    target = validate_safe_directory(target_root, must_exist=True).resolve()
    prev_norm = os.path.normcase(str(prev))
    target_norm = os.path.normcase(str(target))
    if prev_norm == target_norm:
        raise ValueError('Katalog źródłowy i docelowy migracji są identyczne.')
    if prev in target.parents or target in prev.parents:
        raise ValueError('Katalog źródłowy i docelowy nie mogą być w sobie zagnieżdżone.')

    prev_priv = prev / '.private'
    target_priv = target / '.private'
    if prev_priv.exists() and _subtree_has_reparse(prev_priv):
        raise ValueError(f'Refused symlink/reparse point under source .private/: {prev_priv}')
    if target_priv.exists() and _subtree_has_reparse(target_priv):
        raise ValueError(f'Refused symlink/reparse point under target .private/: {target_priv}')

    # Collect (src, rel_dst) pairs — copy only, never delete source (preserves instant rollback).
    copy_plan: list[tuple[Path, Path]] = []
    preserved_tls = False
    preserved_db = False

    prev_tls = prev_priv / 'tls'
    if prev_tls.is_dir():
        has_crt = False
        has_key = False
        for item in sorted(prev_tls.iterdir(), key=lambda p: p.name.lower()):
            if item.name in FORBIDDEN_TARGET_NAMES or _is_reparse_or_link(item) or not item.is_file():
                continue
            if item.suffix.lower() in ('.crt', '.key', '.pem'):
                copy_plan.append((item, Path('.private') / 'tls' / item.name))
                if item.suffix.lower() == '.crt':
                    has_crt = True
                elif item.suffix.lower() == '.key':
                    has_key = True
        preserved_tls = has_crt and has_key

    prev_bridge_data = prev_priv / 'bridge'
    db_files = ('metadata.sqlite3', 'metadata.sqlite3-wal', 'metadata.sqlite3-shm', 'metadata.sqlite3-journal')
    if prev_bridge_data.is_dir():
        for name in db_files:
            cand = prev_bridge_data / name
            if cand.is_file() and not _is_reparse_or_link(cand):
                copy_plan.append((cand, Path('.private') / 'bridge' / name))
                if name == 'metadata.sqlite3':
                    preserved_db = True
        for item in sorted(prev_bridge_data.iterdir(), key=lambda p: p.name.lower()):
            if item.name in FORBIDDEN_TARGET_NAMES or _is_reparse_or_link(item) or not item.is_file():
                continue
            if item.suffix.lower() == '.dpapi':
                copy_plan.append((item, Path('.private') / 'bridge' / item.name))

    for extra_name in ('ota-signer.sha256', 'wizard-ui.json'):
        cand = prev_priv / extra_name
        if cand.is_file() and not _is_reparse_or_link(cand):
            copy_plan.append((cand, Path('.private') / extra_name))

    prev_ota = prev_priv / 'ota'
    if prev_ota.is_dir():
        for item in sorted(prev_ota.iterdir(), key=lambda p: p.name.lower()):
            if item.name in FORBIDDEN_TARGET_NAMES or _is_reparse_or_link(item) or not item.is_file():
                continue
            copy_plan.append((item, Path('.private') / 'ota' / item.name))

    prev_cfg_path = prev / 'desktop' / 'desktop-app.json'
    rewritten_cfg: dict | None = None
    if prev_cfg_path.is_file() and not _has_reparse_between(prev, prev_cfg_path):
        st = prev_cfg_path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size <= 65536:
            loaded = json.loads(prev_cfg_path.read_text(encoding='utf-8'), object_pairs_hook=_json_no_dup_pairs)
            if isinstance(loaded, dict):
                rewritten_cfg = _rewrite_migrated_desktop_config(loaded, prev, target)

    planned_rel = [str(rel) for _, rel in copy_plan]
    if rewritten_cfg is not None:
        planned_rel.append('desktop/desktop-app.json')

    if not apply:
        return {
            'applied': False,
            'dry_run': True,
            'prev_root': str(prev),
            'target_root': str(target),
            'planned_files': planned_rel,
            'config_rewritten': rewritten_cfg is not None,
            'preserved_tls': preserved_tls,
            'preserved_db': preserved_db,
        }

    stopped_pids: list[int] = []
    if stop_first:
        stop_res = stop_running_bridges()
        stopped_pids = list(stop_res.get('stopped_pids') or [])

    target_priv.mkdir(parents=True, exist_ok=True)
    (target_priv / 'bridge').mkdir(parents=True, exist_ok=True)
    (target_priv / 'tls').mkdir(parents=True, exist_ok=True)
    if lock_acl:
        acl_pre = lock_private_dir_acl(target)
        if not acl_pre.get('restricted'):
            raise RuntimeError(f'Nie udało się zabezpieczyć uprawnień .private/ przed migracją: {acl_pre}')

    # Back up any existing target config/DB before overwriting
    target_cfg_path = target / 'desktop' / 'desktop-app.json'
    target_db_path = target_priv / 'bridge' / 'metadata.sqlite3'
    if target_cfg_path.is_file() or target_db_path.is_file():
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        bkp_dir = target_priv / 'setup-backups' / f'pre-upgrade-{stamp}'
        bkp_dir.mkdir(parents=True, exist_ok=True)
        if target_cfg_path.is_file() and not _has_reparse_between(target, target_cfg_path):
            shutil.copy2(target_cfg_path, bkp_dir / 'desktop-app.json')
        for name in db_files:
            td = target_priv / 'bridge' / name
            if td.is_file() and not _is_reparse_or_link(td):
                shutil.copy2(td, bkp_dir / name)

    # Clear stale SQLite WAL/SHM/journal sidecars in target before copying fresh source DB
    if preserved_db:
        for sidecar in ('metadata.sqlite3-wal', 'metadata.sqlite3-shm', 'metadata.sqlite3-journal'):
            sc = target_priv / 'bridge' / sidecar
            if sc.is_file() and not _is_reparse_or_link(sc):
                sc.unlink()

    copied_rel: list[str] = []
    for src, rel in copy_plan:
        if src.name in ('metadata.sqlite3-wal', 'metadata.sqlite3-shm', 'metadata.sqlite3-journal') and not src.is_file():
            continue
        dst = target / rel
        if _has_reparse_between(target, dst):
            raise ValueError(f'Refused symlink/reparse destination: {dst}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_rel.append(str(rel))

    if rewritten_cfg is not None:
        if _has_reparse_between(target, target_cfg_path):
            raise ValueError(f'Refused symlink/reparse desktop config path: {target_cfg_path}')
        target_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_cfg = target_cfg_path.parent / f'.desktop-app.{os.getpid()}.{secrets.token_hex(4)}.tmp'
        tmp_cfg.write_text(json.dumps(rewritten_cfg, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        os.replace(tmp_cfg, target_cfg_path)
        copied_rel.append('desktop/desktop-app.json')

    if lock_acl:
        acl_post = lock_private_dir_acl(target)
        if not acl_post.get('restricted'):
            raise RuntimeError(f'Nie udało się zweryfikować uprawnień .private/ po migracji: {acl_post}')

    return {
        'applied': True,
        'dry_run': False,
        'prev_root': str(prev),
        'target_root': str(target),
        'stopped_pids': stopped_pids,
        'copied_files': copied_rel,
        'config_rewritten': rewritten_cfg is not None,
        'preserved_tls': preserved_tls,
        'preserved_db': preserved_db,
    }


def run_upgrade(
    *,
    project_root: Path = PROJECT_ROOT,
    from_root: Path | None = None,
    apply: bool = False,
    register_autostart: bool = True,
    start_bridge: bool = True,
    lock_acl: bool = True,
) -> dict:
    """Stop previous Bridge, migrate paired devices + TLS cert + settings, sync .venv, update Autostart & start new Bridge."""
    target = validate_safe_directory(project_root, must_exist=True).resolve()
    if from_root is not None:
        prev_resolved = validate_safe_directory(from_root, must_exist=True).resolve()
        prev_info = _inspect_previous_root_metadata(prev_resolved, source='argument', running_pids=[])
        if prev_info is None:
            raise FileNotFoundError(f'Brak konfiguracji/danych Bridge do migracji w: {prev_resolved}')
    else:
        prev_info = detect_previous_bridge_installation(target)

    bridge_venv = _resolve_bridge_python(target)
    missing_imports = _venv_import_failures(bridge_venv, project_root=target) if bridge_venv is not None else ['venv']
    venv_needs_sync = bool(bridge_venv is None or missing_imports or _is_bridge_venv_outdated(target, bridge_venv))

    migration_preview: dict | None = None
    if prev_info is not None:
        migration_preview = migrate_previous_bridge_state(
            Path(prev_info['project_root']), target, apply=False, stop_first=False, lock_acl=lock_acl,
        )

    if not apply:
        return {
            'applied': False,
            'dry_run': True,
            'target_root': str(target),
            'target_version': read_bridge_version(target),
            'previous_installation': prev_info,
            'migration_plan': migration_preview,
            'venv_needs_sync': venv_needs_sync,
            'register_autostart': register_autostart,
            'start_bridge': start_bridge,
        }

    stop_res = stop_running_bridges()
    migration_res: dict | None = None
    if prev_info is not None:
        migration_res = migrate_previous_bridge_state(
            Path(prev_info['project_root']), target, apply=True, stop_first=False, lock_acl=lock_acl,
        )

    venv_synced = False
    if venv_needs_sync:
        install_bridge_venv(target)
        venv_synced = True

    autostart_updated = False
    bridge_started = False
    errors: list[str] = []
    launcher = target / 'tools' / 'Start-HermesBridge.ps1'
    if os.name == 'nt' and launcher.is_file() and not _has_reparse_between(target, launcher):
        ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
        if register_autostart:
            p_auto = subprocess.run(
                [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), '-RegisterAutostart'],
                cwd=str(target), capture_output=True, text=True, timeout=15, check=False, **_NO_WINDOW_KW,
            )
            if p_auto.returncode == 0:
                autostart_updated = True
            else:
                errors.append(f'autostart_failed:rc={p_auto.returncode}')
        if start_bridge:
            p_start = subprocess.run(
                [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), '-Background', '-ReplaceRunning'],
                cwd=str(target), capture_output=True, text=True, timeout=25, check=False, **_NO_WINDOW_KW,
            )
            if p_start.returncode == 0:
                bridge_started = True
            else:
                detail = (p_start.stderr or p_start.stdout or '').strip()
                errors.append(f'start_failed:rc={p_start.returncode}' + (f' ({detail})' if detail else ''))

    return {
        'applied': True,
        'dry_run': False,
        'target_root': str(target),
        'target_version': read_bridge_version(target),
        'previous_installation': prev_info,
        'stopped_pids': stop_res.get('stopped_pids', []),
        'migration': migration_res,
        'venv_synced': venv_synced,
        'autostart_updated': autostart_updated,
        'bridge_started': bridge_started,
        'errors': errors,
    }


def run_doctor(
    *,
    project_root: Path = PROJECT_ROOT,
    hermes_dir: Path | None = None,
    bridge_url: str | None = None,
) -> dict:
    plugin_src = _resolve_plugin_source(project_root)
    bridge_venv = _resolve_bridge_python(project_root)
    cfg_info = _inspect_desktop_app_config(project_root, bridge_venv)
    detected_hermes, home_source = _diagnostic_home(hermes_dir, cfg_info)
    ts_info = _detect_tailscale()
    installed_plugin = (detected_hermes / 'plugin.js') if detected_hermes is not None else None
    if installed_plugin is not None and not installed_plugin.is_file() and detected_hermes is not None:
        nested = detected_hermes / 'desktop-plugins' / 'hermes-mobile-bridge' / 'plugin.js'
        if nested.is_file():
            installed_plugin = nested
    acl_info = _check_private_dir_acl(project_root)
    backend_mode = cfg_info.get('backend_mode') or 'stock'
    stock_probe = probe_stock_hermes_gateway(detected_hermes, bridge_venv, project_root) if backend_mode == 'stock' else None

    wizard_py_ver = f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'
    if bridge_venv is not None:
        bridge_py_ok, bridge_py_ver = _probe_python_313(bridge_venv)
        py_ok = bridge_py_ok
        py_ver = bridge_py_ver or wizard_py_ver
    elif getattr(sys, 'frozen', False):
        uv_exe = _safe_which_exe(('uv.exe', 'uv')) if os.name == 'nt' else _safe_which_exe(('uv',))
        if uv_exe:
            py_ok = True
            py_ver = 'uv (Python 3.13)'
        else:
            sys_py = _system_python()
            sys_ok, sys_ver = _probe_python_313(sys_py)
            py_ok = sys_ok
            py_ver = sys_ver or 'brak Python 3.13'
    else:
        py_ok = (3, 13) <= sys.version_info[:2] < (3, 14)
        py_ver = wizard_py_ver

    missing_venv_imports = _venv_import_failures(bridge_venv, project_root=project_root) if bridge_venv is not None else []
    bridge_venv_outdated = _is_bridge_venv_outdated(project_root, bridge_venv)
    bridge_venv_ready = bool(bridge_venv is not None and py_ok and not missing_venv_imports and not bridge_venv_outdated)
    bridge_version = read_bridge_version(project_root)
    running_bridges = find_running_bridge_processes()
    previous_installation = detect_previous_bridge_installation(project_root, running_processes=running_bridges)

    raw_tls_cert = (cfg_info.get('config') or {}).get('tls_cert')
    tls_parsed = _parse_pem_x509_der(Path(str(raw_tls_cert))) if raw_tls_cert else None
    tls_expires_at = tls_parsed.get('not_after') if isinstance(tls_parsed, dict) else None
    tls_days_remaining = tls_parsed.get('days_left') if isinstance(tls_parsed, dict) else None
    tls_warning = isinstance(tls_days_remaining, int) and tls_days_remaining < 30

    checks: dict = {
        'python_version': py_ver,
        'wizard_python_version': wizard_py_ver,
        'python_ok': py_ok,
        'project_root': str(project_root),
        'bridge_version': bridge_version,
        'backend_mode': backend_mode,
        'bridge_venv_ready': bridge_venv_ready,
        'bridge_venv_outdated': bridge_venv_outdated,
        'bridge_venv_missing_imports': missing_venv_imports,
        'running_bridge_pids': [p['pid'] for p in running_bridges],
        'previous_installation': previous_installation,
        'desktop_plugin_source_present': plugin_src is not None,
        'desktop_plugin_source_path': str(plugin_src) if plugin_src is not None else None,
        'desktop_plugin_source_sha256': sha256_file(plugin_src) if plugin_src is not None else None,
        'hermes_dir': str(detected_hermes) if detected_hermes is not None else None,
        'hermes_dir_source': home_source,
        'hermes_dir_exists': bool(detected_hermes and detected_hermes.is_dir()),
        'configured_hostname': (cfg_info.get('config') or {}).get('hostname'),
        'installed_plugin_present': bool(installed_plugin and installed_plugin.is_file()),
        'stock_gateway_probe': stock_probe,
        'tailscale_cli_found': ts_info['cli_found'],
        'tailscale_detected': {'hostname': ts_info['hostname'], 'bind': ts_info['bind']},
        'desktop_app_config_present': cfg_info['present'],
        'desktop_app_config_valid': cfg_info['valid'],
        'desktop_app_config_error': cfg_info['error'],
        'tls_spki_pin': cfg_info['tls_spki_pin'],
        'tls_cert_expires_at': tls_expires_at,
        'tls_cert_days_remaining': tls_days_remaining,
        'tls_cert_warning': tls_warning,
        'private_dir_acl': acl_info,
    }
    if bridge_url:
        checks['bridge_health'] = _probe_bridge_health(bridge_url)
    checks['bridge_state'] = _bridge_connection_state(checks.get('bridge_health'), stock_probe)

    next_actions: list[str] = []
    if not checks['bridge_venv_ready']:
        if bridge_venv is not None and missing_venv_imports:
            next_actions.append(_tr('setup.act_sync_venv', mods=', '.join(missing_venv_imports)))
        else:
            next_actions.append(_tr('setup.act_create_venv'))
    if not checks['desktop_app_config_present']:
        next_actions.append(_tr('setup.act_init'))
    elif not acl_info.get('restricted', True) or not checks['desktop_app_config_valid']:
        next_actions.append(_tr('setup.act_repair'))
    if backend_mode == 'desktop_link' and not checks['installed_plugin_present']:
        if plugin_src is not None:
            next_actions.append(_tr('setup.act_install_plugin'))
        else:
            next_actions.append(_tr('setup.act_switch_stock'))
    if checks['bridge_state'] == 'waiting_for_hermes':
        next_actions.append(_tr('setup.act_start_hermes'))
    elif checks['bridge_state'] == 'unavailable':
        next_actions.append(_tr('setup.act_bridge_unavail'))
    elif checks['bridge_state'] == 'not_checked' and checks['desktop_app_config_valid']:
        cfg = cfg_info['config']
        next_actions.append(_tr('setup.act_check_conn', host=cfg['hostname'], port=cfg['port']))
    if tls_warning and checks['desktop_app_config_valid']:
        cfg = cfg_info.get('config') or {}
        host_hint = cfg.get('hostname') or '<host>.ts.net'
        next_actions.append(
            f'TLS certificate expires in {tls_days_remaining} day(s) ({tls_expires_at}); '
            f'renew with: tailscale cert {host_hint}, restart Bridge, and re-pair mobile devices (TLS pin changes)'
        )
    checks['configuration_ready'] = bool(
        checks['python_ok'] and checks['bridge_venv_ready']
        and checks['desktop_app_config_valid'] and acl_info.get('restricted', False)
    )
    checks['ready'] = checks['configuration_ready'] and checks['bridge_state'] == 'connected'
    if previous_installation is not None and (
        not checks['desktop_app_config_valid']
        or (not checks['ready'] and previous_installation.get('running_pids'))
    ):
        next_actions.insert(0, _tr('setup.act_upgrade', prev_dir=previous_installation['project_root']))
    if checks['ready']:
        checks['readiness_state'] = 'ready_for_pairing'
        checks['readiness_summary'] = _tr('setup.readiness_ready')
    elif checks['configuration_ready'] and checks['bridge_state'] == 'waiting_for_hermes':
        checks['readiness_state'] = 'waiting_for_hermes'
        checks['readiness_summary'] = _tr('setup.readiness_waiting')
    elif checks['configuration_ready']:
        checks['readiness_state'] = 'config_saved_bridge_offline'
        checks['readiness_summary'] = _tr('setup.readiness_offline')
    else:
        checks['readiness_state'] = 'incomplete_config'
        checks['readiness_summary'] = _tr('setup.readiness_incomplete')
    if checks['ready'] and not next_actions:
        next_actions.append(_tr('setup.act_pair'))
    checks['next_actions'] = next_actions
    return checks


def build_sdk_config_line(
    *,
    hostname: str,
    port: int,
    expected_profile_id: str,
    mutations_enabled: bool = True,
    images_enabled: bool = True,
    channel_gates: dict[str, bool] | None = None,
) -> str:
    payload = {
        'url': f'wss://{hostname}:{port}/desktop/sdk',
        'profile': 'default',
        'runtime_policy': 'canonical-home-v1',
        'expected_profile_id': expected_profile_id,
        'mutations_enabled': bool(mutations_enabled),
        'images_enabled': bool(images_enabled),
        'channel_gates': dict(channel_gates or DEFAULT_CHANNEL_GATES),
    }
    return f'{SDK_CONFIG_PREFIX} {json.dumps(payload, separators=(",", ":"), ensure_ascii=False)};'


@contextlib.contextmanager
def _config_write_lock(root: Path):
    # Keep the lock file in place: unlinking it could let a new process lock a different inode.
    lock_dir = validate_safe_directory(root / '.private')
    lock_dir.mkdir(exist_ok=True)
    path = lock_dir / 'setup-init.lock'
    if _has_reparse_between(root, path) or (path.exists() and not path.is_file()):
        raise ValueError('Nieprawidłowy plik blokady konfiguracji.')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'r+b') as handle:
        entry = path.lstat()
        opened = os.fstat(handle.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or not os.path.samestat(entry, opened) or _has_reparse_between(root, path)):
            raise ValueError('Nieprawidłowy plik blokady konfiguracji.')
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise FileExistsError('Inny instalator zapisuje konfigurację. Spróbuj ponownie.') from exc
        yield


def run_init(
    *,
    project_root: Path = PROJECT_ROOT,
    hostname: str | None = None,
    bind: str | None = None,
    port: int | None = None,
    hermes_home: Path | None = None,
    backend_mode: str = 'stock',
    apply: bool = False,
    force: bool = False,
    reset_options: bool = False,
    lock_acl: bool = True,
    generate_tls: bool = False,
    install_plugin: bool = False,
) -> dict:
    if backend_mode not in ('stock', 'desktop_link'):
        raise ValueError('Nieprawidłowy tryb backend_mode (dozwolone: stock, desktop_link)')
    root = validate_safe_directory(project_root, must_exist=True).resolve()
    ts = _detect_tailscale()
    resolved_host = (hostname or ts['hostname'] or '').strip().lower().rstrip('.')
    resolved_bind = (bind or ts['bind'] or '').strip()
    if hermes_home is not None:
        resolved_home = _validate_local_hermes_home_path(hermes_home, must_exist=False)
    else:
        detected_home = detect_default_hermes_dir(strict=True)
        resolved_home = (
            detected_home
            if detected_home is not None
            else _validate_local_hermes_home_path(Path.home() / '.hermes', must_exist=False)
        )

    if not resolved_host or not _TS_HOSTNAME_RE.fullmatch(resolved_host):
        raise ValueError('Wymagana prawidłowa nazwa hosta Tailscale RFC 1123 zakończona na .ts.net (np. --hostname hermes-pc.example.ts.net)')
    ip_obj = ipaddress.ip_address(resolved_bind)
    if ip_obj.version != 4 or ip_obj not in ipaddress.ip_network('100.64.0.0/10'):
        raise ValueError('Wymagany prywatny adres IPv4 Tailscale z zakresu 100.64.0.0/10 (--bind)')

    with _config_write_lock(root) if apply else contextlib.nullcontext():
        return _configure_desktop(
            root, resolved_host, resolved_bind, resolved_home, backend_mode=backend_mode, port=port,
            apply=apply, force=force, reset_options=reset_options, lock_acl=lock_acl,
            generate_tls=generate_tls, install_plugin=install_plugin,
        )


def _configure_desktop(
    root: Path, resolved_host: str, resolved_bind: str, resolved_home: Path, *,
    backend_mode: str, port: int | None, apply: bool, force: bool, reset_options: bool,
    lock_acl: bool, generate_tls: bool, install_plugin: bool,
) -> dict:
    private_dir = root / '.private'
    data_dir = private_dir / 'bridge'
    tls_dir = private_dir / 'tls'
    tls_cert = tls_dir / f'{resolved_host}.crt'
    tls_key = tls_dir / f'{resolved_host}.key'
    gates_file = root / 'artifacts' / 'live-channel-gates.json'
    cfg_file = root / 'desktop' / 'desktop-app.json'
    py_exe = root / 'bridge' / '.venv' / 'Scripts' / 'python.exe'
    if not py_exe.is_file() and (root / 'bridge' / '.venv' / 'bin' / 'python').is_file():
        py_exe = root / 'bridge' / '.venv' / 'bin' / 'python'

    # R14-65: safely read existing config to preserve valid optional user settings & custom port on --force
    existing_cfg: dict = {}
    if cfg_file.is_file() and not _has_reparse_between(root, cfg_file):
        try:
            if cfg_file.lstat().st_size <= 16384:
                loaded = json.loads(cfg_file.read_text(encoding='utf-8'), object_pairs_hook=_json_no_dup_pairs)
                if isinstance(loaded, dict):
                    existing_cfg = loaded
        except Exception:
            existing_cfg = {}

    previous_host = existing_cfg.get('hostname')
    host_changed = isinstance(previous_host, str) and previous_host.strip().lower().rstrip('.') != resolved_host
    if reset_options:
        existing_cfg = {}
    preserved_keys: list[str] = []
    if port is None:
        ex_port = existing_cfg.get('port')
        if type(ex_port) is int and 1 <= ex_port <= 65535:
            resolved_port = ex_port
            if ex_port != 8443:
                preserved_keys.append('port')
        else:
            resolved_port = 8443
    else:
        if type(port) is bool or not (1 <= int(port) <= 65535):
            raise ValueError('Nieprawidłowy numer portu (1..65535)')
        resolved_port = int(port)

    desktop_cfg: dict = {
        'version': 1,
        'profile': 'default',
        'backend_mode': backend_mode,
        'project_root': str(root),
        'python_executable': str(py_exe),
        'server_script': str(root / 'tools' / 'desktop_port_server.py'),
        'expected_profile_id': str(resolved_home),
        'hostname': resolved_host,
        'bind': resolved_bind,
        'port': resolved_port,
        'data_dir': str(data_dir),
        'tls_cert': str(tls_cert),
        'tls_key': str(tls_key),
        'voice_enabled': True,
        'allow_mutations': True,
        'allow_images': True,
        'allow_local_exports': False,
    }
    if existing_cfg and not reset_options:
        # R15-37: preserve required boolean gates (including voice_enabled) with strict type & invariant checks.
        cand_voice = existing_cfg.get('voice_enabled')
        if type(cand_voice) is bool:
            desktop_cfg['voice_enabled'] = cand_voice
            if cand_voice is not True:
                preserved_keys.append('voice_enabled')
        cand_mut = existing_cfg.get('allow_mutations')
        cand_img = existing_cfg.get('allow_images')
        eff_mut = cand_mut if type(cand_mut) is bool else desktop_cfg['allow_mutations']
        eff_img = cand_img if type(cand_img) is bool else desktop_cfg['allow_images']
        if not (eff_img and not eff_mut):
            if type(cand_mut) is bool:
                desktop_cfg['allow_mutations'] = cand_mut
                if cand_mut is not True:
                    preserved_keys.append('allow_mutations')
            if type(cand_img) is bool:
                desktop_cfg['allow_images'] = cand_img
                if cand_img is not True:
                    preserved_keys.append('allow_images')
        cand_exp = existing_cfg.get('allow_local_exports')
        if type(cand_exp) is bool:
            desktop_cfg['allow_local_exports'] = cand_exp
            if cand_exp is not False:
                preserved_keys.append('allow_local_exports')
        for opt_key in _PRESERVABLE_OPTIONAL_CONFIG_KEYS:
            if opt_key not in existing_cfg:
                continue
            val = existing_cfg[opt_key]
            if opt_key in ('allow_cloud_voice', 'reply_media_allow_workspace', 'check_github_updates'):
                if type(val) is bool:
                    desktop_cfg[opt_key] = val
                    preserved_keys.append(opt_key)
            elif opt_key == 'reply_media_workspace_max_age_seconds':
                if type(val) is int and 60 <= val <= 86400:
                    desktop_cfg[opt_key] = val
                    preserved_keys.append(opt_key)
            elif opt_key == 'github_updates_repo':
                try:
                    desktop_cfg[opt_key] = normalize_github_repo(val)
                except ValueError:
                    continue
                preserved_keys.append(opt_key)
            elif opt_key in ('voice_studio_dir', 'apk_release_url'):
                if val is None or isinstance(val, str):
                    desktop_cfg[opt_key] = val
                    preserved_keys.append(opt_key)
    if backend_mode == 'desktop_link':
        desktop_cfg['channel_gates_file'] = str(gates_file)

    planned_steps = [
        f'create_dirs: {private_dir}, {data_dir}, {tls_dir}',
    ]
    if backend_mode == 'desktop_link':
        planned_steps.append(f'write_channel_gates: {gates_file} (if missing)')
    planned_steps.append(f'write_desktop_config: {cfg_file} (mode={backend_mode}, overwrite={force})')
    if lock_acl:
        planned_steps.append(f'lock_acl: {private_dir}')
    if generate_tls:
        planned_steps.append(f'tailscale_cert: {tls_cert} & {tls_key}')
    if install_plugin:
        plugin_target = default_plugin_install_dir(resolved_home)
        planned_steps.append(f'install_plugin: {plugin_target}')

    if not apply:
        return {
            'applied': False,
            'dry_run': True,
            'backend_mode': backend_mode,
            'desktop_config_path': str(cfg_file),
            'desktop_config_exists': cfg_file.is_file(),
            'preserved_keys': preserved_keys,
            'planned_steps': planned_steps,
            'config_preview': desktop_cfg,
        }

    if _has_reparse_between(root, cfg_file):
        raise ValueError(f'Refused symlink/reparse desktop config path: {cfg_file}')
    if cfg_file.is_file() and not force:
        raise FileExistsError(f'Plik już istnieje (użyj --force aby nadpisać): {cfg_file}')

    if host_changed and not generate_tls and not (tls_cert.is_file() and tls_key.is_file()):
        raise FileNotFoundError(
            'Brak certyfikatu lub klucza dla nowego hosta. Zaznacz „Pobierz certyfikat Tailscale HTTPS” '
            'lub uruchom init z --generate-tls. Poprzednia konfiguracja pozostała bez zmian.'
        )

    if _subtree_has_reparse(private_dir):
        raise ValueError(f'Refused symlink/reparse point under .private/: {private_dir}')
    private_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    tls_dir.mkdir(parents=True, exist_ok=True)
    acl_result = lock_private_dir_acl(root) if lock_acl else _check_private_dir_acl(root)
    if (lock_acl or generate_tls) and not acl_result.get('restricted'):
        raise RuntimeError(f"Nie udało się zabezpieczyć uprawnień .private/ przed utworzeniem kluczy TLS: {acl_result}")

    if cfg_file.is_file() and force:
        bkp_dir = private_dir / 'setup-backups'
        bkp_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        shutil.copy2(cfg_file, bkp_dir / f'desktop-app-{stamp}.json')

    if backend_mode == 'desktop_link' and not gates_file.is_file():
        gates_file.parent.mkdir(parents=True, exist_ok=True)
        gates_file.write_text(json.dumps(DEFAULT_CHANNEL_GATES, indent=2) + '\n', encoding='utf-8')

    tls_generated = False
    if generate_tls:
        ts_bin = _safe_which_exe(('tailscale.exe',) if os.name == 'nt' else ('tailscale',), _tailscale_canonical_paths())
        if not ts_bin:
            raise FileNotFoundError('Nie znaleziono CLI tailscale w PATH')
        if _has_reparse_between(root, tls_cert) or _has_reparse_between(root, tls_key):
            raise ValueError('Odrzucono ścieżkę TLS z linkiem/reparse point')
        proc = subprocess.run(
            [ts_bin, 'cert', '--cert-file', str(tls_cert), '--key-file', str(tls_key), resolved_host],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            **_NO_WINDOW_KW,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            hint = (
                ' Wskazówka: włącz MagicDNS oraz HTTPS Certificates w panelu Tailscale '
                '(https://login.tailscale.com/admin/dns) i uruchom krok ponownie.'
            )
            raise RuntimeError(f'tailscale cert nie powiódł się: {detail}{hint}')
        if not tls_cert.is_file() or not tls_key.is_file():
            raise FileNotFoundError('Tailscale nie utworzył certyfikatu i klucza dla wybranego hosta.')
        tls_generated = True
        acl_result = lock_private_dir_acl(root) if lock_acl else _check_private_dir_acl(root)
        if not acl_result.get('restricted'):
            raise RuntimeError(f"Uprawnienia .private/ nie przeszły weryfikacji po wygenerowaniu kluczy TLS: {acl_result}")

    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_link(cfg_file):
        raise ValueError(f'Refused symlink/reparse desktop config: {cfg_file}')
    tmp_cfg = cfg_file.parent / f'.desktop-app.{os.getpid()}.{secrets.token_hex(6)}.hm-init.tmp'
    try:
        with open(tmp_cfg, 'x', encoding='utf-8') as f:
            f.write(json.dumps(desktop_cfg, indent=2, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        if force:
            os.replace(tmp_cfg, cfg_file)
        elif os.name == 'nt':
            os.rename(tmp_cfg, cfg_file)  # Windows refuses to replace an existing destination.
        else:
            os.link(tmp_cfg, cfg_file)
            tmp_cfg.unlink()
    except Exception:
        if tmp_cfg.exists():
            try:
                tmp_cfg.unlink()
            except OSError:
                pass
        raise

    plugin_result = None
    if install_plugin:
        if _is_hermes_running():
            raise RuntimeError('Hermes.exe jest uruchomiony — zamknij Hermes Desktop przed instalacją wtyczki.')
        plugin_target = default_plugin_install_dir(resolved_home)
        if plugin_target is None:
            raise ValueError('Nie udało się wyznaczyć katalogu wtyczek Hermes Desktop.')
        sdk_line = build_sdk_config_line(
            hostname=resolved_host,
            port=resolved_port,
            expected_profile_id=str(resolved_home),
            channel_gates=DEFAULT_CHANNEL_GATES,
        )
        plugin_result = run_setup(
            target_dir=plugin_target,
            project_root=root,
            apply=True,
            sdk_config_line=sdk_line,
        )

    spki_pin = _compute_spki_pin(tls_cert, _resolve_bridge_python(root)) if tls_cert.is_file() else None
    return {
        'applied': True,
        'dry_run': False,
        'backend_mode': backend_mode,
        'desktop_config_path': str(cfg_file),
        'channel_gates_path': str(gates_file) if backend_mode == 'desktop_link' else None,
        'preserved_keys': preserved_keys,
        'private_dir_acl': acl_result,
        'tls_generated': tls_generated,
        'tls_spki_pin': spki_pin,
        'plugin_install': plugin_result,
    }


def run_pair(*, project_root: Path = PROJECT_ROOT) -> dict:
    root = project_root.resolve()
    py_exe = _resolve_bridge_python(root)
    if py_exe is None:
        raise FileNotFoundError('Brak bridge/.venv — najpierw utwórz środowisko Python dla Bridge.')
    cfg_info = _inspect_desktop_app_config(root, py_exe)
    cfg = cfg_info.get('config') or {}
    if not cfg_info['present']:
        raise FileNotFoundError('Brak konfiguracji PC. Uruchom .\\setup.ps1 init --interactive --generate-tls --apply')
    if cfg_info.get('error') == 'tls_cert_or_key_missing':
        raise FileNotFoundError('Brak certyfikatu lub klucza TLS. Połącz Tailscale i uruchom .\\setup.ps1 repair --apply')
    if not cfg_info['valid'] or not cfg.get('hostname'):
        reason = cfg_info.get('error') or 'invalid_hostname'
        raise FileNotFoundError(
            f'Niepoprawna konfiguracja PC ({reason}). Uruchom .\\setup.ps1 repair i popraw wskazane pola.'
        )
    hostname = str(cfg['hostname']).strip().lower()
    port = int(cfg.get('port') or 8443)
    pin = cfg_info.get('tls_spki_pin') or ''
    if not pin or not pin.startswith('sha256/'):
        raise RuntimeError(_tr('pair.no_tls_pin'))
    data_dir_path = validate_safe_directory(str(cfg.get('data_dir') or (root / '.private' / 'bridge')), must_exist=False)
    expected_data_dir = validate_safe_directory(root / '.private' / 'bridge', must_exist=False)
    if os.path.normcase(str(data_dir_path)) != os.path.normcase(str(expected_data_dir)):
        raise ValueError(f'Odrzucono obce data_dir w desktop-app.json: {data_dir_path}')
    data_dir = str(data_dir_path)
    env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONSTARTUP'}}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run(
        [str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli', '--data-dir', data_dir, 'pair', '--trusted'],
        cwd=str(root / 'bridge'),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        **_NO_WINDOW_KW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'Nie udało się wygenerować zaproszenia: {(proc.stderr or proc.stdout).strip()}')
    issued = json.loads(proc.stdout.strip())
    token = issued['pair_token']
    endpoint = f'https://{hostname}:{port}'
    pair_uri = (
        'hermes-mobile://pair?'
        + urllib.parse.urlencode({'endpoint': endpoint, 'pin': pin, 'pair_token': token})
    )
    return {
        'endpoint': endpoint,
        'tls_pin': pin,
        'pair_token': token,
        'expires_in': issued.get('expires_in', 120),
        'pair_uri': pair_uri,
        'next_steps': [
            '1. Na telefonie w Hermes Mobile zeskanuj/wklej powyższy link (lub wpisz Endpoint, Pin TLS i Kod).',
            f'2. Odczytaj oczekujący PAIRING_ID / DEVICE_ID i FINGERPRINT: & "{py_exe}" -m hermes_mobile_bridge.cli --data-dir "{data_dir}" status',
            f'3. Po weryfikacji odcisku zatwierdź urządzenie: & "{py_exe}" -m hermes_mobile_bridge.cli --data-dir "{data_dir}" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>',
            f'4. (Opcjonalnie — pełny dostęp do wszystkich obecnych i przyszłych profili poza profilem domyślnym): & "{py_exe}" -m hermes_mobile_bridge.cli --data-dir "{data_dir}" grant-local-profiles <DEVICE_ID>',
        ],
    }


def run_apk_qr(*, project_root: Path = PROJECT_ROOT) -> dict:
    """Mint a 2-minute one-time Tailscale HTTPS APK bootstrap URL for phone QR installation."""
    root = project_root.resolve()
    py_exe = _resolve_bridge_python(root)
    if py_exe is None:
        raise FileNotFoundError('Brak bridge/.venv — najpierw utwórz środowisko Python dla Bridge.')
    cfg_info = _inspect_desktop_app_config(root, py_exe)
    cfg = cfg_info.get('config') or {}
    if not cfg_info['present'] or not cfg_info['valid'] or not cfg.get('hostname'):
        raise FileNotFoundError('Brak poprawnego desktop/desktop-app.json — uruchom najpierw konfigurację PC.')
    hostname = str(cfg['hostname']).strip().lower()
    port = int(cfg.get('port') or 8443)
    ota_dir = validate_safe_directory(resolve_ota_directory(root), must_exist=True)
    data_dir_path = validate_safe_directory(str(cfg.get('data_dir') or (root / '.private' / 'bridge')), must_exist=False)
    expected_data_dir = validate_safe_directory(root / '.private' / 'bridge', must_exist=False)
    if os.path.normcase(str(data_dir_path)) != os.path.normcase(str(expected_data_dir)):
        raise ValueError(f'Odrzucono obce data_dir w desktop-app.json: {data_dir_path}')
    env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONSTARTUP'}}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    cli_cmd = [
        str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli',
        '--data-dir', str(data_dir_path),
        'issue-apk-qr',
        '--max-uses', '1',
        '--ota-dir', str(ota_dir),
    ]
    proc = subprocess.run(
        cli_cmd,
        cwd=str(root / 'bridge'),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        **_NO_WINDOW_KW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'Nie udało się wygenerować linku APK: {(proc.stderr or proc.stdout).strip()}')
    issued = json.loads(proc.stdout.strip())
    token = issued['token']
    apk_url = f'https://{hostname}:{port}/mobile/v1/bootstrap-apk?' + urllib.parse.urlencode({'t': token})
    return {
        'apk_url': apk_url,
        'expires_in': issued.get('expires_in', 120),
        'max_uses': issued.get('max_uses', 1),
        'version_name': issued.get('version_name', ''),
        'version_code': issued.get('version_code', 0),
        'apk_sha256': issued.get('apk_sha256', ''),
    }


def run_setup(
    *,
    target_dir: Path,
    backup_root: Path | None = None,
    project_root: Path = PROJECT_ROOT,
    apply: bool = False,
    sdk_config_line: str | None = None,
) -> dict:
    target = validate_safe_directory(target_dir, must_exist=False)
    plugin_src = _resolve_plugin_source(project_root)
    if plugin_src is None:
        raise FileNotFoundError(
            f'Brak źródeł starszej wtyczki Desktop (desktop/plugin.js) w {project_root}. '
            'Hermes Mobile używa trybu Stock zero-patch — uruchom .\\setup.ps1 init --force --apply.'
        )

    plugin_bytes = plugin_src.read_bytes()
    if sdk_config_line:
        prefix_bytes = SDK_CONFIG_PREFIX.encode('utf-8')
        if plugin_bytes.startswith(prefix_bytes):
            nl = plugin_bytes.find(b'\n')
            plugin_bytes = b'' if nl == -1 else plugin_bytes[nl + 1:]
        plugin_bytes = (sdk_config_line.strip() + '\n').encode('utf-8') + plugin_bytes

    planned: list[tuple[str, bytes]] = [
        ('plugin.js', plugin_bytes),
        (
            'hermes-mobile.setup.json',
            json.dumps(
                {
                    'schema_version': 1,
                    'installer': 'hermes-mobile-setup',
                    'plugin_sha256': hashlib.sha256(plugin_bytes).hexdigest(),
                    'requires_manual_desktop_restart': True,
                },
                indent=2,
            ).encode('utf-8'),
        ),
    ]
    for rel_name, _ in planned:
        if rel_name in FORBIDDEN_TARGET_NAMES or '/' in rel_name or '\\' in rel_name or '..' in rel_name:
            raise ValueError(f'Refused unsafe target filename: {rel_name}')

    operations = []
    for rel_name, payload in planned:
        dest = target / rel_name
        operations.append({
            'rel_path': rel_name,
            'target': str(dest),
            'existed_before': dest.is_file(),
            'new_sha256': hashlib.sha256(payload).hexdigest(),
        })

    if not apply:
        return {
            'applied': False,
            'dry_run': True,
            'target_dir': str(target),
            'operations': operations,
        }

    b_root = backup_root if backup_root is not None else (project_root / '.private' / 'setup-backups')
    b_root = validate_safe_directory(b_root, must_exist=False)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    backup_dir = b_root / f'setup-{stamp}'
    backup_files_dir = backup_dir / 'files'
    backup_files_dir.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)

    # Pre-validate all destinations, copy backups, and write manifest atomically BEFORE mutating target files.
    installed_records = []
    for rel_name, payload in planned:
        dest = target / rel_name
        if _is_reparse_or_link(dest):
            raise ValueError(f'Refused symlink/reparse target: {dest}')
        existed = dest.is_file()
        original_sha = None
        backup_rel = None
        if existed:
            original_sha = sha256_file(dest)
            backup_rel = f'files/{rel_name}'
            shutil.copy2(dest, backup_dir / backup_rel)
        installed_records.append({
            'rel_path': rel_name,
            'existed_before': existed,
            'original_sha256': original_sha,
            'backup_file': backup_rel,
            'installed_sha256': hashlib.sha256(payload).hexdigest(),
        })

    manifest = {
        'schema_version': 1,
        'created_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        'target_dir': str(target),
        'installed_files': installed_records,
    }
    manifest_tmp = backup_dir / f'.manifest.{os.getpid()}.{secrets.token_hex(4)}.tmp'
    with open(manifest_tmp, 'x', encoding='utf-8') as mf:
        mf.write(json.dumps(manifest, indent=2))
        mf.flush()
        os.fsync(mf.fileno())
    os.replace(manifest_tmp, backup_dir / 'manifest.json')

    for rel_name, payload in planned:
        dest = target / rel_name
        if _is_reparse_or_link(dest):
            raise ValueError(f'Refused symlink/reparse target: {dest}')
        tmp = target / f'.{rel_name}.{os.getpid()}.{secrets.token_hex(6)}.hm-setup.tmp'
        try:
            with open(tmp, 'xb') as out_f:
                out_f.write(payload)
            os.replace(tmp, dest)
        except Exception:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise
        written_sha = sha256_file(dest)
        expected_sha = hashlib.sha256(payload).hexdigest()
        if written_sha != expected_sha:
            raise RuntimeError(f'SHA-256 verification failed after writing {dest}')
    return {
        'applied': True,
        'dry_run': False,
        'target_dir': str(target),
        'backup_dir': str(backup_dir),
        'installed_files': installed_records,
        'restart_note': 'Zainstalowano czysto. Wykonaj jednorazowy reczny restart Hermes Desktop (instalator nie zabija procesow).',
    }


def run_rollback(*, backup_dir: Path, apply: bool = False, force: bool = False) -> dict:
    if apply and _is_hermes_running():
        raise RuntimeError('Hermes.exe jest uruchomiony — zamknij Hermes Desktop przed wykonaniem rollbacku.')
    bdir = validate_safe_directory(backup_dir, must_exist=True)
    manifest_path = bdir / 'manifest.json'
    if _is_reparse_or_link(manifest_path):
        raise ValueError(f'Refused symlink/reparse backup manifest: {manifest_path}')
    if not manifest_path.is_file():
        raise FileNotFoundError(f'Missing backup manifest: {manifest_path}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('schema_version') != 1:
        raise ValueError('Unsupported backup manifest schema')
    target = validate_safe_directory(manifest['target_dir'], must_exist=False)
    records = manifest.get('installed_files', [])

    files_dir = bdir / 'files'
    if _is_reparse_or_link(files_dir):
        raise ValueError(f'Refused symlink/reparse backup files dir: {files_dir}')
    files_root = files_dir.resolve()
    actions = []
    for rec in records:
        rel_name = rec['rel_path']
        if (
            rel_name in FORBIDDEN_TARGET_NAMES
            or rel_name not in ALLOWED_ROLLBACK_FILENAMES
            or '/' in rel_name
            or '\\' in rel_name
            or '..' in rel_name
        ):
            raise ValueError(f'Unsafe rel_path in manifest: {rel_name}')
        existed_before = rec.get('existed_before')
        if not isinstance(existed_before, bool):
            raise ValueError(f'Invalid existed_before flag in manifest for {rel_name}')
        dest = target / rel_name
        if _is_reparse_or_link(dest):
            raise ValueError(f'Refused symlink/reparse rollback destination: {dest}')
        expected_installed_sha = rec.get('installed_sha256')
        if not force and dest.is_file():
            if not isinstance(expected_installed_sha, str) or not _SHA256_HEX_RE.fullmatch(expected_installed_sha):
                raise ValueError(f'Missing or invalid installed_sha256 in manifest for {rel_name}')
            actual_sha = sha256_file(dest)
            if actual_sha != expected_installed_sha:
                raise ValueError(
                    f'Refusing rollback for locally modified file {rel_name} '
                    f'(expected {expected_installed_sha}, found {actual_sha}); pass force=True to override'
                )
        if existed_before:
            raw_bf = str(rec.get('backup_file') or '')
            if not raw_bf or Path(raw_bf).is_absolute() or '..' in Path(raw_bf).parts:
                raise ValueError(f'Unsafe backup_file in manifest: {raw_bf}')
            raw_bf_path = bdir / raw_bf
            if _has_reparse_between(bdir, raw_bf_path):
                raise ValueError(f'Symlink/reparse backup payload refused: {raw_bf}')
            backup_file = raw_bf_path.resolve()
            if files_root not in backup_file.parents:
                raise ValueError(f'Backup payload escapes backup files root: {raw_bf}')
            if not backup_file.is_file():
                raise FileNotFoundError(f'Missing backup payload: {backup_file}')
            if sha256_file(backup_file) != rec.get('original_sha256'):
                raise ValueError(f'Corrupted backup payload for {rel_name}')
            actions.append({'rel_path': rel_name, 'action': 'restore', 'target': str(dest)})
        else:
            actions.append({'rel_path': rel_name, 'action': 'remove', 'target': str(dest)})

    if not apply:
        return {'applied': False, 'dry_run': True, 'target_dir': str(target), 'actions': actions}

    for rec in records:
        rel_name = rec['rel_path']
        dest = target / rel_name
        if _is_reparse_or_link(dest):
            raise ValueError(f'Refused symlink/reparse rollback destination: {dest}')
        if not force and dest.is_file():
            expected_installed_sha = rec.get('installed_sha256')
            if sha256_file(dest) != expected_installed_sha:
                raise ValueError(f'Refusing rollback for locally modified file {rel_name}; pass force=True to override')
        if rec['existed_before']:
            raw_bf_path = bdir / rec['backup_file']
            if _has_reparse_between(bdir, raw_bf_path):
                raise ValueError(f'Symlink/reparse backup payload refused: {rec["backup_file"]}')
            backup_file = raw_bf_path.resolve()
            payload = backup_file.read_bytes()
            if hashlib.sha256(payload).hexdigest() != rec['original_sha256']:
                raise ValueError(f'Corrupted backup payload for {rel_name}')
            target.mkdir(parents=True, exist_ok=True)
            tmp = target / f'.{rel_name}.{os.getpid()}.{secrets.token_hex(4)}.hm-rollback.tmp'
            try:
                with open(tmp, 'xb') as out_f:
                    out_f.write(payload)
                    out_f.flush()
                    os.fsync(out_f.fileno())
                if sha256_file(tmp) != rec['original_sha256']:
                    raise RuntimeError(f'Rollback staging verification failed for {dest}')
                os.replace(tmp, dest)
            except Exception:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                raise
        elif dest.is_file():
            dest.unlink()

    return {'applied': True, 'dry_run': False, 'target_dir': str(target), 'actions': actions}


def _inspect_staging_usage(db_path: Path | None) -> dict | None:
    """Read-only inspection of Bridge staging quota usage (R14-27)."""
    if db_path is None or _is_reparse_or_link(db_path) or not db_path.is_file():
        return None
    try:
        import sqlite3
        con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
        try:
            has_art = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts'").fetchone()
            if not has_art:
                return {'total_files': 0, 'total_bytes': 0, 'staged_files': 0, 'submitted_files': 0, 'quota_files': 100, 'quota_bytes': 100 * 1024 * 1024}
            tot_f, tot_b = con.execute('SELECT COUNT(*), COALESCE(SUM(size),0) FROM artifacts').fetchone()
            st_f = con.execute("SELECT COUNT(*) FROM artifacts WHERE lifecycle='staged'").fetchone()[0]
            sub_f = con.execute("SELECT COUNT(*) FROM artifacts WHERE lifecycle='submitted'").fetchone()[0]
            return {
                'total_files': int(tot_f or 0),
                'total_bytes': int(tot_b or 0),
                'staged_files': int(st_f or 0),
                'submitted_files': int(sub_f or 0),
                'quota_files': 100,
                'quota_bytes': 100 * 1024 * 1024,
            }
        finally:
            con.close()
    except Exception:
        return None


def run_status(*, backup_root: Path | None = None, project_root: Path = PROJECT_ROOT) -> dict:
    raw_b_root = backup_root if backup_root is not None else (project_root / '.private' / 'setup-backups')
    b_root = validate_safe_directory(raw_b_root, must_exist=False)
    backups = []
    config_backups = []
    if b_root.is_dir():
        for entry in sorted(b_root.iterdir(), reverse=True):
            if _is_reparse_or_link(entry):
                continue
            if entry.is_file() and entry.name.startswith('desktop-app-') and entry.suffix == '.json':
                config_backups.append(str(entry))
                continue
            manifest_path = entry / 'manifest.json'
            if _is_reparse_or_link(manifest_path):
                continue
            if entry.is_dir() and manifest_path.is_file():
                try:
                    data = json.loads(manifest_path.read_text(encoding='utf-8'))
                    backups.append({
                        'backup_dir': str(entry),
                        'created_at': data.get('created_at'),
                        'target_dir': data.get('target_dir'),
                        'file_count': len(data.get('installed_files', [])),
                    })
                except Exception:
                    continue
    staging_usage = _inspect_staging_usage(project_root / '.private' / 'bridge' / 'metadata.sqlite3')
    return {
        'backup_root': str(b_root),
        'backups': backups,
        'config_backups': config_backups,
        'staging_usage': staging_usage,
    }


_REQUIRED_VENV_IMPORTS = ('fastapi', 'uvicorn', 'httpx', 'cryptography', 'python_multipart',
                          'websockets', 'pydantic', 'starlette')


def _chk(cid: str, category: str, status: str, title: str, detail: str, fix_hint: str = '', auto_fixable: bool = False) -> dict:
    return {
        'id': cid, 'category': category, 'status': status, 'title': title,
        'detail': detail, 'fix_hint': fix_hint, 'auto_fixable': bool(auto_fixable),
    }


def _tailscale_status() -> dict:
    ts_bin = _safe_which_exe(('tailscale.exe',) if os.name == 'nt' else ('tailscale',), _tailscale_canonical_paths())
    if not ts_bin:
        return {'cli_found': False}
    try:
        proc = subprocess.run([ts_bin, 'status', '--json'], capture_output=True, timeout=5, check=False, **_NO_WINDOW_KW)
        if not proc.stdout:
            return {'cli_found': True, 'running': False, 'backend_state': 'Unknown'}
        data = json.loads(proc.stdout.decode('utf-8', errors='replace'))
        self_node = data.get('Self') or {}
        dns = str(self_node.get('DNSName') or '').rstrip('.').lower()
        bind = None
        for raw_ip in self_node.get('TailscaleIPs') or []:
            try:
                ip_obj = ipaddress.ip_address(str(raw_ip))
                if ip_obj.version == 4 and ip_obj in ipaddress.ip_network('100.64.0.0/10'):
                    bind = str(ip_obj)
                    break
            except ValueError:
                continue
        state = str(data.get('BackendState') or 'Unknown')
        return {
            'cli_found': True, 'running': state == 'Running', 'backend_state': state,
            'hostname': dns if _TS_HOSTNAME_RE.fullmatch(dns) else None, 'bind': bind,
        }
    except Exception:
        return {'cli_found': True, 'running': False, 'backend_state': 'Unknown'}


def _read_cert_info(cert_path: Path, bridge_python: Path | None) -> dict | None:
    _ = bridge_python
    parsed = _parse_pem_x509_der(cert_path)
    if parsed is None:
        return None
    return {
        'not_after': parsed['not_after'],
        'days_left': parsed['days_left'],
        'san': parsed['san'],
    }


def _find_venv_site_packages(bridge_python: Path) -> Path | None:
    venv_root = bridge_python.parent.parent
    if _is_reparse_or_link(venv_root):
        return None
    win_sp = venv_root / 'Lib' / 'site-packages'
    if win_sp.is_dir() and not _is_reparse_or_link(win_sp):
        return win_sp
    lib_dir = venv_root / 'lib'
    if lib_dir.is_dir() and not _is_reparse_or_link(lib_dir):
        for cand in sorted(lib_dir.glob('python*/site-packages')):
            if cand.is_dir() and not _is_reparse_or_link(cand):
                return cand
    return None


def _has_bridge_package_in_site_packages(sp: Path, project_root: Path | None = None) -> bool:
    """Check whether hermes_mobile_bridge is installed or registered via a safe .pth file."""
    direct_pkg = sp / 'hermes_mobile_bridge'
    if not _is_reparse_or_link(direct_pkg) and (direct_pkg / '__init__.py').is_file():
        return True
    expected_src: Path | None = None
    if project_root is not None:
        raw_src = project_root / 'bridge' / 'src'
        if not _has_reparse_between(project_root, raw_src) and raw_src.is_dir():
            try:
                expected_src = raw_src.resolve()
            except OSError:
                expected_src = None
    for pth in sorted(sp.glob('*.pth')):
        try:
            st = pth.lstat()
            if _is_reparse_or_link(pth) or not stat.S_ISREG(st.st_mode) or st.st_size > 16384:
                continue
            raw_lines = pth.read_text(encoding='utf-8-sig', errors='replace').splitlines()
        except OSError:
            continue
        for raw_line in raw_lines:
            line = raw_line.strip()
            if not line or line.startswith('#') or line.startswith(('import ', 'import\t')):
                continue
            cand = Path(line)
            if not cand.is_absolute():
                cand = sp / cand
            if _is_unc_or_device(cand) or _is_reparse_or_link(cand):
                continue
            pkg_dir = cand / 'hermes_mobile_bridge'
            if _is_reparse_or_link(pkg_dir) or not (pkg_dir / '__init__.py').is_file():
                continue
            if expected_src is not None:
                try:
                    if cand.resolve() != expected_src:
                        continue
                except OSError:
                    continue
            return True
    return False


def _runtime_pin_failures(sp: Path, project_root: Path) -> list[str]:
    """Inspect the locked distributions without importing or executing the selected environment."""
    lock = project_root / 'bridge' / 'requirements-runtime.lock'
    try:
        if _has_reparse_between(project_root, lock) or not lock.is_file() or lock.stat().st_size > 1024 * 1024:
            return [lock.name]
        pins = re.findall(r'^([a-zA-Z0-9_.-]+)==([a-zA-Z0-9_.+-]+)(?=\s|$)',
                          lock.read_text(encoding='utf-8-sig'), re.MULTILINE)
    except (OSError, UnicodeError):
        return [lock.name]
    if not pins:
        return [lock.name]
    installed = {}
    for info in sp.glob('*.dist-info'):
        metadata = info / 'METADATA'
        try:
            if _is_reparse_or_link(info) or _is_reparse_or_link(metadata) or not metadata.is_file():
                continue
            with metadata.open('rb') as stream:
                headers = stream.read(65536).decode('utf-8', errors='replace').splitlines()
        except OSError:
            continue
        fields = {}
        for header in headers:
            if not header:
                break
            key, _, value = header.partition(':')
            fields[key.lower()] = value.strip()
            if 'name' in fields and 'version' in fields:
                break
        if 'name' in fields and 'version' in fields:
            name = re.sub(r'[-_.]+', '-', fields['name']).lower()
            installed.setdefault(name, set()).add(fields['version'])
    return [name for name, version in pins
            if installed.get(re.sub(r'[-_.]+', '-', name).lower()) != {version}]


def _venv_import_failures(bridge_python: Path, *, project_root: Path | None = None) -> list[str]:
    """Read-only site-packages inspection without executing project .venv code."""
    sp = _find_venv_site_packages(bridge_python)
    if sp is None:
        return [*_REQUIRED_VENV_IMPORTS, 'hermes_mobile_bridge']
    missing: list[str] = []
    for mod in _REQUIRED_VENV_IMPORTS:
        has_pkg = (sp / mod / '__init__.py').is_file()
        has_mod = (sp / f'{mod}.py').is_file()
        has_ext = any(sp.glob(f'{mod}.*.pyd')) or any(sp.glob(f'{mod}.*.so'))
        if not (has_pkg or has_mod or has_ext):
            missing.append(mod)
    if project_root is not None:
        for name in _runtime_pin_failures(sp, project_root):
            if name.replace('-', '_') not in missing:
                missing.append(name)
    if not _has_bridge_package_in_site_packages(sp, project_root=project_root):
        missing.append('hermes_mobile_bridge')
    return missing


def install_bridge_venv(project_root: Path, venv_py: Path | None = None) -> Path:
    """Create/repair bridge/.venv with frozen lockfile / hash-pinned wheels."""
    root = validate_safe_directory(project_root, must_exist=True)
    bridge_dir = root / 'bridge'
    venv_dir = bridge_dir / '.venv'
    if _has_reparse_between(root, venv_dir):
        raise ValueError(f'Refused symlink/reparse venv path: {venv_dir}')
    clean_env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONSTARTUP'}}
    clean_env['PYTHONDONTWRITEBYTECODE'] = '1'
    uv_bin = _safe_which_exe(('uv.exe',) if os.name == 'nt' else ('uv',))
    uv_lock = bridge_dir / 'uv.lock'
    if uv_bin and not _is_reparse_or_link(uv_lock) and uv_lock.is_file():
        subprocess.run(
            [uv_bin, 'sync', '--frozen', '--no-dev', '--python', '3.13'],
            cwd=str(bridge_dir),
            env=clean_env,
            check=True,
            timeout=900,
            **_NO_WINDOW_KW,
        )
        py = _resolve_bridge_python(root)
        if py is None:
            raise RuntimeError('uv sync completed but bridge/.venv python not found')
        ok_py, ver_py = _probe_python_313(py)
        if not ok_py:
            raise RuntimeError(f'bridge/.venv używa Pythona {ver_py or "nieznanego"} zamiast wymaganego 3.13')
        _write_bridge_venv_lock_stamp(root)
        return py
    py = venv_py or _resolve_bridge_python(root)
    if py is None:
        base_py = _system_python()
        if not base_py:
            raise FileNotFoundError('Nie znaleziono Pythona 3.13 w PATH')
        subprocess.run(
            [*_python_313_cmd_prefix(base_py), '-I', '-B', '-m', 'venv', str(venv_dir)],
            cwd=str(bridge_dir),
            env=clean_env,
            check=True,
            timeout=300,
            **_NO_WINDOW_KW,
        )
        py = _resolve_bridge_python(root)
        if py is None:
            raise RuntimeError('Nie udało się utworzyć bridge/.venv')
        ok_py, ver_py = _probe_python_313(py)
        if not ok_py:
            raise RuntimeError(
                f'Środowisko bridge/.venv używa Pythona {ver_py or "nieznanego"} zamiast wymaganego 3.13 — usuń bridge/.venv i uruchom instalację ponownie.'
            )
    # R14-61: Always verify Python 3.13 BEFORE the offline .pth fast-path.
    ok_py, ver_py = _probe_python_313(py)
    if not ok_py:
        raise RuntimeError(
            f'Środowisko bridge/.venv używa Pythona {ver_py or "nieznanego"} zamiast wymaganego 3.13 — usuń bridge/.venv i uruchom instalację ponownie.'
        )
    if py is not None and _venv_import_failures(py, project_root=root) == ['hermes_mobile_bridge'] and (bridge_dir / 'src' / 'hermes_mobile_bridge' / '__init__.py').is_file():
        sp = _find_venv_site_packages(py)
        if sp is None:
            raise RuntimeError('Nie znaleziono katalogu site-packages w bridge/.venv')
        pth_file = sp / 'hermes_mobile_bridge.pth'
        if _is_reparse_or_link(pth_file):
            raise ValueError(f'Refused symlink/reparse pth file: {pth_file}')
        pth_file.write_text(str((bridge_dir / 'src').resolve()) + '\n', encoding='utf-8')
        _write_bridge_venv_lock_stamp(root)
        return py
    lock_file = bridge_dir / 'requirements-runtime.lock'
    if not lock_file.is_file() or _is_reparse_or_link(lock_file):
        raise FileNotFoundError(f'Brak pliku blokady zależności: {lock_file}')
    subprocess.run(
        [
            str(py), '-I', '-B', '-m', 'pip', 'install', '-q',
            '--require-hashes', '--only-binary=:all:', '--no-deps',
            '-r', str(lock_file),
        ],
        cwd=str(bridge_dir),
        env=clean_env,
        check=True,
        timeout=900,
        **_NO_WINDOW_KW,
    )
    sp = _find_venv_site_packages(py)
    if sp is None:
        raise RuntimeError('Nie znaleziono katalogu site-packages w bridge/.venv')
    pth_file = sp / 'hermes_mobile_bridge.pth'
    if _is_reparse_or_link(pth_file):
        raise ValueError(f'Refused symlink/reparse pth file: {pth_file}')
    pth_file.write_text(str((bridge_dir / 'src').resolve()) + '\n', encoding='utf-8')
    _write_bridge_venv_lock_stamp(root)
    return py


def run_repair_audit(*, project_root: Path = PROJECT_ROOT, hermes_dir: Path | None = None) -> dict:
    """Read-only deep diagnostics: files, venv, Tailscale, TLS, plugin, DB, Bridge."""
    root = project_root
    checks: list[dict] = []
    bridge_py = _resolve_bridge_python(root)
    cfg_info = _inspect_desktop_app_config(root, bridge_py)
    cfg = cfg_info.get('config') or {}
    backend_mode = cfg_info.get('backend_mode') or 'stock'

    # 1. Repo files
    gates_raw = str(cfg['channel_gates_file']) if cfg.get('channel_gates_file') else ''
    gates_path = Path(gates_raw) if gates_raw else (root / 'artifacts' / 'live-channel-gates.json')
    required_files = [
        (root / 'tools' / 'desktop_port_server.py', 'tools/desktop_port_server.py'),
        (root / 'bridge' / 'pyproject.toml', 'bridge/pyproject.toml'),
    ]
    if backend_mode == 'desktop_link':
        required_files.append((root / 'desktop' / 'plugin.js', 'desktop/plugin.js'))
        required_files.append((gates_path, 'channel_gates_file'))
    missing_files = [label for path, label in required_files if _is_unc_or_device(path) or not path.is_file()]
    if not missing_files:
        checks.append(_chk('repo_files', _tr('chk.cat_repo'), 'ok', _tr('chk.title_repo'), _tr('chk.repo_ok')))
    else:
        only_gates = missing_files == ['channel_gates_file']
        checks.append(_chk('repo_files', _tr('chk.cat_repo'), 'error' if not only_gates else 'warn', _tr('chk.title_repo'),
                           _tr('chk.repo_missing', files=', '.join(missing_files)),
                           _tr('chk.repo_hint_redownload') if not only_gates else _tr('chk.repo_hint_gates'),
                           only_gates))

    # 2. Bridge venv (R14-61: check Python 3.13 in repair just like doctor)
    if bridge_py is None:
        checks.append(_chk('bridge_venv', _tr('chk.cat_python'), 'error', _tr('chk.title_venv'), _tr('chk.venv_missing'),
                           _tr('chk.venv_missing_hint'), True))
    else:
        py_ok, py_ver = _probe_python_313(bridge_py)
        if not py_ok:
            uv_can_fix = bool(
                _safe_which_exe(('uv.exe',) if os.name == 'nt' else ('uv',))
                and (root / 'bridge' / 'uv.lock').is_file()
            )
            checks.append(_chk(
                'bridge_venv', _tr('chk.cat_python'), 'error', _tr('chk.title_venv'),
                _tr('chk.venv_bad_py', ver=py_ver or _tr('common.unknown')),
                _tr('chk.venv_bad_py_hint'),
                uv_can_fix,
            ))
        else:
            missing_mods = _venv_import_failures(bridge_py, project_root=root)
            if missing_mods:
                checks.append(_chk('bridge_venv', _tr('chk.cat_python'), 'error', _tr('chk.title_venv'),
                                   _tr('chk.venv_missing_mods', mods=', '.join(missing_mods)),
                                   _tr('chk.venv_missing_mods_hint'), True))
            else:
                checks.append(_chk('bridge_venv', _tr('chk.cat_python'), 'ok', _tr('chk.title_venv'), _tr('chk.venv_ok', ver=py_ver)))

    # 3. ACL
    acl = _check_private_dir_acl(root)
    if not acl.get('present'):
        checks.append(_chk('private_acl', _tr('chk.cat_sec'), 'warn', _tr('chk.title_acl'), _tr('chk.acl_missing'),
                           _tr('chk.acl_missing_hint'), True))
    elif acl.get('restricted'):
        checks.append(_chk('private_acl', _tr('chk.cat_sec'), 'ok', _tr('chk.title_acl'), _tr('chk.acl_ok')))
    else:
        checks.append(_chk('private_acl', _tr('chk.cat_sec'), 'error', _tr('chk.title_acl'),
                           _tr('chk.acl_broad', principals=', '.join(acl.get('broad_principals') or ['?'])),
                           _tr('chk.acl_broad_hint'), True))

    # 4. Tailscale
    ts = _tailscale_status()
    if not ts.get('cli_found'):
        checks.append(_chk('tailscale', _tr('chk.cat_ts'), 'error', _tr('chk.title_ts'), _tr('chk.ts_missing'),
                           _tr('chk.ts_missing_hint')))
    elif not ts.get('running'):
        checks.append(_chk('tailscale', _tr('chk.cat_ts'), 'error', _tr('chk.title_ts'),
                           _tr('chk.ts_not_running', state=ts.get('backend_state')),
                           _tr('chk.ts_not_running_hint')))
    elif not ts.get('hostname'):
        checks.append(_chk('tailscale', _tr('chk.cat_ts'), 'warn', _tr('chk.title_ts'), _tr('chk.ts_no_magicdns'),
                           _tr('chk.ts_no_magicdns_hint')))
    else:
        detail = f"{ts['hostname']} ({ts.get('bind')})"
        mismatch = []
        if cfg and cfg.get('hostname') and str(cfg['hostname']).lower() != ts['hostname']:
            mismatch.append('hostname')
        if cfg and cfg.get('bind') and ts.get('bind') and cfg['bind'] != ts['bind']:
            mismatch.append('IP')
        if mismatch:
            checks.append(_chk('tailscale', _tr('chk.cat_ts'), 'warn', _tr('chk.title_ts'),
                               _tr('chk.ts_mismatch', detail=detail, fields='/'.join(mismatch)),
                               _tr('chk.ts_mismatch_hint')))
        else:
            checks.append(_chk('tailscale', _tr('chk.cat_ts'), 'ok', _tr('chk.title_ts'), detail))

    # 5. TLS cert
    cert_raw = str(cfg.get('tls_cert') or '')
    key_raw = str(cfg.get('tls_key') or '')
    cert_path = Path(cert_raw) if cert_raw and not _is_unc_or_device(cert_raw) else None
    key_path = Path(key_raw) if key_raw and not _is_unc_or_device(key_raw) else None
    if not cfg:
        checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'warn', _tr('chk.title_tls'), _tr('chk.tls_no_cfg'),
                           _tr('chk.tls_no_cfg_hint')))
    elif not (cert_path and not _is_reparse_or_link(cert_path) and cert_path.is_file() and key_path and not _is_reparse_or_link(key_path) and key_path.is_file()):
        checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'error', _tr('chk.title_tls'), _tr('chk.tls_missing'),
                           _tr('chk.tls_missing_hint'),
                           bool(ts.get('running'))))
    else:
        info = _read_cert_info(cert_path, bridge_py)
        if info is None:
            checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'warn', _tr('chk.title_tls'), _tr('chk.tls_unreadable'),
                               _tr('chk.tls_unreadable_hint')))
        elif info['days_left'] < 0:
            checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'error', _tr('chk.title_tls'), _tr('chk.tls_expired'),
                               _tr('chk.tls_expired_hint'), bool(ts.get('running'))))
        elif str(cfg.get('hostname') or '') not in info['san']:
            checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'error', _tr('chk.title_tls'),
                               _tr('chk.tls_san_mismatch'),
                               _tr('chk.tls_san_mismatch_hint'), bool(ts.get('running'))))
        elif info['days_left'] < 14:
            checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'warn', _tr('chk.title_tls'),
                               _tr('chk.tls_expiring', days=info['days_left']), _tr('chk.tls_expired_hint'),
                               bool(ts.get('running'))))
        else:
            checks.append(_chk('tls_cert', _tr('chk.cat_tls'), 'ok', _tr('chk.title_tls'),
                               _tr('chk.tls_ok', days=info['days_left'], pin=cfg_info.get('tls_spki_pin') or _tr('common.na'))))

    # 6. Desktop config (R14-59: flag ALL validation errors, not just missing_keys/not_object)
    if not cfg_info['present']:
        checks.append(_chk('desktop_config', _tr('chk.cat_cfg'), 'error', 'desktop/desktop-app.json', _tr('chk.cfg_missing'),
                           _tr('chk.tls_no_cfg_hint')))
    elif not cfg or (cfg_info.get('error') and cfg_info.get('error') != 'tls_cert_or_key_missing'):
        err_code = cfg_info.get('error') or 'invalid_fields'
        hint = (
            _tr('chk.cfg_hint_stock')
            if str(err_code).startswith('invalid_backend_mode')
            else _tr('chk.cfg_hint_overwrite')
        )
        checks.append(_chk('desktop_config', _tr('chk.cat_cfg'), 'error', 'desktop/desktop-app.json',
                           _tr('chk.cfg_invalid', err=err_code), hint))
    else:
        bad_paths = [k for k in ('python_executable', 'server_script', 'channel_gates_file')
                     if cfg.get(k) and (_is_unc_or_device(str(cfg[k])) or not Path(str(cfg[k])).exists())]
        if bad_paths:
            checks.append(_chk('desktop_config', _tr('chk.cat_cfg'), 'warn', 'desktop/desktop-app.json',
                               _tr('chk.cfg_bad_paths', paths=', '.join(bad_paths)),
                               _tr('chk.cfg_bad_paths_hint')))
        else:
            checks.append(_chk('desktop_config', _tr('chk.cat_cfg'), 'ok', 'desktop/desktop-app.json', _tr('chk.cfg_ok')))

    # 7. DB
    raw_data_dir = Path(str(cfg.get('data_dir') or (root / '.private' / 'bridge')))
    try:
        safe_data_dir = validate_safe_directory(raw_data_dir, must_exist=False)
    except ValueError:
        safe_data_dir = None
    db_path = (safe_data_dir / 'metadata.sqlite3') if safe_data_dir is not None else None
    if db_path is None or _is_reparse_or_link(db_path):
        checks.append(_chk('bridge_db', _tr('chk.cat_db'), 'error', _tr('chk.title_db'), _tr('chk.db_unsafe')))
    elif not db_path.is_file():
        checks.append(_chk('bridge_db', _tr('chk.cat_db'), 'warn', _tr('chk.title_db'), _tr('chk.db_missing')))
    else:
        try:
            import sqlite3
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
            try:
                integrity = con.execute('PRAGMA integrity_check').fetchone()[0]
                try:
                    approved = con.execute("SELECT COUNT(*) FROM devices WHERE status='approved'").fetchone()[0]
                except Exception:
                    approved = 0
            finally:
                con.close()
            if integrity == 'ok':
                usage = _inspect_staging_usage(db_path)
                usage_txt = ''
                hint_txt = ''
                status_db = 'ok'
                if usage is not None:
                    mb = usage['total_bytes'] / (1024 * 1024)
                    usage_txt = _tr('chk.db_usage', files=usage['total_files'], mb=mb)
                    if usage['total_files'] >= 70 or mb >= 70.0:
                        status_db = 'warn'
                        hint_txt = _tr('chk.db_prune_hint')
                checks.append(_chk('bridge_db', _tr('chk.cat_db'), status_db, _tr('chk.title_db'), _tr('chk.db_ok', approved=approved, usage=usage_txt), hint_txt))
            else:
                checks.append(_chk('bridge_db', _tr('chk.cat_db'), 'error', _tr('chk.title_db'), _tr('chk.db_corrupt', integrity=integrity),
                                   _tr('chk.db_corrupt_hint')))
        except Exception as exc:
            code = (getattr(exc, 'sqlite_errorcode', 0) or 0) & 0xff
            busy = bool(code) and code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            check = _chk(
                'bridge_db', _tr('chk.cat_db'), 'error', _tr('chk.title_db'),
                _tr('chk.db_busy') if busy else _tr('chk.db_incomplete', exc=type(exc).__name__),
                _tr('chk.db_busy_hint') if busy else _tr('chk.db_incomplete_hint'),
            )
            checks.append({**check, 'verification': 'busy' if busy else 'incomplete'})

    # 8. Hermes Desktop integration (stock zero-patch vs legacy desktop_link plugin)
    detected, home_source = _diagnostic_home(hermes_dir, cfg_info)
    if backend_mode == 'stock':
        probe = probe_stock_hermes_gateway(detected, bridge_py, root)
        if probe.get('reachable'):
            checks.append(_chk(
                'stock_hermes', _tr('chk.cat_stock'), 'ok', _tr('chk.title_stock'),
                _tr('chk.stock_ok'),
            ))
        elif detected and detected.is_dir():
            checks.append(_chk(
                'stock_hermes', _tr('chk.cat_stock'), 'warn', _tr('chk.title_stock'),
                _tr('chk.stock_not_running'),
                _tr('chk.stock_not_running_hint'),
            ))
        else:
            checks.append(_chk(
                'stock_hermes', _tr('chk.cat_stock'), 'warn', _tr('chk.title_stock'),
                _tr('chk.stock_missing'),
                _tr('chk.stock_missing_hint'),
            ))
    else:
        plugin_src = _resolve_plugin_source(root)
        installed = None
        access_error = None
        if detected is not None:
            try:
                for cand in (detected / 'desktop-plugins' / 'hermes-mobile-bridge' / 'plugin.js', detected / 'plugin.js'):
                    if cand.is_file():
                        installed = cand
                        break
            except OSError as exc:
                access_error = type(exc).__name__
        hermes_running = _is_hermes_running()
        inst_bytes = None
        src_bytes = b''
        if installed is None and access_error:
            checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'warn', _tr('chk.title_plugin'),
                               _tr('chk.plugin_access_err', err=access_error),
                               _tr('chk.plugin_same_user')))
        elif installed is None:
            checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'error', _tr('chk.title_plugin'), _tr('chk.plugin_missing'),
                               _tr('chk.plugin_missing_hint')))
        elif plugin_src is None:
            checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'warn', _tr('chk.title_plugin'), _tr('chk.plugin_no_src')))
        else:
            try:
                inst_bytes = installed.read_bytes()
                src_bytes = plugin_src.read_bytes()
            except OSError as exc:
                inst_bytes = None
                src_bytes = b''
                checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'warn', _tr('chk.title_plugin'),
                                   _tr('chk.plugin_read_err', err=type(exc).__name__),
                                   _tr('chk.plugin_same_user')))
        if installed is not None and plugin_src is not None and inst_bytes is not None:
            body = inst_bytes
            prefix = SDK_CONFIG_PREFIX.encode('utf-8')
            first_line = ''
            if inst_bytes.startswith(prefix):
                nl = inst_bytes.find(b'\n')
                first_line = inst_bytes[:nl].decode('utf-8', errors='replace') if nl != -1 else inst_bytes.decode('utf-8', errors='replace')
                body = b'' if nl == -1 else inst_bytes[nl + 1:]
            same_body = hashlib.sha256(body).hexdigest() == hashlib.sha256(src_bytes).hexdigest()
            host = str(cfg.get('hostname') or '').strip().lower()
            host_ok = not host
            if host and first_line.startswith(SDK_CONFIG_PREFIX):
                raw_json = first_line[len(SDK_CONFIG_PREFIX):].strip().rstrip(';')
                try:
                    sdk_cfg = json.loads(raw_json)
                    sdk_url = urllib.parse.urlsplit(str(sdk_cfg.get('url') or ''))
                    host_ok = (sdk_url.hostname or '').strip().lower() == host
                except Exception:
                    host_ok = False
            if same_body and host_ok:
                checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'ok', _tr('chk.title_plugin'), _tr('chk.plugin_ok')))
            else:
                why = []
                if not same_body:
                    why.append(_tr('chk.plugin_diff_ver'))
                if not host_ok:
                    why.append(_tr('chk.plugin_diff_host'))
                checks.append(_chk('desktop_plugin', _tr('chk.cat_plugin'), 'warn', _tr('chk.title_plugin'), '; '.join(why).capitalize() + '.',
                                   _tr('chk.plugin_hint_close') if hermes_running
                                   else _tr('chk.plugin_hint_fix'), not hermes_running))

    # 9. Live Bridge
    if cfg_info.get('valid') and cfg.get('hostname') and cfg.get('port'):
        health = _probe_bridge_health(f"https://{cfg['hostname']}:{cfg['port']}/mobile/v1/health")
        if health.get('reachable') and not health.get('error') and health.get('configured') and health.get('connected'):
            checks.append(_chk('bridge_health', _tr('chk.cat_bridge'), 'ok', _tr('chk.title_bridge'), _tr('chk.bridge_ok')))
        elif health.get('error') == 'HTTPError':
            checks.append(_chk('bridge_health', _tr('chk.cat_bridge'), 'warn', _tr('chk.title_bridge'),
                               _tr('chk.bridge_http', status=health.get('status')),
                               _tr('chk.bridge_http_hint')))
        elif health.get('reachable') and not health.get('error'):
            checks.append(_chk('bridge_health', _tr('chk.cat_bridge'), 'warn', _tr('chk.title_bridge'),
                               _tr('chk.bridge_wait'),
                               _tr('chk.bridge_wait_hint')))
        else:
            bridge_hint = (
                _tr('chk.bridge_down_stock')
                if backend_mode == 'stock'
                else _tr('chk.bridge_down_legacy')
            )
            checks.append(_chk('bridge_health', _tr('chk.cat_bridge'), 'warn', _tr('chk.title_bridge'),
                               _tr('chk.bridge_down', err=health.get('error') or health.get('status')),
                               bridge_hint))
    else:
        checks.append(_chk('bridge_health', _tr('chk.cat_bridge'), 'warn', _tr('chk.title_bridge'), _tr('chk.bridge_no_cfg'), _tr('chk.bridge_no_cfg_hint')))

    summary = {
        'ok': sum(1 for c in checks if c['status'] == 'ok'),
        'warn': sum(1 for c in checks if c['status'] == 'warn'),
        'error': sum(1 for c in checks if c['status'] == 'error'),
        'auto_fixable': sum(1 for c in checks if c['status'] != 'ok' and c['auto_fixable']),
    }
    return {'summary': summary, 'checks': checks, 'hermes_dir_source': home_source,
            'hermes_dir': str(detected) if detected else None}


def _redact_support_text(text: str) -> str:
    text = re.sub(r'\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9-]+)*\.ts\.net\b', '<redacted>.ts.net', text, flags=re.IGNORECASE)
    text = re.sub(r'\b100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.\d{1,3}\.\d{1,3}\b', '100.x.x.<redacted>', text)
    text = re.sub(r'\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b', '<lan-ip>', text)
    text = re.sub(r'sha256/[A-Za-z0-9+/=]{20,}', 'sha256/<redacted>', text)
    text = re.sub(r'\bBearer\s+[A-Za-z0-9._~+/=-]{8,}\b', 'Bearer <redacted>', text, flags=re.IGNORECASE)
    text = re.sub(r'\bS-1-5-21(?:-\d+){3,}\b', 'S-1-5-21-<redacted>', text, flags=re.IGNORECASE)
    text = re.sub(r'([A-Za-z]:\\Users\\)[^\\\s/]+', r'\1<user>', text, flags=re.IGNORECASE)
    text = re.sub(r'([A-Za-z]:/Users/)[^/\s\\]+', r'\1<user>', text, flags=re.IGNORECASE)
    return text


def format_repair_report(audit: dict, *, redact: bool = True) -> str:
    """Sanitized text report (redacts tailnet hostname/IP/SPKI pin by default)."""
    icon = {'ok': _tr('rep.icon_ok'), 'warn': _tr('rep.icon_warn'), 'error': _tr('rep.icon_err')}
    s = audit['summary']
    lines = [_tr('rep.report_header', ok=s['ok'], warn=s['warn'], error=s['error']), '']
    for c in audit['checks']:
        detail = _redact_support_text(str(c['detail'])) if redact else str(c['detail'])
        lines.append(f"{icon[c['status']]} {c['title']}: {detail}")
        if c['status'] != 'ok' and c.get('fix_hint'):
            hint = _redact_support_text(str(c['fix_hint'])) if redact else str(c['fix_hint'])
            lines.append(f"    → {hint}")
    return '\n'.join(lines)


def run_repair_fix(
    *,
    project_root: Path = PROJECT_ROOT,
    hermes_dir: Path | None = None,
    apply: bool = False,
) -> dict:
    """Apply only deterministic, non-destructive fixes for audit findings."""
    root = project_root
    before = run_repair_audit(project_root=root, hermes_dir=hermes_dir)
    fixable = {c['id']: c for c in before['checks'] if c['status'] != 'ok' and c['auto_fixable']}
    planned = [f"{cid}: {c['fix_hint']}" for cid, c in fixable.items()]
    if not apply:
        return {'applied': False, 'dry_run': True, 'actions': planned, 'audit_after': before}

    actions: list[str] = []
    errors: list[str] = []
    cfg = (_inspect_desktop_app_config(root, _resolve_bridge_python(root)).get('config')) or {}

    if 'repo_files' in fixable:
        artifacts_dir = (root / 'artifacts').resolve()
        gates = Path(str(cfg['channel_gates_file'])) if cfg.get('channel_gates_file') else (root / 'artifacts' / 'live-channel-gates.json')
        try:
            gates_resolved = gates.resolve()
            if _has_reparse_between(root / 'artifacts', gates) or artifacts_dir not in gates_resolved.parents:
                raise ValueError('channel_gates_file outside artifacts/')
            gates.parent.mkdir(parents=True, exist_ok=True)
            gates.write_text(json.dumps(DEFAULT_CHANNEL_GATES, indent=2) + '\n', encoding='utf-8')
            actions.append(_tr('fix.gates_created'))
        except Exception as exc:
            errors.append(f'repo_files: {type(exc).__name__}')

    if 'bridge_venv' in fixable:
        try:
            install_bridge_venv(root)
            actions.append(_tr('fix.venv_fixed'))
        except Exception as exc:
            errors.append(f'bridge_venv: {exc}')

    acl_ok = True
    if 'private_acl' in fixable:
        try:
            acl_res = lock_private_dir_acl(root)
            if acl_res.get('restricted'):
                actions.append(_tr('fix.acl_locked'))
            else:
                acl_ok = False
                errors.append(f"private_acl: {acl_res.get('error') or 'NOT_RESTRICTED'}")
        except Exception as exc:
            acl_ok = False
            errors.append(f'private_acl: {type(exc).__name__}')

    if 'tls_cert' in fixable and cfg.get('hostname') and cfg.get('tls_cert') and cfg.get('tls_key'):
        tls_dir_root = (root / '.private' / 'tls').resolve()
        cert_target = Path(str(cfg['tls_cert']))
        key_target = Path(str(cfg['tls_key']))
        if not acl_ok or not _check_private_dir_acl(root).get('restricted', False):
            errors.append(_tr('fix.tls_no_acl'))
        elif not _TS_HOSTNAME_RE.fullmatch(str(cfg['hostname']).strip().lower()):
            errors.append(_tr('fix.tls_bad_host'))
        elif (
            _has_reparse_between(root / '.private' / 'tls', cert_target)
            or _has_reparse_between(root / '.private' / 'tls', key_target)
            or tls_dir_root not in cert_target.resolve().parents
            or tls_dir_root not in key_target.resolve().parents
        ):
            errors.append(_tr('fix.tls_bad_path'))
        else:
            ts_bin = _safe_which_exe(('tailscale.exe',) if os.name == 'nt' else ('tailscale',), _tailscale_canonical_paths())
            if not ts_bin:
                errors.append(_tr('fix.tls_no_cli'))
            else:
                try:
                    cert_target.parent.mkdir(parents=True, exist_ok=True)
                    proc = subprocess.run(
                        [ts_bin, 'cert', '--cert-file', str(cert_target), '--key-file', str(key_target), str(cfg['hostname']).strip().lower()],
                        capture_output=True, text=True, timeout=60, check=False, **_NO_WINDOW_KW)
                    if proc.returncode == 0:
                        post_acl = lock_private_dir_acl(root)
                        if post_acl.get('restricted'):
                            actions.append(_tr('fix.tls_renewed'))
                        else:
                            errors.append(_tr('fix.tls_post_acl'))
                    else:
                        errors.append('tls_cert: ' + (proc.stderr or proc.stdout).strip()[:160])
                except Exception as exc:
                    errors.append(f'tls_cert: {type(exc).__name__}')

    if 'desktop_plugin' in fixable and cfg.get('hostname'):
        try:
            if _is_hermes_running():
                errors.append(_tr('fix.plugin_running'))
            else:
                home = Path(str(cfg.get('expected_profile_id') or '')) if cfg.get('expected_profile_id') else None
                target = default_plugin_install_dir(home)
                if target is not None:
                    sdk_line = build_sdk_config_line(
                        hostname=str(cfg['hostname']), port=int(cfg.get('port') or 8443),
                        expected_profile_id=str(cfg.get('expected_profile_id') or ''),
                        mutations_enabled=bool(cfg.get('allow_mutations', True)),
                        images_enabled=bool(cfg.get('allow_images', True)),
                        channel_gates=DEFAULT_CHANNEL_GATES)
                    run_setup(target_dir=target, project_root=root, apply=True, sdk_config_line=sdk_line)
                    actions.append(_tr('fix.plugin_updated'))
        except Exception as exc:
            errors.append(f'desktop_plugin: {type(exc).__name__}')

    after = run_repair_audit(project_root=root, hermes_dir=hermes_dir)
    return {'applied': True, 'dry_run': False, 'actions': actions, 'errors': errors, 'audit_after': after}


def _prompt(label: str, default: str = '') -> str:
    suffix = f' [{default}]' if default else ''
    raw = input(f'{label}{suffix}: ').strip()
    return raw if raw else default


def _repair_exit_code(audit: dict, errors=()) -> int:
    if any(c.get('id') == 'bridge_db' and c.get('verification') in ('busy', 'incomplete')
           for c in audit.get('checks', ())):
        return 2
    return int(bool(errors or (audit.get('summary') or {}).get('error')))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='hermes-mobile-setup', description='Hermes Mobile PC installer & diagnostics')
    parser.add_argument('--lang', choices=SUPPORTED_LANGUAGES, default=None, help='Display language (default: en)')
    sub = parser.add_subparsers(dest='command', required=True)

    p_doc = sub.add_parser('doctor', help='Run read-only environment & onboarding diagnostics')
    p_doc.add_argument('--hermes-dir', type=Path, default=None)
    p_doc.add_argument('--bridge-url', type=str, default=None)
    p_doc.add_argument('--json', action='store_true')

    p_init = sub.add_parser('init', help='Configure desktop/desktop-app.json, .private/ ACLs & TLS')
    p_init.add_argument('--hostname', type=str, default=None)
    p_init.add_argument('--bind', type=str, default=None)
    p_init.add_argument('--port', type=int, default=None, help='HTTPS Bridge port (default 8443 or preserved on --force)')
    p_init.add_argument('--hermes-home', type=Path, default=None)
    p_init.add_argument('--backend-mode', choices=('stock',), default='stock',
                        help='Backend mode: stock (zero-patch official Hermes)')
    p_init.add_argument('--interactive', action='store_true', help='Ask interactively for missing values')
    p_init.add_argument('--lock-acl', action='store_true', default=True)
    p_init.add_argument('--generate-tls', action='store_true', help='Run tailscale cert to generate TLS keypair')
    p_init.add_argument('--force', action='store_true', help='Overwrite existing desktop/desktop-app.json (preserves optional settings)')
    p_init.add_argument('--reset-options', action='store_true', help='With --force, reset optional settings and port to defaults')
    p_init.add_argument('--apply', action='store_true')
    p_init.add_argument('--json', action='store_true')

    p_setup = sub.add_parser('setup', help='Install mobile desktop plugin with SHA-256 backup')
    p_setup.add_argument('--target-dir', type=Path, required=True)
    p_setup.add_argument('--backup-dir', type=Path, default=None)
    p_setup.add_argument('--apply', action='store_true')
    p_setup.add_argument('--json', action='store_true')

    p_pair = sub.add_parser('pair', help='Generate a 2-minute trusted pairing invite & URI for Android')
    p_pair.add_argument('--json', action='store_true')

    p_apk_qr = sub.add_parser('apk-qr', help='Generate a 2-minute one-time Tailscale APK download URL for Android')
    p_apk_qr.add_argument('--json', action='store_true')

    for name in ('rollback', 'uninstall'):
        p_rb = sub.add_parser(name, help='Revert setup changes from a backup directory')
        p_rb.add_argument('--backup', type=Path, required=True)
        p_rb.add_argument('--apply', action='store_true')
        p_rb.add_argument('--json', action='store_true')

    p_stat = sub.add_parser('status', help='Show recorded setup backups')
    p_stat.add_argument('--backup-dir', type=Path, default=None)
    p_stat.add_argument('--json', action='store_true')

    p_rep = sub.add_parser('repair', help='Deep diagnostics: files, venv, Tailscale, TLS, plugin, DB (read-only unless --apply)')
    p_rep.add_argument('--apply', action='store_true', help='Apply safe automatic fixes')
    p_rep.add_argument('--hermes-dir', type=Path, default=None)
    p_rep.add_argument('--json', action='store_true')

    p_upg = sub.add_parser('upgrade', help='Upgrade Bridge from a previous folder (stop old, preserve TLS & paired devices)')
    p_upg.add_argument('--from', dest='from_root', type=Path, default=None, help='Explicit previous Bridge folder (auto-detected if omitted)')
    p_upg.add_argument('--apply', action='store_true', help='Apply upgrade (dry-run when omitted)')
    p_upg.add_argument('--no-autostart', action='store_true', help='Do not update Windows Startup shortcut')
    p_upg.add_argument('--no-start', action='store_true', help='Do not start upgraded Bridge in background')
    p_upg.add_argument('--json', action='store_true')

    args = parser.parse_args(argv)
    if args.lang:
        set_language(args.lang)
    if args.command == 'doctor':
        result = run_doctor(hermes_dir=args.hermes_dir, bridge_url=args.bridge_url)
    elif args.command == 'init':
        host = args.hostname
        bind = args.bind
        hermes_home = args.hermes_home
        if args.interactive:
            ts = _detect_tailscale()
            default_home = str(hermes_home or detect_default_hermes_dir() or (Path.home() / '.hermes'))
            host = _prompt('Tailscale hostname (*.ts.net)', host or ts['hostname'] or '')
            bind = _prompt('Tailscale IPv4 bind (100.64.0.0/10)', bind or ts['bind'] or '')
            home_in = _prompt('Katalog profilu Hermes Desktop (expected_profile_id)', default_home)
            hermes_home = Path(home_in)
        result = run_init(
            hostname=host,
            bind=bind,
            port=args.port,
            hermes_home=hermes_home,
            backend_mode=args.backend_mode,
            apply=args.apply,
            force=args.force,
            reset_options=getattr(args, 'reset_options', False),
            lock_acl=args.lock_acl,
            generate_tls=args.generate_tls,
            install_plugin=False,
        )
    elif args.command == 'setup':
        result = run_setup(target_dir=args.target_dir, backup_root=args.backup_dir, apply=args.apply)
    elif args.command == 'pair':
        result = run_pair()
    elif args.command == 'apk-qr':
        result = run_apk_qr()
    elif args.command == 'repair':
        if args.apply:
            result = run_repair_fix(hermes_dir=args.hermes_dir, apply=True)
            if getattr(args, 'json', False):
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                for k, v in result.items():
                    if isinstance(v, list):
                        print(f'{k}:')
                        for item in v:
                            print(f'  - {item}')
                    else:
                        print(f'{k}: {v}')
            return _repair_exit_code(result.get('audit_after') or {}, result.get('errors'))
        audit = run_repair_audit(hermes_dir=args.hermes_dir)
        if getattr(args, 'json', False):
            print(json.dumps(audit, indent=2, ensure_ascii=False))
        else:
            print(format_repair_report(audit))
        return _repair_exit_code(audit)
    elif args.command == 'upgrade':
        result = run_upgrade(
            from_root=args.from_root,
            apply=args.apply,
            register_autostart=not args.no_autostart,
            start_bridge=not args.no_start,
        )
        if getattr(args, 'json', False):
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            for k, v in result.items():
                if isinstance(v, list):
                    print(f'{k}:')
                    for item in v:
                        print(f'  - {item}')
                else:
                    print(f'{k}: {v}')
        return 1 if result.get('errors') else 0
    elif args.command in ('rollback', 'uninstall'):
        result = run_rollback(backup_dir=args.backup, apply=args.apply)
    else:
        result = run_status(backup_root=args.backup_dir)

    if getattr(args, 'json', False):
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        for k, v in result.items():
            if isinstance(v, list):
                print(f'{k}:')
                for item in v:
                    print(f'  - {item}')
            else:
                print(f'{k}: {v}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
