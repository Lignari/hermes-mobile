"""Pure-stdlib local control channel client for unmodified stock Hermes Gateway.

Talks to the stock Hermes local control pipe/socket using protocol v1:
- Windows: same-user named pipe ``\\\\.\\pipe\\hermes-gateway-<sha256(normcase(home))[:16]>``
  with ``SECURITY_IDENTIFICATION`` and owner SID == current user SID verification.
- POSIX: ``0600`` ``$HERMES_HOME/gateway.sock`` (or ``gateway.sock.path`` pointer)
  with same-UID ownership & peer-credential verification.

Zero imports from Hermes Core. Never reads ``.env``, ``auth.json``, or ``state.db``.
"""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import os
import socket
import stat
import sys
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

CONTROL_PROTOCOL_VERSION = 1
_MAX_REQUEST_BYTES = 64 * 1024
_MAX_RESPONSE_BYTES = 512 * 1024
_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})


class StockControlError(RuntimeError):
    """Sanitized local control channel failure; never leaks raw secrets or paths."""


class _PipeUnavailableError(StockControlError):
    """Named pipe could not be opened (missing, busy, or access denied by foreign DACL)."""


class _PipeOwnerMismatchError(StockControlError):
    """Named pipe owner SID verification failed or did not match the current user."""


def _is_safe_local_abs_path(raw: str) -> Path | None:
    """Lexical validation of a local absolute path BEFORE any lstat()/is_dir()/resolve()."""
    if (
        not isinstance(raw, str)
        or not raw.strip()
        or len(raw) > 4096
        or any(ord(c) < 32 or ord(c) == 127 for c in raw)
        or raw.startswith('~')
    ):
        return None
    if raw.replace('/', '\\').startswith(('\\\\', '\\\\?\\', '\\\\.\\')):
        return None
    try:
        p = Path(raw)
    except Exception:
        return None
    if (
        p.anchor.replace('/', '\\').startswith('\\\\')
        or '..' in p.parts
        or not p.is_absolute()
        or p == Path(p.anchor)
    ):
        return None
    if os.name == 'nt' and not (len(p.drive) == 2 and p.drive[1] == ':' and p.drive[0].isalpha()):
        return None
    return p


def canonical_hermes_home(home: str | Path) -> str:
    raw = str(home)
    if not raw or len(raw) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError('literal hermes_home path required')
    return str(Path(raw).expanduser().resolve(strict=False))


def home_hash(home: str | Path) -> str:
    """Exact match to stock Hermes ``gateway/control_socket.py::_home_hash``."""
    canonical = canonical_hermes_home(home)
    return hashlib.sha256(os.path.normcase(canonical).encode('utf-8')).hexdigest()[:16]


def windows_pipe_name(home: str | Path) -> str:
    """Per-HERMES_HOME Windows named pipe path."""
    return rf'\\.\pipe\hermes-gateway-{home_hash(home)}'


def probe_hermes_gateway_presence(home: str | Path) -> str:
    """Tri-state owner-verified probe returning 'present', 'absent', or 'inconclusive'."""
    if os.name == 'nt':
        try:
            pipe = windows_pipe_name(home)
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.CreateFileW.argtypes = [
                ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ]
            k32.CreateFileW.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int

            saw_busy = False
            ok = k32.WaitNamedPipeW(pipe, 10)
            if not ok:
                wait_err = ctypes.get_last_error()
                if wait_err == 2:  # ERROR_FILE_NOT_FOUND
                    return 'absent'
                if wait_err == 121:  # ERROR_SEM_TIMEOUT (pipe exists, instances busy)
                    saw_busy = True
                else:
                    return 'inconclusive'

            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
            OPEN_EXISTING = 3
            READ_CONTROL = 0x00020000
            FILE_READ_ATTRIBUTES = 0x00000080
            GENERIC_READ = 0x80000000
            GENERIC_WRITE = 0x40000000
            SECURITY_SQOS_PRESENT = 0x00100000
            SECURITY_IDENTIFICATION = 0x00010000
            flags = SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION

            handle = None
            saw_not_found = False
            saw_other_error = False
            for desired_access in (READ_CONTROL | FILE_READ_ATTRIBUTES, GENERIC_READ | GENERIC_WRITE):
                for _ in range(2):
                    h = k32.CreateFileW(pipe, desired_access, 0, None, OPEN_EXISTING, flags, None)
                    if h != INVALID_HANDLE_VALUE and h is not None:
                        handle = h
                        break
                    err = ctypes.get_last_error()
                    if err == 231:  # ERROR_PIPE_BUSY
                        saw_busy = True
                        k32.WaitNamedPipeW(pipe, 50)
                        continue
                    if err == 2:  # ERROR_FILE_NOT_FOUND
                        saw_not_found = True
                    else:
                        saw_other_error = True
                    break
                if handle is not None:
                    break
            if handle is None:
                if saw_busy or saw_other_error:
                    return 'inconclusive'
                if saw_not_found:
                    return 'absent'
                return 'inconclusive'
            try:
                _verify_windows_pipe_owner(handle)
                return 'present'
            except _PipeOwnerMismatchError:
                return 'absent'
            except StockControlError:
                return 'inconclusive'
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return 'inconclusive'
    try:
        sock_status, target = _inspect_posix_socket_target(home)
        if sock_status == 'absent':
            return 'absent'
        if sock_status != 'socket' or target is None:
            return 'inconclusive'
        import socket as _socket

        sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        try:
            sock.settimeout(0.25)
            sock.connect(str(target))
            if hasattr(_socket, 'SO_PEERCRED') and hasattr(os, 'geteuid'):
                import struct as _struct
                creds = sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, _struct.calcsize('3i'))
                _pid, peer_uid, _gid = _struct.unpack('3i', creds)
                if peer_uid != os.geteuid():
                    return 'absent'
            return 'present'
        except (FileNotFoundError, ConnectionRefusedError):
            return 'absent'
        except (TimeoutError, BlockingIOError, InterruptedError):
            return 'inconclusive'
        finally:
            sock.close()
    except Exception:
        return 'inconclusive'


def is_hermes_gateway_present(home: str | Path) -> bool:
    """Non-intrusive, owner-verified probe checking if unmodified stock Hermes Gateway is currently alive."""
    return probe_hermes_gateway_presence(home) == 'present'


def stock_pc_identity(home: str | Path) -> str:
    """Legacy deterministic 64-hex PC identity (kept only for one-time migration)."""
    canonical = os.path.normcase(canonical_hermes_home(home))
    return hashlib.sha256(f'stock-hermes-v1\n{canonical}'.encode()).hexdigest()


def _guard_no_reparse_or_link(path: Path) -> None:
    import stat as _stat
    for part in (*reversed(path.parents), path):
        if part == Path(part.anchor):
            continue
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise StockControlError('refused inaccessible component in PC identity path') from exc
        if _stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            raise StockControlError('refused symlink or reparse point in PC identity path')


def load_or_create_pc_identity(
    data_dir: str | Path,
    *,
    legacy_home: str | Path | None = None,
) -> tuple[str, str | None]:
    """Load or create a random 256-bit cryptographic PC identity under ``<data_dir>/pc-identity.json``.

    Returns ``(pc_id, legacy_pc_id)`` so existing SQLite ``local_profile_grants`` can be
    migrated once seamlessly from the legacy deterministic path hash.
    """
    import re
    import secrets

    raw_dir = Path(data_dir)
    if str(raw_dir).startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')) or '..' in raw_dir.parts:
        raise StockControlError('unsafe pc-identity data_dir')
    _guard_no_reparse_or_link(raw_dir)
    base = raw_dir.resolve()
    _guard_no_reparse_or_link(base)
    base.mkdir(parents=True, exist_ok=True)
    id_file = base / 'pc-identity.json'
    _guard_no_reparse_or_link(id_file)
    legacy_pc = stock_pc_identity(legacy_home) if legacy_home is not None else None

    if id_file.is_file():
        try:
            raw = json.loads(id_file.read_text(encoding='utf-8'))
            pc_id = raw.get('pc_id') if isinstance(raw, dict) else None
            if isinstance(pc_id, str) and re.fullmatch(r'[a-f0-9]{64}', pc_id):
                return pc_id, legacy_pc
        except (OSError, ValueError):
            pass
        raise StockControlError('corrupted pc-identity.json')

    pc_id = secrets.token_hex(32)
    tmp = base / f'.pc-identity.{secrets.token_hex(4)}.tmp'
    _guard_no_reparse_or_link(tmp)
    try:
        with tmp.open('x', encoding='utf-8') as handle:
            handle.write(json.dumps({'schema_version': 1, 'pc_id': pc_id}, indent=2) + '\n')
        os.replace(tmp, id_file)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return pc_id, legacy_pc


def validate_loopback_origin(origin: str) -> str:
    """Fail-closed SSRF guard: accept ONLY loopback ``http://127.0.0.1|localhost|[::1]:<port>``."""
    if not isinstance(origin, str) or not origin or any(ord(c) < 32 or ord(c) == 127 for c in origin):
        raise StockControlError('invalid api_origin')
    try:
        parsed = urllib.parse.urlsplit(origin)
    except ValueError as exc:
        raise StockControlError('invalid api_origin') from exc
    if (
        parsed.scheme != 'http'
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ('', '/')
        or parsed.query
        or parsed.fragment
    ):
        raise StockControlError('non-loopback or malformed api_origin refused')
    host = (parsed.hostname or '').lower()
    if host not in _LOOPBACK_HOSTS:
        raise StockControlError('non-loopback api_origin refused')
    try:
        port = parsed.port
    except ValueError as exc:
        raise StockControlError('invalid api_origin port') from exc
    if port is None or not 1 <= port <= 65535:
        raise StockControlError('invalid api_origin port')
    formatted_host = f'[{host}]' if ':' in host else host
    return f'http://{formatted_host}:{port}'


def _is_private_posix_file(path: Path, *, is_socket: bool) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return False
    kind_ok = stat.S_ISSOCK(info.st_mode) if is_socket else stat.S_ISREG(info.st_mode)
    if not kind_ok:
        return False
    uid = os.geteuid() if hasattr(os, 'geteuid') else info.st_uid
    return info.st_uid == uid and (info.st_mode & 0o077) == 0


def _inspect_posix_socket_target(home: str | Path) -> tuple[str, Path | None]:
    """Return ('socket', path), ('absent', None), or ('inconclusive', None) for POSIX gateway socket discovery."""
    base = Path(canonical_hermes_home(home))
    direct = base / 'gateway.sock'
    direct_missing = False
    try:
        d_info = direct.lstat()
    except FileNotFoundError:
        direct_missing = True
        d_info = None
    except OSError:
        d_info = None
    if d_info is not None:
        uid = os.geteuid() if hasattr(os, 'geteuid') else d_info.st_uid
        if (
            not stat.S_ISLNK(d_info.st_mode)
            and stat.S_ISSOCK(d_info.st_mode)
            and d_info.st_uid == uid
            and (d_info.st_mode & 0o077) == 0
        ):
            return 'socket', direct
        # Fall through to validate gateway.sock.path before returning inconclusive.

    pointer = base / 'gateway.sock.path'
    try:
        p_info = pointer.lstat()
    except FileNotFoundError:
        return ('absent', None) if direct_missing else ('inconclusive', None)
    except OSError:
        return 'inconclusive', None
    uid = os.geteuid() if hasattr(os, 'geteuid') else p_info.st_uid
    if (
        stat.S_ISLNK(p_info.st_mode)
        or not stat.S_ISREG(p_info.st_mode)
        or p_info.st_uid != uid
        or (p_info.st_mode & 0o077) != 0
    ):
        return 'inconclusive', None

    fd = -1
    try:
        fd = os.open(
            str(pointer),
            os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0),
        )
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != uid
            or (st.st_mode & 0o077) != 0
            or st.st_size <= 0
            or st.st_size > 4096
        ):
            return 'inconclusive', None
        raw_bytes = os.read(fd, 4097)
        if len(raw_bytes) > 4096:
            return 'inconclusive', None
        raw = raw_bytes.decode('utf-8-sig').strip()
    except (OSError, UnicodeDecodeError):
        return 'inconclusive', None
    finally:
        if fd >= 0:
            os.close(fd)
    if not raw or len(raw) > 256:
        return 'inconclusive', None
    target = Path(raw)
    if not target.is_absolute():
        return 'inconclusive', None
    try:
        t_info = target.lstat()
    except FileNotFoundError:
        return ('absent', None) if direct_missing else ('inconclusive', None)
    except OSError:
        return 'inconclusive', None
    if (
        not stat.S_ISLNK(t_info.st_mode)
        and stat.S_ISSOCK(t_info.st_mode)
        and t_info.st_uid == uid
        and (t_info.st_mode & 0o077) == 0
    ):
        return 'socket', target
    return 'inconclusive', None


def resolve_posix_socket_path(home: str | Path) -> Path | None:
    status, target = _inspect_posix_socket_target(home)
    return target if status == 'socket' else None


def _verify_windows_pipe_owner(handle: int) -> None:
    """Verify the Windows named pipe handle is owned by the current user SID."""
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32

    SE_KERNEL_OBJECT = 6
    OWNER_SECURITY_INFORMATION = 1
    TOKEN_QUERY = 0x0008
    TokenUser = 1

    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    advapi32.GetSecurityInfo.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = ctypes.c_uint32
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.GetTokenInformation.restype = ctypes.c_int
    advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    advapi32.EqualSid.restype = ctypes.c_int

    owner_sid = ctypes.c_void_p()
    sec_desc = ctypes.c_void_p()
    rc = advapi32.GetSecurityInfo(
        ctypes.c_void_p(handle),
        SE_KERNEL_OBJECT,
        OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner_sid),
        None,
        None,
        None,
        ctypes.byref(sec_desc),
    )
    if rc != 0 or not owner_sid.value:
        raise StockControlError('pipe owner verification failed')
    try:
        token = ctypes.c_void_p()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            raise StockControlError('process token query failed')
        try:
            needed = ctypes.c_uint32(0)
            advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(needed))
            if needed.value <= 0 or needed.value > 65536:
                raise StockControlError('process user SID query failed')
            buf = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(token, TokenUser, buf, needed.value, ctypes.byref(needed)):
                raise StockControlError('process user SID read failed')
            # TOKEN_USER starts with SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; }
            user_sid = ctypes.c_void_p.from_buffer(buf)
            if not user_sid.value:
                raise StockControlError('process user SID unavailable')
            if not advapi32.EqualSid(owner_sid, user_sid):
                raise _PipeOwnerMismatchError('pipe owner SID mismatch refused')
        finally:
            kernel32.CloseHandle(token)
    finally:
        if sec_desc.value:
            kernel32.LocalFree(sec_desc)


def _windows_pipe_request(pipe_name: str, payload: bytes, timeout: float) -> bytes:
    import ctypes.wintypes as wt

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_FLAG_OVERLAPPED = 0x40000000
    SECURITY_SQOS_PRESENT = 0x00100000
    SECURITY_IDENTIFICATION = 0x00010000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_PIPE_BUSY = 231
    ERROR_IO_PENDING = 997
    ERROR_BROKEN_PIPE = 109
    WAIT_OBJECT_0 = 0

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ('Internal', ctypes.c_size_t),
            ('InternalHigh', ctypes.c_size_t),
            ('Offset', wt.DWORD),
            ('OffsetHigh', wt.DWORD),
            ('hEvent', wt.HANDLE),
        ]

    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    kernel32.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    kernel32.WaitNamedPipeW.restype = ctypes.c_int
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, ctypes.c_wchar_p]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.WriteFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
        ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED),
    ]
    kernel32.WriteFile.restype = wt.BOOL
    kernel32.ReadFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
        ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED),
    ]
    kernel32.ReadFile.restype = wt.BOOL
    kernel32.GetOverlappedResult.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(OVERLAPPED),
        ctypes.POINTER(wt.DWORD), wt.BOOL,
    ]
    kernel32.GetOverlappedResult.restype = wt.BOOL
    kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(OVERLAPPED)]
    kernel32.CancelIoEx.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wt.BOOL

    deadline = time.monotonic() + max(0.5, float(timeout))
    flags = FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
    handle = INVALID_HANDLE_VALUE
    while True:
        handle = kernel32.CreateFileW(pipe_name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, flags, None)
        if handle != INVALID_HANDLE_VALUE and handle is not None:
            break
        err = ctypes.get_last_error()
        if err != ERROR_PIPE_BUSY:
            break
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        wait_ms = max(50, min(500, int(rem * 1000)))
        if not kernel32.WaitNamedPipeW(pipe_name, wait_ms):
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    if handle == INVALID_HANDLE_VALUE or handle is None:
        raise _PipeUnavailableError('stock Hermes gateway control pipe unavailable')

    kernel32.ResetEvent.argtypes = [wt.HANDLE]
    kernel32.ResetEvent.restype = wt.BOOL

    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        raise StockControlError('control pipe event creation failed')

    def _remaining_ms() -> int:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return 0
        return max(1, int(rem * 1000))

    def _finish_pending(ov: OVERLAPPED, transferred: wt.DWORD, label: str) -> bool:
        rem_ms = _remaining_ms()
        wait_rc = kernel32.WaitForSingleObject(event, rem_ms) if rem_ms > 0 else 0x00000102
        if wait_rc != WAIT_OBJECT_0:
            kernel32.CancelIoEx(ctypes.c_void_p(handle), ctypes.byref(ov))
            # Always wait for kernel I/O completion before releasing local ctypes buffers/handles.
            kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov), ctypes.byref(transferred), True)
            raise StockControlError(f'control pipe {label} timed out')
        return bool(kernel32.GetOverlappedResult(ctypes.c_void_p(handle), ctypes.byref(ov), ctypes.byref(transferred), False))

    try:
        _verify_windows_pipe_owner(handle)
        kernel32.ResetEvent(event)
        ov_w = OVERLAPPED(hEvent=event)
        written = wt.DWORD(0)
        ok = kernel32.WriteFile(
            ctypes.c_void_p(handle), payload, len(payload), ctypes.byref(written), ctypes.byref(ov_w)
        )
        if not ok:
            err = ctypes.get_last_error()
            if err != ERROR_IO_PENDING:
                raise StockControlError('control pipe write failed')
            if not _finish_pending(ov_w, written, 'write'):
                raise StockControlError('control pipe write failed')
        if written.value != len(payload):
            raise StockControlError('control pipe write incomplete')

        chunks = bytearray()
        buf = ctypes.create_string_buffer(8192)
        while len(chunks) < _MAX_RESPONSE_BYTES:
            kernel32.ResetEvent(event)
            ov_r = OVERLAPPED(hEvent=event)
            n_read = wt.DWORD(0)
            ok = kernel32.ReadFile(
                ctypes.c_void_p(handle), buf, len(buf), ctypes.byref(n_read), ctypes.byref(ov_r)
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == ERROR_BROKEN_PIPE:
                    break
                if err != ERROR_IO_PENDING:
                    break
                if not _finish_pending(ov_r, n_read, 'read'):
                    break
            if n_read.value == 0:
                break
            chunks.extend(buf.raw[:n_read.value])
            if b'\n' in chunks:
                break
        if not chunks:
            raise StockControlError('empty response from control pipe')
        if len(chunks) > _MAX_RESPONSE_BYTES:
            raise StockControlError('control pipe response too large')
        if b'\n' not in chunks:
            raise StockControlError('incomplete response from control pipe')
        return bytes(chunks.split(b'\n', 1)[0])
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(event))
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _posix_socket_request(sock_path: Path, payload: bytes, timeout: float) -> bytes:
    if not hasattr(socket, 'AF_UNIX'):
        raise StockControlError('AF_UNIX unsupported on this platform')
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(sock_path))
        if hasattr(socket, 'SO_PEERCRED'):
            import struct
            creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
            _, peer_uid, _ = struct.unpack('3i', creds)
            if peer_uid != os.geteuid():
                raise StockControlError('control socket peer UID mismatch refused')
        sock.sendall(payload)
        chunks = bytearray()
        while len(chunks) < _MAX_RESPONSE_BYTES:
            part = sock.recv(8192)
            if not part:
                break
            chunks.extend(part)
            if b'\n' in chunks:
                break
        if not chunks:
            raise StockControlError('empty response from control socket')
        if len(chunks) > _MAX_RESPONSE_BYTES:
            raise StockControlError('control socket response too large')
        if b'\n' not in chunks:
            raise StockControlError('incomplete response from control socket')
        return bytes(chunks.split(b'\n', 1)[0])
    except OSError as exc:
        raise StockControlError('stock Hermes gateway control socket unavailable') from exc
    finally:
        sock.close()


def _sync_control_exchange(home: str | Path, request_obj: dict[str, Any], timeout: float) -> dict[str, Any]:
    raw_req = (json.dumps(request_obj, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
    if len(raw_req) > _MAX_REQUEST_BYTES:
        raise StockControlError('control request too large')
    if sys.platform == 'win32':
        raw_resp = _windows_pipe_request(windows_pipe_name(home), raw_req, timeout)
    else:
        sock_path = resolve_posix_socket_path(home)
        if sock_path is None:
            raise StockControlError('stock Hermes gateway control socket unavailable')
        raw_resp = _posix_socket_request(sock_path, raw_req, timeout)
    try:
        parsed = json.loads(raw_resp.decode('utf-8'))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise StockControlError('malformed control response') from exc
    if not isinstance(parsed, dict):
        raise StockControlError('malformed control response')
    return parsed


ControlTransport = Callable[[Path, dict[str, Any], float], Any]


async def control_call(
    home: str | Path,
    verb: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = 2.5,
    transport: ControlTransport | None = None,
) -> dict[str, Any]:
    """Send one versioned JSON control verb to the local stock Hermes gateway."""
    req: dict[str, Any] = {'protocol': CONTROL_PROTOCOL_VERSION, 'id': 1, 'verb': verb}
    if params is not None:
        req['params'] = params
    home_path = Path(canonical_hermes_home(home))
    if transport is not None:
        res = transport(home_path, req, timeout)
        if asyncio.iscoroutine(res):
            res = await res
        if not isinstance(res, dict):
            raise StockControlError('malformed control response')
        return res
    return await asyncio.to_thread(_sync_control_exchange, home_path, req, timeout)


async def identify_gateway(
    home: str | Path,
    *,
    timeout: float = 2.5,
    transport: ControlTransport | None = None,
) -> dict[str, Any]:
    """Identify the running stock Hermes gateway and validate its runtime contract."""
    reply = await control_call(home, 'identify', timeout=timeout, transport=transport)
    if (
        reply.get('ok') is not True
        or type(reply.get('protocol')) is not int
        or reply.get('protocol') != CONTROL_PROTOCOL_VERSION
    ):
        raise StockControlError('gateway identify rejected')
    result = reply.get('result')
    if not isinstance(result, dict):
        raise StockControlError('gateway identify missing result')
    if type(result.get('runtime_protocol')) is not int or result.get('runtime_protocol') != 1:
        raise StockControlError('unsupported stock Hermes runtime_protocol')
    if result.get('state') != 'ready':
        raise StockControlError('stock Hermes gateway not ready')
    instance_id = result.get('instance_id')
    epoch = result.get('authority_epoch')
    if (
        not isinstance(instance_id, str)
        or not instance_id
        or any(ord(c) < 32 or ord(c) == 127 for c in instance_id)
        or type(epoch) is not int
        or epoch < 0
    ):
        raise StockControlError('invalid stock Hermes runtime identity')
    api_origin = validate_loopback_origin(str(result.get('api_origin') or ''))
    served = result.get('served_profiles')
    normalized_served: list[dict[str, str]] = []
    if isinstance(served, list):
        for item in served:
            if not isinstance(item, dict):
                continue
            pid = item.get('profile_id') or item.get('home')
            phome = item.get('home') or item.get('profile_id')
            if isinstance(pid, str) and pid and isinstance(phome, str) and phome:
                entry = {'profile_id': pid, 'home': phome}
                if isinstance(item.get('name'), str) and item['name'].strip():
                    entry['name'] = item['name'].strip()
                normalized_served.append(entry)
    return {
        'instance_id': instance_id,
        'authority_epoch': epoch,
        'api_origin': api_origin,
        'served_profiles': normalized_served,
        'capabilities': [c for c in (result.get('capabilities') or []) if isinstance(c, str)],
        'hermes_home': result.get('hermes_home'),
    }


async def mint_ticket(
    home: str | Path,
    *,
    profile_id: str,
    instance_id: str,
    purpose: str,
    scope: str | None = None,
    timeout: float = 2.5,
    transport: ControlTransport | None = None,
) -> dict[str, Any]:
    """Mint a short-lived same-user session ticket (interactive or native-http)."""
    params: dict[str, Any] = {
        'profile_id': profile_id,
        'instance_id': instance_id,
        'purpose': purpose,
    }
    if scope is not None:
        params['scope'] = scope
    reply = await control_call(home, 'session-ticket', params=params, timeout=timeout, transport=transport)
    if reply.get('ok') is not True:
        raise StockControlError('session-ticket minting refused')
    result = reply.get('result')
    if not isinstance(result, dict):
        raise StockControlError('session-ticket missing result')
    ticket = result.get('ticket')
    if not isinstance(ticket, str) or not ticket or any(ord(c) < 32 or ord(c) == 127 for c in ticket):
        raise StockControlError('invalid session-ticket value')
    expires = result.get('expires_in_seconds')
    if type(expires) is not int or expires <= 0:
        expires = 30
    return {'ticket': ticket, 'expires_in_seconds': expires}


def discover_live_hermes_homes(timeout: float = 1.5) -> list[dict[str, Any]]:
    """Read-only discovery of running same-user Hermes gateways on Windows via named pipes.

    Every candidate pipe is verified with SECURITY_IDENTIFICATION + owner-SID equality and
    its reported ``hermes_home`` must be a real, non-UNC, non-reparse absolute directory
    whose ``home_hash`` matches the pipe suffix.
    """
    if os.name != 'nt':
        return []
    import re

    pipe_re = re.compile(r'^hermes-gateway-([0-9a-f]{16})$', re.IGNORECASE)
    try:
        entries = os.listdir(r'\\.\pipe')
    except OSError:
        return []
    payload = (json.dumps({'protocol': CONTROL_PROTOCOL_VERSION, 'verb': 'identify', 'id': 1}) + '\n').encode('utf-8')
    found: list[dict[str, Any]] = []
    seen_homes: set[str] = set()
    probed = 0
    scanned = 0
    overall_deadline = time.monotonic() + max(2.0, float(timeout) * 2.5)
    for name in sorted(entries):
        if time.monotonic() > overall_deadline or scanned >= 128 or probed >= 16:
            break
        match = pipe_re.match(name)
        if not match:
            continue
        scanned += 1
        pipe_hex = match.group(1).lower()
        pipe_path = rf'\\.\pipe\{name}'
        try:
            rem = max(0.2, min(float(timeout), overall_deadline - time.monotonic()))
            raw_resp = _windows_pipe_request(pipe_path, payload, timeout=rem)
            parsed = json.loads(raw_resp.decode('utf-8'))
        except (_PipeUnavailableError, _PipeOwnerMismatchError):
            # Inaccessible or foreign-user pipes fail before protocol exchange and must not starve probed.
            continue
        except StockControlError:
            probed += 1
            continue
        except Exception:
            probed += 1
            continue
        probed += 1
        if (
            not isinstance(parsed, dict)
            or parsed.get('ok') is not True
            or type(parsed.get('protocol')) is not int
            or parsed.get('protocol') != CONTROL_PROTOCOL_VERSION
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
        instance_id = result.get('instance_id')
        epoch = result.get('authority_epoch')
        if (
            not isinstance(instance_id, str)
            or not instance_id
            or len(instance_id) > 256
            or any(ord(c) < 32 or ord(c) == 127 for c in instance_id)
            or type(epoch) is not int
            or epoch < 0
        ):
            continue
        raw_api_origin = result.get('api_origin')
        try:
            api_origin = validate_loopback_origin(str(raw_api_origin or ''))
        except (StockControlError, ValueError):
            continue
        raw_home = result.get('hermes_home')
        raw_path = _is_safe_local_abs_path(raw_home) if isinstance(raw_home, str) else None
        if raw_path is None:
            continue
        try:
            _guard_no_reparse_or_link(raw_path)
            canon = canonical_hermes_home(raw_home)
            home_path = _is_safe_local_abs_path(canon)
            if home_path is None:
                continue
            _guard_no_reparse_or_link(home_path)
            if not home_path.is_dir():
                continue
            if home_hash(canon) != pipe_hex:
                continue
        except Exception:
            continue
        norm_key = os.path.normcase(canon)
        if norm_key in seen_homes:
            continue
        seen_homes.add(norm_key)
        found.append({
            'hermes_home': canon,
            'pipe': pipe_path,
            'instance_id': instance_id,
            'api_origin': api_origin,
        })
    return found
