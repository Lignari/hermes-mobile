"""Zero-patch backend connecting Bridge directly to unmodified stock Hermes Desktop/Gateway.

Uses ONLY stock Hermes's own same-user local control channel (``identify`` + ``session-ticket``),
loopback native HTTP endpoints (``/api/profiles``, ``/api/sessions``, ``/api/sessions/{id}/messages``,
``/api/profiles/projects/tree``, ``/api/sessions/{id}/mutation-snapshot``), and a persistent
host-scoped WebSocket (``/api/ws``) for writes and live events.

Zero Core patches, zero ``app.asar`` changes, zero ``desktop/plugin.js``, zero ``.env``/``state.db`` access.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
import urllib.parse
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

_LOGGER = logging.getLogger(__name__)

from . import local_profiles as lp
from .hermes_adapter import BackendUnavailable
from .stock_control import (
    ControlTransport,
    StockControlError,
    canonical_hermes_home,
    home_hash,
    identify_gateway,
    mint_ticket,
    stock_pc_identity,
)
from .view_projection import (
    _SECRET_OP_KEY_RE,
    _is_visible_conversation_row,
    _raw_row_id,
    compact_visible_rows_to_groups,
    compute_head_fingerprint,
    decode_cursor,
    extract_trailing_tool_media,
    needs_boundary_media_lookback,
    needs_boundary_media_lookback_fast,
    project_display_row,
    project_operation_steps_slice,
    project_view_page,
    redact_operation_text,
)

_STOCK_PROFILE_NS = uuid.UUID('7d3c2b1a-9f8e-4c5d-8a1b-3e2f4a5b6c7d')
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_IMAGE_MIMES = ('image/png', 'image/jpeg')
_UI_PREFS_THREAD_LOCK = threading.Lock()
_UI_PREFS_LOCK_WAIT_S = 3.0
_UI_PREFS_LOCK_STALE_S = 10.0
_UI_PREFS_LOCK_POLL_S = 0.02
_UI_PREFS_MAX_KEYS = 512
_UI_PREFS_MAX_TOTAL_CHARS = 2 * 1024 * 1024
_UI_PREFS_MAX_VALUE_CHARS = 256 * 1024
_UI_PREFS_MAX_VISIBLE_ITEMS = 512
_BIDI_UNSAFE_CHARS = frozenset(
    {'\u200e', '\u200f', '\u202a', '\u202b', '\u202c', '\u202d', '\u202e', '\u2066', '\u2067', '\u2068', '\u2069'}
)


def _is_unc_or_device_path(raw: str | Path) -> bool:
    s = str(raw)
    if s.replace('/', '\\').startswith(('\\\\', '\\\\?\\', '\\\\.\\')):
        return True
    try:
        anchor = Path(s).anchor
    except Exception:
        return True
    return anchor.replace('/', '\\').startswith('\\\\')


_is_unc_or_device = _is_unc_or_device_path


def _is_reparse_or_link(path: Path) -> bool:
    if _is_unc_or_device_path(path):
        return True
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _has_reparse_in_chain(path: Path) -> bool:
    if _is_unc_or_device_path(path):
        return True
    for p in (*reversed(path.parents), path):
        if p == Path(p.anchor):
            continue
        if _is_reparse_or_link(p):
            return True
    return False


def _current_user_sid_win32() -> str:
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
        raise OSError('OpenProcessToken failed')
    try:
        needed = wt.DWORD(0)
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not (0 < needed.value <= 65536):
            raise OSError('GetTokenInformation size failed')
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buf, needed.value, ctypes.byref(needed)):
            raise OSError('GetTokenInformation read failed')
        sid_ptr = ctypes.c_void_p.from_buffer(buf)
        str_sid = ctypes.c_wchar_p()
        if not advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
            raise OSError('ConvertSidToStringSidW failed')
        try:
            sid = str_sid.value or ''
        finally:
            kernel.LocalFree(str_sid)
    finally:
        kernel.CloseHandle(token)
    if not sid.startswith('S-1-'):
        raise OSError('invalid user SID')
    return sid


def _read_regular_file_bounded_win32(path: Path, max_bytes: int) -> bytes | None:
    import ctypes
    import ctypes.wintypes as wt

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ('dwFileAttributes', wt.DWORD),
            ('ftCreationTimeLow', wt.DWORD),
            ('ftCreationTimeHigh', wt.DWORD),
            ('ftLastAccessTimeLow', wt.DWORD),
            ('ftLastAccessTimeHigh', wt.DWORD),
            ('ftLastWriteTimeLow', wt.DWORD),
            ('ftLastWriteTimeHigh', wt.DWORD),
            ('dwVolumeSerialNumber', wt.DWORD),
            ('nFileSizeHigh', wt.DWORD),
            ('nFileSizeLow', wt.DWORD),
            ('nNumberOfLinks', wt.DWORD),
            ('nFileIndexHigh', wt.DWORD),
            ('nFileIndexLow', wt.DWORD),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.GetFileType.argtypes = [ctypes.c_void_p]
    kernel.GetFileType.restype = wt.DWORD
    kernel.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    kernel.GetFileInformationByHandle.restype = wt.BOOL
    kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    kernel.ReadFile.restype = wt.BOOL
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = wt.BOOL

    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    handle = kernel.CreateFileW(
        str(path),
        0x80000000,  # GENERIC_READ
        0x7,  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
        None,
        3,  # OPEN_EXISTING
        0x00200000,  # FILE_FLAG_OPEN_REPARSE_POINT
        None,
    )
    if handle == INVALID_HANDLE_VALUE or handle is None:
        err = ctypes.get_last_error()
        if err in (2, 3):  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
            return None
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    try:
        if kernel.GetFileType(ctypes.c_void_p(handle)) != 1:  # FILE_TYPE_DISK
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        info = _BY_HANDLE_FILE_INFORMATION()
        if not kernel.GetFileInformationByHandle(ctypes.c_void_p(handle), ctypes.byref(info)):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if info.dwFileAttributes & (0x400 | 0x10):  # REPARSE_POINT | DIRECTORY
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        file_size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
        if file_size > max_bytes:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        chunks: list[bytes] = []
        total = 0
        buf = ctypes.create_string_buffer(65536)
        n_read = wt.DWORD(0)
        while True:
            want = min(65536, max_bytes - total + 1)
            if not kernel.ReadFile(ctypes.c_void_p(handle), buf, want, ctypes.byref(n_read), None):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            if n_read.value == 0:
                break
            total += n_read.value
            if total > max_bytes:
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            chunks.append(buf.raw[:n_read.value])
        return b''.join(chunks)
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def _read_regular_file_bounded(path: Path, max_bytes: int) -> bytes | None:
    if _is_reparse_or_link(path):
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    if os.name == 'nt':
        return _read_regular_file_bounded_win32(path, max_bytes)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            chunks.append(chunk)
        return b''.join(chunks)
    finally:
        os.close(fd)


def _write_exclusive_private_file_win32(path: Path, data: bytes) -> None:
    import ctypes
    import ctypes.wintypes as wt

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ('nLength', wt.DWORD),
            ('lpSecurityDescriptor', ctypes.c_void_p),
            ('bInheritHandle', wt.BOOL),
        ]

    sid = _current_user_sid_win32()
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    ]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wt.BOOL
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    kernel.WriteFile.restype = wt.BOOL
    kernel.FlushFileBuffers.argtypes = [ctypes.c_void_p]
    kernel.FlushFileBuffers.restype = wt.BOOL
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p

    sec_desc = ctypes.c_void_p()
    sddl = f'D:P(A;;FA;;;{sid})'
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sec_desc), None):
        raise OSError('ConvertStringSecurityDescriptorToSecurityDescriptorW failed')
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    try:
        sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), sec_desc.value, 0)
        handle = kernel.CreateFileW(
            str(path),
            0x40000000,  # GENERIC_WRITE
            0,
            ctypes.byref(sa),
            1,  # CREATE_NEW
            0x80 | 0x00200000,  # FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT
            None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            err = ctypes.get_last_error()
            if err in (80, 183):  # ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS
                raise FileExistsError(str(path))
            raise OSError(f'CreateFileW private write failed ({err})')
        try:
            view = memoryview(data)
            written_total = 0
            while written_total < len(data):
                chunk = bytes(view[written_total:written_total + 65536])
                n_written = wt.DWORD(0)
                if not kernel.WriteFile(ctypes.c_void_p(handle), chunk, len(chunk), ctypes.byref(n_written), None):
                    raise OSError('WriteFile failed')
                if n_written.value <= 0:
                    raise OSError('short write')
                written_total += n_written.value
            if not kernel.FlushFileBuffers(ctypes.c_void_p(handle)):
                raise OSError('FlushFileBuffers failed')
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    finally:
        kernel.LocalFree(sec_desc)


def _write_exclusive_private_file(path: Path, data: bytes) -> None:
    if os.name == 'nt':
        _write_exclusive_private_file_win32(path, data)
        return
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_BINARY', 0)
    )
    fd = os.open(str(path), flags, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(data):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError('short write')
            written += n
        os.fsync(fd)
    finally:
        os.close(fd)


def _delete_verified_regular_file(path: Path, expected_bytes: bytes) -> bool:
    """Atomically verify and delete a small regular file only if it still matches expected_bytes."""
    if _is_reparse_or_link(path):
        return False
    if os.name == 'nt':
        import ctypes
        import ctypes.wintypes as wt

        class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
            _fields_ = [
                ('dwFileAttributes', wt.DWORD),
                ('ftCreationTimeLow', wt.DWORD),
                ('ftCreationTimeHigh', wt.DWORD),
                ('ftLastAccessTimeLow', wt.DWORD),
                ('ftLastAccessTimeHigh', wt.DWORD),
                ('ftLastWriteTimeLow', wt.DWORD),
                ('ftLastWriteTimeHigh', wt.DWORD),
                ('dwVolumeSerialNumber', wt.DWORD),
                ('nFileSizeHigh', wt.DWORD),
                ('nFileSizeLow', wt.DWORD),
                ('nNumberOfLinks', wt.DWORD),
                ('nFileIndexHigh', wt.DWORD),
                ('nFileIndexLow', wt.DWORD),
            ]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.GetFileType.argtypes = [ctypes.c_void_p]
        kernel.GetFileType.restype = wt.DWORD
        kernel.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
        kernel.GetFileInformationByHandle.restype = wt.BOOL
        kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
        kernel.ReadFile.restype = wt.BOOL
        kernel.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD]
        kernel.SetFileInformationByHandle.restype = wt.BOOL
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = wt.BOOL

        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        handle = kernel.CreateFileW(
            str(path),
            0x80000000 | 0x00010000,  # GENERIC_READ | DELETE
            0x7,  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
            None,
            3,  # OPEN_EXISTING
            0x00200000,  # FILE_FLAG_OPEN_REPARSE_POINT
            None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            return False
        try:
            if kernel.GetFileType(ctypes.c_void_p(handle)) != 1:
                return False
            info = _BY_HANDLE_FILE_INFORMATION()
            if not kernel.GetFileInformationByHandle(ctypes.c_void_p(handle), ctypes.byref(info)):
                return False
            if info.dwFileAttributes & (0x400 | 0x10):
                return False
            file_size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
            if file_size > 128 or file_size != len(expected_bytes):
                return False
            buf = ctypes.create_string_buffer(max(1, file_size + 1))
            n_read = wt.DWORD(0)
            if not kernel.ReadFile(ctypes.c_void_p(handle), buf, file_size + 1, ctypes.byref(n_read), None):
                return False
            if buf.raw[:n_read.value] != expected_bytes:
                return False
            disp = ctypes.c_ubyte(1)
            return bool(kernel.SetFileInformationByHandle(ctypes.c_void_p(handle), 4, ctypes.byref(disp), 1))
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        current = _read_regular_file_bounded(path, 128)
    except (lp.LocalProfilesError, OSError):
        return False
    if current != expected_bytes or _is_reparse_or_link(path):
        return False
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _is_pid_alive(pid: int) -> bool:
    if type(pid) is not int or pid <= 0 or pid > 0x7FFFFFFF:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes as wt

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        kernel32.GetExitCodeProcess.restype = wt.BOOL
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED => process exists
        try:
            code = wt.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _has_unsafe_vis_chars(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 or c in _BIDI_UNSAFE_CHARS for c in value)


@dataclass(frozen=True)
class _ProfileEntry:
    ref: str
    name: str
    label: str
    profile_id: str
    home: str


@dataclass
class _LiveSessionState:
    attached: bool = False
    execution_state: str = 'idle'
    execution_generation: int | None = None
    active_tool: str | None = None
    stage: str | None = None
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    replay_epoch: str | None = None
    last_sequence: int | None = None
    streaming_text: str = ''
    delta_pending: str = ''
    delta_pending_offset: int = 0
    delta_last_flush_mono: float = 0.0
    delta_flush_handle: Any = None
    ops_last_emit_mono: float = 0.0
    ops_flush_handle: Any = None
    ops_pending_emit: bool = False
    list_ops_last_emit_mono: float = 0.0
    operations: list[dict[str, Any]] = field(default_factory=list)
    # Local ordering also covers unnumbered events and concurrent RPC snapshots.
    revision: int = 0

    def cancel_pending_delta_timer(self) -> None:
        handle = self.delta_flush_handle
        self.delta_flush_handle = None
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()

    def cancel_pending_ops_timer(self) -> None:
        handle = self.ops_flush_handle
        self.ops_flush_handle = None
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()

    def finish_turn(self) -> None:
        self.revision += 1
        self.execution_state = 'idle'
        self.active_tool = None
        self.stage = None
        self.streaming_text = ''
        self.delta_pending = ''
        self.delta_pending_offset = 0
        self.delta_last_flush_mono = 0.0
        self.cancel_pending_delta_timer()
        self.cancel_pending_ops_timer()
        self.ops_pending_emit = False
        self.ops_last_emit_mono = 0.0
        self.list_ops_last_emit_mono = 0.0
        self.retire_prompts(self.execution_generation)

    def retire_prompts(self, generation: int | None) -> None:
        for prompt_id, item in list(self.pending.items()):
            requested = item.get('execution_generation')
            if generation is None or requested is None or requested <= generation:
                self.pending.pop(prompt_id, None)


_MAX_LIVE_OPERATIONS = 64
_LIVE_OPS_FULL_DETAIL_TAIL = 30
_LIVE_OPS_EMIT_INTERVAL_S = 0.45
_LIVE_LIST_OPS_EMIT_INTERVAL_S = 1.0


def _serialize_live_operations(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep args_summary/result_preview only on the newest live ops to save mobile bandwidth."""
    total = len(ops)
    cutoff = max(0, total - _LIVE_OPS_FULL_DETAIL_TAIL)
    out: list[dict[str, Any]] = []
    for idx, op in enumerate(ops):
        if idx < cutoff:
            slim = {k: v for k, v in op.items() if k not in ('args_summary', 'result_preview')}
            out.append(slim)
        else:
            out.append(dict(op))
    return out


def _redact_op_value(val: Any, depth: int = 0) -> Any:
    if depth > 4:
        return '…'
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in list(val.items())[:12]:
            ks = str(k)
            if _SECRET_OP_KEY_RE.search(ks):
                out[ks] = '[redacted]'
            else:
                out[ks] = _redact_op_value(v, depth + 1)
        return out
    if isinstance(val, list):
        return [_redact_op_value(x, depth + 1) for x in val[:8]]
    if isinstance(val, str):
        cleaned = redact_operation_text(' '.join(val.split()))
        if len(cleaned) > 160:
            cleaned = cleaned[:159] + '…'
        return cleaned
    return val


def _summarize_tool_args(payload: dict[str, Any]) -> str | None:
    raw_args = payload.get('args') or payload.get('tool_args') or payload.get('arguments') or payload.get('input')
    if raw_args is None:
        for k in ('command', 'path', 'file_path', 'url', 'query', 'summary'):
            v = payload.get(k)
            if isinstance(v, str) and v.strip():
                raw_args = {k: v.strip()}
                break
    if raw_args is None:
        return None
    if isinstance(raw_args, str):
        s = raw_args.strip()
        if s.startswith('{'):
            with contextlib.suppress(ValueError):
                raw_args = json.loads(s)
    if isinstance(raw_args, dict):
        redacted = _redact_op_value(raw_args)
        parts = []
        for k, v in redacted.items():
            parts.append(f'{k}={v}')
        summary = ', '.join(parts)
    else:
        summary = str(_redact_op_value(raw_args))
    summary = redact_operation_text(' '.join(summary.split())).strip()
    if not summary:
        return None
    return summary[:240]


def _summarize_tool_result(payload: dict[str, Any]) -> str | None:
    raw = payload.get('result') or payload.get('output') or payload.get('content') or payload.get('error') or payload.get('summary')
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        text = json.dumps(_redact_op_value(raw), ensure_ascii=False)
    else:
        text = str(raw)
    text = redact_operation_text(text).strip()
    if not text:
        return None
    return text[:1024]


_VALID_REASONING_EFFORTS = frozenset({'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'reset'})
_REASONING_EFFORT_ORDER = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
_EFFORT_NON_FALLBACK_REFUSALS = (
    'session_busy',
    'permission_denied',
    'not_found',
    'revision_conflict',
    'stale_generation',
    'admission_conflict',
    'runtime_coordination_required',
    'compression_checkpoint_required',
    'model_resolution_failed',
)
_EFFORT_REFUSAL_TOKENS = ('invalid_params', 'unsupported', 'reasoning', 'effort')


def _effort_fallback_candidates(requested: str) -> list[str]:
    if requested not in _REASONING_EFFORT_ORDER:
        return []
    idx = _REASONING_EFFORT_ORDER.index(requested)
    lower = [_REASONING_EFFORT_ORDER[i] for i in range(idx - 1, -1, -1)]
    higher = [_REASONING_EFFORT_ORDER[i] for i in range(idx + 1, len(_REASONING_EFFORT_ORDER))]
    return lower + higher


def _is_effort_refusal(exc: _RpcError) -> bool:
    haystack = f'{exc.code} {exc}'.lower()
    if any(tok in haystack for tok in _EFFORT_NON_FALLBACK_REFUSALS):
        return False
    return any(tok in haystack for tok in _EFFORT_REFUSAL_TOKENS)
_MAX_STREAMING_CHARS = 65536
_MODEL_OPTIONS_CACHE_TTL_S = 60.0
_SKILLS_CACHE_TTL_S = 15.0
_USAGE_EST_RE = re.compile(r'Estimated\s+context:\s*~?([\d,]+)\s*tokens', re.IGNORECASE)
_USAGE_CTX_RATIO_RE = re.compile(r'Context:\s*~?([\d,]+)\s*/\s*([\d,]+)', re.IGNORECASE)
_RPC_REFUSAL_TOKENS = (
    'invalid_params',
    'model_resolution_failed',
    'session_busy',
    'unsupported_compress_options',
    'permission_denied',
    'not_found',
    'compression_checkpoint_required',
    'runtime_coordination_required',
    'admission_conflict',
    'revision_conflict',
    'stale_generation',
)


def _is_rpc_refusal(exc: _RpcError) -> bool:
    haystack = f'{exc.code} {exc}'.lower()
    return any(tok in haystack for tok in _RPC_REFUSAL_TOKENS)


def profile_ref_for_home(home: str) -> str:
    norm = os.path.normcase(canonical_hermes_home(home))
    return f'lp-{uuid.uuid5(_STOCK_PROFILE_NS, norm)}'


def _clean_label(value: Any, fallback: str) -> str:
    raw = str(value).strip() if isinstance(value, str) else ''
    cleaned = ''.join(c for c in raw if 32 <= ord(c) != 127).strip()
    if not cleaned:
        cleaned = ''.join(c for c in fallback if 32 <= ord(c) != 127).strip() or 'Hermes'
    return cleaned[:64]


def _opaque_project_id(raw_pid: str, resolved_path: Path | None = None) -> str:
    """Return a deterministic opaque project ID that never leaks PC filesystem paths (FR-064, M2)."""
    seed = os.path.normcase(os.path.normpath(str(resolved_path))) if resolved_path is not None else raw_pid
    digest_hex = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]
    return f'prj_{digest_hex}'


def _utf16_len(text: str) -> int:
    """Return length in UTF-16 code units to match Android/Kotlin String.length for emoji/non-BMP chars (N1)."""
    return len(text.encode('utf-16-le', 'surrogatepass')) // 2


def _safe_project_label(raw_label: str, fallback: str = 'Project') -> str:
    """Ensure wire project labels never expose raw PC filesystem paths, including ~/... (M2, N11)."""
    s = raw_label.strip() if isinstance(raw_label, str) else ''
    if s and ('\\' in s or ':/' in s or s.startswith(('/', '~/', './', '../')) or s.count('/') >= 2):
        tail = s.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1].strip()
        if tail:
            s = tail
    return _clean_label(s, fallback)


def _extract_project_map(tree_payload: Any) -> dict[str, tuple[str, str]]:
    """Map session_id -> (opaque_project_id, safe_project_name) from stock /api/profiles/projects/tree."""
    mapping: dict[str, tuple[str, str]] = {}
    if not isinstance(tree_payload, dict):
        return mapping
    projects = tree_payload.get('projects')
    if not isinstance(projects, list):
        return mapping

    def _collect(items: Any, pid: str, pname: str) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str) and item:
                mapping.setdefault(item, (pid, pname))
            elif isinstance(item, dict):
                sid = item.get('session_id') or item.get('id')
                if isinstance(sid, str) and sid:
                    mapping.setdefault(sid, (pid, pname))

    for proj in projects:
        if not isinstance(proj, dict):
            continue
        raw_pid = str(proj.get('id') or proj.get('mergeKey') or proj.get('project_id') or '').strip()
        raw_label = str(proj.get('label') or proj.get('name') or proj.get('title') or raw_pid).strip()
        if not raw_pid or not raw_label:
            continue
        raw_path = proj.get('path') or proj.get('cwd') or proj.get('root') or proj.get('workspace')
        resolved_path: Path | None = None
        if isinstance(raw_path, str) and raw_path.strip() and not _is_unc_or_device(raw_path.strip()):
            cand = Path(os.path.normpath(os.path.expanduser(raw_path.strip())))
            if cand.is_absolute() and '..' not in cand.parts:
                resolved_path = cand
        opaque_pid = _opaque_project_id(raw_pid, resolved_path)
        pname = _safe_project_label(raw_label, 'Project')
        _collect(proj.get('sessions'), opaque_pid, pname)
        _collect(proj.get('session_ids'), opaque_pid, pname)
        _collect(proj.get('sessionIds'), opaque_pid, pname)
        _collect(proj.get('previewSessions'), opaque_pid, pname)
        for group_key in ('branches', 'worktrees', 'lanes'):
            groups = proj.get(group_key)
            if isinstance(groups, list):
                for grp in groups:
                    if isinstance(grp, dict):
                        _collect(grp.get('sessions'), opaque_pid, pname)
                        _collect(grp.get('session_ids'), opaque_pid, pname)
    return mapping


def _extract_project_roots(tree_payload: Any) -> list[Path]:
    """Extract existing project directory paths from stock /api/profiles/projects/tree."""
    roots: list[Path] = []
    seen: set[Path] = set()
    if not isinstance(tree_payload, dict):
        return roots

    def _visit(node: Any, depth: int) -> None:
        if depth > 12:
            return
        if isinstance(node, list):
            for item in node:
                _visit(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        for key in ('path', 'cwd', 'root', 'workspace'):
            val = node.get(key)
            if isinstance(val, str) and val.strip():
                raw = val.strip()
                if not _is_unc_or_device(raw):
                    p = Path(raw)
                    if '..' not in p.parts and p.is_absolute() and p not in seen:
                        seen.add(p)
                        roots.append(p)
                break
        for child_key in ('projects', 'repos', 'groups', 'branches', 'worktrees', 'lanes', 'sessions'):
            child = node.get(child_key)
            if isinstance(child, list):
                _visit(child, depth + 1)

    projects = tree_payload.get('projects')
    if isinstance(projects, list):
        _visit(projects, 0)
    return roots


def _extract_project_catalog(tree_payload: Any) -> tuple[list[dict[str, Any]], dict[str, tuple[str, Path]]]:
    """Extract safe opaque wire project choices (zero raw PC paths) + server-side opaque_id -> (stock_id, Path) map."""
    catalog: list[dict[str, Any]] = []
    paths_by_id: dict[str, tuple[str, Path]] = {}
    if not isinstance(tree_payload, dict):
        return catalog, paths_by_id
    projects = tree_payload.get('projects')
    if not isinstance(projects, list):
        return catalog, paths_by_id
    seen_ids: set[str] = set()
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        if proj.get('isNoProject') is True:
            continue
        raw_pid = str(proj.get('id') or proj.get('mergeKey') or proj.get('project_id') or '').strip()
        label = str(proj.get('label') or proj.get('name') or proj.get('title') or '').strip()
        raw_path = proj.get('path') or proj.get('cwd') or proj.get('root') or proj.get('workspace')
        if not raw_pid or not label or len(raw_pid) > 512:
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in raw_pid):
            continue
        if not isinstance(raw_path, str) or not raw_path.strip() or _is_unc_or_device(raw_path.strip()):
            continue
        p = Path(os.path.normpath(os.path.expanduser(raw_path.strip())))
        if not p.is_absolute() or '..' in p.parts or p == Path(p.anchor) or _has_reparse_in_chain(p):
            continue
        opaque_id = _opaque_project_id(raw_pid, p)
        if opaque_id in seen_ids:
            continue
        clean_label = _safe_project_label(label, p.name or 'Project')
        raw_count = proj.get('sessionCount')
        if raw_count is None:
            raw_count = proj.get('session_count')
        if raw_count is None and isinstance(proj.get('sessionIds'), list):
            raw_count = len(proj['sessionIds'])
        session_count = raw_count if type(raw_count) is int and raw_count >= 0 else 0
        seen_ids.add(opaque_id)
        paths_by_id[opaque_id] = (raw_pid, p)
        catalog.append({
            'project_id': opaque_id,
            'label': clean_label,
            'session_count': session_count,
        })
    return catalog, paths_by_id


def _normalize_pending_item(raw: Any, default_kind: str = 'approval') -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    pid = raw.get('prompt_id') or raw.get('id') or raw.get('request_id')
    if not isinstance(pid, str) or not pid.strip():
        return None
    raw_kind = raw.get('kind')
    if raw_kind is not None and str(raw_kind).strip():
        kind = str(raw_kind).strip().lower()
    else:
        kind = default_kind
    if kind not in ('approval', 'tool_approval', 'clarify'):
        return None
    egen: int | None = None
    if 'execution_generation' in raw and raw.get('execution_generation') is not None:
        raw_egen = raw.get('execution_generation')
        if type(raw_egen) is not int or raw_egen < 0:
            return None
        egen = raw_egen
    item: dict[str, Any] = {
        'kind': kind,
        'prompt_id': pid.strip(),
        'execution_generation': egen,
    }
    if kind == 'clarify':
        q = raw.get('question') or raw.get('prompt') or raw.get('description') or ''
        item['question'] = str(q)
        choices = raw.get('choices') or raw.get('options')
        if isinstance(choices, list):
            normalized_choices = [str(c) for c in choices if c is not None][:20]
            item['choices'] = normalized_choices
            item['options'] = list(normalized_choices)
    else:
        for key in ('tool_name', 'command', 'description', 'risk', 'title'):
            if isinstance(raw.get(key), str) and raw[key]:
                item[key] = raw[key]
        tool_label = item.get('tool_name') or (raw.get('tool') if isinstance(raw.get('tool'), str) and raw.get('tool') else None) or (raw.get('name') if isinstance(raw.get('name'), str) and raw.get('name') else None)
        if tool_label:
            item['tool_name'] = tool_label
            item['tool'] = tool_label
        summary = (
            (raw.get('summary') if isinstance(raw.get('summary'), str) and raw.get('summary') else None)
            or item.get('command')
            or item.get('description')
            or item.get('title')
        )
        if summary:
            item['summary'] = summary
        if 'choices' in raw:
            raw_choices = raw.get('choices')
            if not isinstance(raw_choices, list):
                return None
            allowed = [str(c) for c in raw_choices if c in ('once', 'deny')]
            if not allowed:
                return None
            item['choices'] = allowed
        else:
            item['choices'] = ['once', 'deny']
    return item


class _RpcError(RuntimeError):
    def __init__(self, code: Any, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


class StockHermesBackend:
    """Direct zero-patch backend for stock Hermes Gateway (``backend_mode: "stock"``)."""

    def __init__(
        self,
        hermes_home: str | Path,
        *,
        profile: str = 'default',
        allow_mutations: bool = True,
        allow_images: bool = True,
        control_transport: ControlTransport | None = None,
        on_live_event: Callable[[dict[str, Any]], Any] | None = None,
        pc_id: str | None = None,
    ) -> None:
        if profile != 'default':
            raise ValueError('only default profile is supported')
        if allow_images and not allow_mutations:
            raise ValueError('images require explicit mutation consent')
        self._raw_hermes_home = str(hermes_home)
        self._hermes_home = canonical_hermes_home(hermes_home)
        self._profile = profile
        self._allow_mutations = bool(allow_mutations)
        self._allow_images = bool(allow_images)
        self._control_transport = control_transport
        self.on_live_event = on_live_event

        self.local_profiles_pc = pc_id if pc_id else stock_pc_identity(self._hermes_home)
        self._cursor_secret = secrets.token_bytes(32)
        self._closed = False
        self._generation = 0

        self._instance_id: str | None = None
        self._authority_epoch: int | None = None
        self._api_origin: str | None = None
        self._profiles: dict[str, _ProfileEntry] = {}
        self._profiles_by_name: dict[str, _ProfileEntry] = {}

        self._connect_lock = asyncio.Lock()
        self._ticket_lock = asyncio.Lock()
        self._http_client: httpx.AsyncClient | None = None
        self._http_tickets: dict[str, tuple[str, float]] = {}
        self._last_health_ok_mono: float = 0.0
        self._last_profiles_refresh_mono: float = 0.0
        self._last_served_profiles_sig: Any = None
        self._last_media_roots_synced: dict[str, list[Path]] | None = None
        self._last_ws_roots_synced: dict[str, list[Path]] | None = None
        self._consecutive_rpc_timeouts: int = 0
        self._ws_stale: bool = False
        self._ops_steps_cache: dict[tuple[str, str, str, str], tuple[float, list[dict[str, Any]]]] = {}

        self._ws: Any = None
        self._ws_reader: asyncio.Task[None] | None = None
        self._ws_next_id = 0
        self._ws_pending: dict[int, asyncio.Future[Any]] = {}
        self._live_sessions: dict[tuple[str, str], _LiveSessionState] = {}
        self._session_titles: dict[tuple[str, str], str] = {}
        self._session_meta: dict[tuple[str, str], dict[str, Any]] = {}
        self._bg_active_sessions: set[tuple[str, str, str]] = set()
        self._deferred_terminal_notifications: dict[
            tuple[str, str, str, int, str],
            tuple[str, str, str, dict[str, Any], str, str | None, int | None, int],
        ] = {}
        self._deferred_overflow_queues: dict[
            tuple[str, str],
            deque[tuple[str, str, str, dict[str, Any], str, str | None, int | None, int]],
        ] = {}
        self._deferred_overflow_count = 0
        self._bg_title_refresh_at: dict[str, float] = {}
        self._bg_attach_offset: dict[str, int] = {}
        self._recent_models: dict[str, list[str]] = {}
        self._model_options_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._model_options_cache_ver: dict[tuple[str, str], int] = {}
        self._model_options_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._skills_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
        self._signal_consumer = None
        self._metadata_store = None
        self._profile_workspace_roots: dict[str, set[Path]] = {}
        self._profile_project_roots: dict[str, set[Path]] = {}
        self._project_catalog: dict[str, list[dict[str, Any]]] = {}
        self._project_paths_by_profile: dict[str, dict[str, Path]] = {}
        self._project_reads: dict[tuple[int, str], asyncio.Task[dict[str, tuple[str, str]]]] = {}
        self._profile_session_roots: dict[str, set[Path]] = {}
        self._profile_media_roots: dict[str, list[Path]] = {}
        self.on_profile_workspace_roots_discovered: Callable[[str, list[Path]], None] | None = None
        self.on_profile_workspace_roots_synced: Callable[[dict[str, list[Path]]], None] | None = None
        self.on_profile_media_roots_synced: Callable[[dict[str, list[Path]]], None] | None = None
        self.on_live_stream_event: Callable[[dict[str, Any]], Any] | None = None
        self.on_activity_changed: Callable[[], Any] | None = None

    def _evict_session_maps_if_needed(self, max_entries: int = 512) -> None:
        if len(self._live_sessions) > max_entries:
            evictable = [
                k for k, st in self._live_sessions.items()
                if st.execution_state != 'running' and not st.pending
            ]
            for k in evictable:
                if len(self._live_sessions) <= max_entries:
                    break
                st = self._live_sessions.pop(k, None)
                if st is not None:
                    st.cancel_pending_delta_timer()
                    st.cancel_pending_ops_timer()
        meta_cap = max(max_entries, 2048)
        for mapping in (self._session_titles, self._session_meta):
            while len(mapping) > meta_cap:
                mapping.pop(next(iter(mapping)), None)

    def get_push_context(self, profile_ref: str, session_id: str) -> tuple[str | None, str | None]:
        entry = self._profiles.get(profile_ref)
        if entry is None:
            return None, None
        title = self._session_titles.get((entry.name, session_id))
        return entry.label, title

    def get_push_metadata(self, profile_ref: str, session_id: str) -> dict[str, Any]:
        entry = self._profiles.get(profile_ref)
        if entry is None:
            return {'metadata_unknown': True}
        stored = self._session_meta.get((entry.name, session_id))
        if stored is None:
            meta: dict[str, Any] = {'metadata_unknown': True}
        else:
            meta = dict(stored)
        meta.setdefault('profile_name', entry.name)
        meta.setdefault('profile_label', entry.label)
        if (entry.name, session_id) in self._session_titles:
            meta.setdefault('chat_title', self._session_titles[(entry.name, session_id)])
        return meta

    def discovered_profile_workspace_roots(self) -> dict[str, list[Path]]:
        return {pref: list(roots) for pref, roots in self._profile_workspace_roots.items()}

    def discovered_profile_media_roots(self) -> dict[str, list[Path]]:
        return {pref: list(roots) for pref, roots in self._profile_media_roots.items()}

    def _record_profile_workspace_roots(self, profile_ref: str, candidates: list[Path]) -> None:
        new_roots: set[Path] = set()
        for item in candidates:
            raw_str = str(item).strip()
            if not raw_str or _is_unc_or_device(raw_str):
                continue
            try:
                expanded = os.path.expanduser(raw_str)
                if _is_unc_or_device(expanded):
                    continue
                p = Path(os.path.normpath(expanded))
            except OSError:
                continue
            if not p.is_absolute() or '..' in p.parts or p == Path(p.anchor):
                continue
            if _has_reparse_in_chain(p):
                continue
            new_roots.add(p)
        prev = self._profile_workspace_roots.get(profile_ref)
        if prev == new_roots:
            return
        self._profile_workspace_roots[profile_ref] = new_roots
        cb = self.on_profile_workspace_roots_discovered
        if callable(cb):
            with contextlib.suppress(Exception):
                cb(profile_ref, list(new_roots))

    def _merge_profile_workspace_roots(self, profile_ref: str) -> None:
        union = (
            self._profile_project_roots.get(profile_ref, set())
            | self._profile_session_roots.get(profile_ref, set())
        )
        self._record_profile_workspace_roots(profile_ref, list(union))

    @property
    def configured(self) -> bool:
        return bool(self._hermes_home)

    @property
    def connected(self) -> bool:
        return bool(
            not self._closed
            and self._instance_id is not None
            and self._authority_epoch is not None
            and self._api_origin is not None
            and self._ws is not None
            and not self._ws_stale
            and self._ws_reader is not None
            and not self._ws_reader.done()
        )

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def _expected_runtime(self) -> tuple[str, str, int] | None:
        if self._instance_id is None or self._authority_epoch is None:
            return None
        return (self._instance_id, self._hermes_home, self._authority_epoch)

    @property
    def local_profiles_available(self) -> bool:
        return self.connected

    @property
    def local_profiles_write_available(self) -> bool:
        return self.connected and self._allow_mutations

    @property
    def signals_available(self) -> bool:
        return False

    @property
    def signal_buffers(self) -> None:
        return None

    def _binding(self) -> tuple[str, str | None, str | None, int | None]:
        if self._instance_id is None or self._authority_epoch is None:
            return (self._profile, None, None, None)
        return (self._profile, self._instance_id, self._hermes_home, self._authority_epoch)

    def bind_metadata_store(self, store: Any) -> None:
        self._metadata_store = store

    def set_signal_consumer(self, consumer: Any) -> None:
        self._signal_consumer = consumer

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            # trust_env=False prevents system HTTP proxies from intercepting loopback calls.
            self._http_client = httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=15.0,
            )
        return self._http_client

    async def _drop_ws(self) -> None:
        ws, self._ws = self._ws, None
        reader, self._ws_reader = self._ws_reader, None
        pending = list(self._ws_pending.values())
        self._ws_pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(BackendUnavailable('stock Hermes WebSocket disconnected'))
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        if reader is not None and not reader.done() and reader is not asyncio.current_task():
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader

    def _clear_live_sessions_with_refresh(self, *, reason: str = 'ws_reconnect') -> None:
        """Cancel pending delta timers and notify connected mobile clients to resync after WS reset (N9)."""
        previous = list(self._live_sessions.items())
        self._live_sessions.clear()
        for (pname, sid), st in previous:
            st.cancel_pending_delta_timer()
            st.cancel_pending_ops_timer()
            st.ops_pending_emit = False
            if st.execution_state == 'running' or st.streaming_text or st.operations:
                st.execution_state = 'unknown'
                st.streaming_text = ''
                st.delta_pending = ''
                st.operations.clear()
                self._emit_live_stream(pname, sid, 'chat_refresh', st, reason=reason)

    async def _reset_runtime(self) -> None:
        await self._drop_ws()
        old_client = self._http_client
        self._http_client = None
        if old_client is not None:
            with contextlib.suppress(Exception):
                await old_client.aclose()
        self._http_tickets.clear()
        self._last_health_ok_mono = 0.0
        self._last_profiles_refresh_mono = 0.0
        self._last_served_profiles_sig = None
        self._consecutive_rpc_timeouts = 0
        self._ops_steps_cache.clear()
        self._clear_live_sessions_with_refresh(reason='runtime_reset')
        self._bg_active_sessions.clear()
        self._deferred_terminal_notifications.clear()
        self._deferred_overflow_queues.clear()
        self._deferred_overflow_count = 0
        self._bg_title_refresh_at.clear()
        self._bg_attach_offset.clear()
        self._model_options_cache.clear()
        self._model_options_cache_ver.clear()
        self._model_options_locks.clear()
        self._skills_cache.clear()
        self._generation += 1

    async def _mint_native_http_ticket(self, profile_id: str, *, force_refresh: bool = False) -> str:
        async with self._ticket_lock:
            now = time.monotonic()
            if not force_refresh:
                cached = self._http_tickets.get(profile_id)
                if cached is not None and cached[1] > now:
                    return cached[0]
            if self._instance_id is None:
                raise BackendUnavailable('stock Hermes not identified')
            try:
                minted = await mint_ticket(
                    self._hermes_home,
                    profile_id=profile_id,
                    instance_id=self._instance_id,
                    purpose='native-http',
                    transport=self._control_transport,
                )
            except StockControlError as exc:
                raise BackendUnavailable('native-http ticket unavailable') from exc
            ttl = min(20.0, max(5.0, float(minted['expires_in_seconds']) - 8.0))
            self._http_tickets[profile_id] = (minted['ticket'], now + ttl)
            return minted['ticket']

    async def _native_http(
        self,
        profile_id: str,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._api_origin:
            raise BackendUnavailable('stock Hermes origin unavailable')
        url = self._api_origin + path
        for attempt in range(2):
            client = self._get_http_client()
            ticket = await self._mint_native_http_ticket(profile_id, force_refresh=attempt > 0)
            # Never send an Origin header on native-http requests.
            headers = {'X-Hermes-Gateway-Ticket': ticket}
            try:
                resp = await client.request(method, url, params=params, json=json_body, headers=headers)
            except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
                if method.upper() == 'GET' and attempt == 0:
                    stale = self._http_client
                    self._http_client = None
                    if stale is not None:
                        with contextlib.suppress(Exception):
                            await stale.aclose()
                    continue
                raise BackendUnavailable('stock Hermes HTTP unavailable') from exc
            except httpx.HTTPError as exc:
                raise BackendUnavailable('stock Hermes HTTP unavailable') from exc
            if resp.status_code in (401, 403) and attempt == 0:
                self._http_tickets.pop(profile_id, None)
                continue
            if resp.status_code >= 400:
                raise BackendUnavailable(f'stock Hermes HTTP {resp.status_code}')
            try:
                data = resp.json()
            except ValueError as exc:
                raise BackendUnavailable('stock Hermes invalid JSON') from exc
            if not isinstance(data, dict):
                raise BackendUnavailable('stock Hermes invalid JSON object')
            return data
        raise BackendUnavailable('stock Hermes HTTP authorization failed')

    async def _refresh_profiles(
        self, served_profiles: list[dict[str, str]], *, discover_projects: bool = True,
    ) -> None:
        if not served_profiles:
            served_profiles = [{'profile_id': self._hermes_home, 'home': self._hermes_home, 'name': 'default'}]

        meta_by_home: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1.0):
                data = await self._native_http(self._hermes_home, 'GET', '/api/profiles')
            items = data.get('profiles') if isinstance(data.get('profiles'), list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                p_path = item.get('path')
                if isinstance(p_path, str) and p_path:
                    norm = os.path.normcase(canonical_hermes_home(p_path))
                    meta_by_home[norm] = item

        launch_norm = os.path.normcase(self._hermes_home)
        new_profiles: dict[str, _ProfileEntry] = {}
        new_by_name: dict[str, _ProfileEntry] = {}
        for item in served_profiles:
            raw_home = canonical_hermes_home(item['home'])
            norm = os.path.normcase(raw_home)
            meta = meta_by_home.get(norm, {})
            if norm == launch_norm and not meta.get('name'):
                name = item.get('name') or 'default'
            else:
                name = str(meta.get('name') or item.get('name') or Path(raw_home).name or 'default').strip()
            label = _clean_label(
                meta.get('display_name') or meta.get('bot_title') or meta.get('name') or name,
                fallback=name,
            )
            ref = profile_ref_for_home(raw_home)
            entry = _ProfileEntry(
                ref=ref,
                name=name,
                label=label,
                profile_id=item['profile_id'],
                home=raw_home,
            )
            new_profiles[ref] = entry
            new_by_name[name] = entry
        self._profiles = new_profiles
        self._profiles_by_name = new_by_name
        active_refs = set(new_profiles)
        self._bg_attach_offset = {k: v for k, v in self._bg_attach_offset.items() if k in active_refs}
        for stale_ref in list(self._profile_workspace_roots):
            if stale_ref not in active_refs:
                self._profile_workspace_roots.pop(stale_ref, None)
        for stale_ref in list(self._profile_project_roots):
            if stale_ref not in active_refs:
                self._profile_project_roots.pop(stale_ref, None)
        for stale_ref in list(self._profile_session_roots):
            if stale_ref not in active_refs:
                self._profile_session_roots.pop(stale_ref, None)
        for stale_ref in list(self._project_catalog):
            if stale_ref not in active_refs:
                self._project_catalog.pop(stale_ref, None)
        for stale_ref in list(self._project_paths_by_profile):
            if stale_ref not in active_refs:
                self._project_paths_by_profile.pop(stale_ref, None)
        new_media_roots: dict[str, list[Path]] = {}
        for entry in new_profiles.values():
            home_path = Path(entry.home)
            new_media_roots[entry.ref] = [
                home_path / 'cache' / 'generated' / 'images',
                home_path / 'cache' / 'generated' / 'videos',
                home_path / 'cache',
                home_path / 'images',
                home_path / 'screenshots',
                home_path / 'image_cache',
                home_path / 'videos',
            ]
            if discover_projects:
                await self._read_session_projects(entry)
        self._profile_media_roots = new_media_roots
        media_snapshot = {pref: list(roots) for pref, roots in self._profile_media_roots.items()}
        media_cb = self.on_profile_media_roots_synced
        if callable(media_cb) and media_snapshot != self._last_media_roots_synced:
            self._last_media_roots_synced = media_snapshot
            with contextlib.suppress(Exception):
                media_cb(media_snapshot)
        ws_snapshot = {pref: sorted(roots) for pref, roots in self._profile_workspace_roots.items()}
        sync_cb = self.on_profile_workspace_roots_synced
        if callable(sync_cb) and ws_snapshot != self._last_ws_roots_synced:
            self._last_ws_roots_synced = ws_snapshot
            with contextlib.suppress(Exception):
                sync_cb(ws_snapshot)

    async def _open_ws(self) -> None:
        import websockets

        if not self._api_origin or not self._instance_id:
            raise BackendUnavailable('stock Hermes not identified')
        try:
            minted = await mint_ticket(
                self._hermes_home,
                profile_id=self._hermes_home,
                instance_id=self._instance_id,
                purpose='interactive',
                scope='host',
                transport=self._control_transport,
            )
        except StockControlError as exc:
            raise BackendUnavailable('interactive ticket unavailable') from exc

        ws_origin = 'ws://' + self._api_origin.removeprefix('http://')
        ws_url = f'{ws_origin}/api/ws'
        subprotocols = ['hermes-gateway-v1', f"hermes-gateway-ticket.{minted['ticket']}"]
        try:
            ws = await websockets.connect(
                ws_url,
                subprotocols=subprotocols,
                additional_headers={},
                origin=None,
                proxy=None,
                open_timeout=5.0,
                close_timeout=2.0,
                ping_interval=10.0,
                ping_timeout=10.0,
                compression=None,
                max_size=8 * 1024 * 1024,
            )
        except Exception as exc:
            raise BackendUnavailable('stock Hermes WebSocket connect failed') from exc
        self._ws = ws
        self._ws_stale = False
        self._ws_reader = asyncio.create_task(self._ws_reader_loop(ws))
        # Negotiate explicit-attachment client semantics on Stock Hermes 1.0.6+ so leftover
        # images from a failed image.attach_bytes never silently attach to future prompts (N3).
        with contextlib.suppress(Exception):
            await self._ws_rpc_on_socket(ws, 'runtime.describe', {}, timeout=3.0)

    async def _ws_rpc_on_socket(
        self, ws: Any, method: str, params: dict[str, Any], *, timeout: float = 3.0,
    ) -> Any:
        """Send one JSON-RPC call directly on an already-open WS without re-entering ensure_connected (N3)."""
        self._ws_next_id += 1
        req_id = self._ws_next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._ws_pending[req_id] = fut
        frame = json.dumps(
            {'jsonrpc': '2.0', 'id': req_id, 'method': method, 'params': params},
            separators=(',', ':'),
            ensure_ascii=False,
        )
        try:
            async with asyncio.timeout(timeout):
                await ws.send(frame)
                return await fut
        finally:
            self._ws_pending.pop(req_id, None)

    async def _ws_reader_loop(self, ws: Any) -> None:
        try:
            async for raw_frame in ws:
                if not isinstance(raw_frame, str):
                    continue
                try:
                    msg = json.loads(raw_frame)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get('id')
                if msg_id is not None and msg_id in self._ws_pending:
                    fut = self._ws_pending.pop(msg_id)
                    if not fut.done():
                        if 'error' in msg and msg['error'] is not None:
                            err = msg['error']
                            if isinstance(err, dict):
                                fut.set_exception(_RpcError(err.get('code'), str(err.get('message') or 'rpc error'), err.get('data')))
                            else:
                                fut.set_exception(_RpcError(None, str(err)))
                        else:
                            fut.set_result(msg.get('result'))
                    continue
                self._handle_ws_event(msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                self._last_health_ok_mono = 0.0
                pending = list(self._ws_pending.values())
                self._ws_pending.clear()
                self._clear_live_sessions_with_refresh(reason='ws_disconnect')
                for fut in pending:
                    if not fut.done():
                        fut.set_exception(BackendUnavailable('stock Hermes WebSocket closed'))

    def _handle_ws_event(self, msg: dict[str, Any]) -> None:
        params_obj = msg.get('params') if isinstance(msg.get('params'), dict) else None
        if msg.get('method') == 'event' and params_obj is not None:
            ev_type = str(params_obj.get('type') or params_obj.get('event') or '').strip()
            payload = (
                params_obj['payload']
                if isinstance(params_obj.get('payload'), dict)
                else (params_obj['data'] if isinstance(params_obj.get('data'), dict) else params_obj)
            )
            sid = payload.get('session_id') or params_obj.get('session_id') or msg.get('session_id')
            raw_profile = str(payload.get('profile') or params_obj.get('profile') or msg.get('profile') or '').strip()
            raw_pid = payload.get('profile_id') or params_obj.get('profile_id') or msg.get('profile_id')
        else:
            ev_type = str(msg.get('event') or msg.get('type') or msg.get('method') or '').strip()
            payload = msg.get('data') if isinstance(msg.get('data'), dict) else (params_obj or msg)
            sid = payload.get('session_id') or msg.get('session_id')
            raw_profile = str(payload.get('profile') or msg.get('profile') or '').strip()
            raw_pid = payload.get('profile_id') or msg.get('profile_id')

        pid_name: str | None = None
        if raw_pid is not None:
            if not isinstance(raw_pid, str) or not raw_pid.strip():
                return
            try:
                norm_pid = os.path.normcase(canonical_hermes_home(raw_pid.strip()))
            except ValueError:
                return
            for entry in self._profiles.values():
                entry_pid_norm: str | None = None
                try:
                    entry_pid_norm = os.path.normcase(canonical_hermes_home(entry.profile_id))
                except ValueError:
                    entry_pid_norm = os.path.normcase(entry.profile_id)
                if os.path.normcase(entry.home) == norm_pid or entry_pid_norm == norm_pid:
                    pid_name = entry.name
                    break
            if pid_name is None:
                return
            if raw_profile and raw_profile != pid_name:
                return
            pname = pid_name
        elif raw_profile:
            if raw_profile not in self._profiles_by_name:
                return
            pname = raw_profile
        else:
            pname = (
                'default'
                if len(self._profiles_by_name) == 1 and 'default' in self._profiles_by_name
                else ''
            )

        if ev_type == 'skills.changed':
            if pname and pname in self._profiles_by_name:
                for ck in [k for k in self._skills_cache if k[0] == pname]:
                    self._skills_cache.pop(ck, None)
            elif not pname:
                self._skills_cache.clear()
            return
        if not isinstance(sid, str) or not sid or not pname:
            return
        state = self._live_sessions.setdefault((pname, sid), _LiveSessionState())
        generation = payload.get('execution_generation')
        if type(generation) is not int or generation < 0:
            generation = None
        epoch = payload.get('replay_epoch')
        same_epoch = not (isinstance(epoch, str) and epoch and state.replay_epoch and epoch != state.replay_epoch)
        if (same_epoch and generation is not None and state.execution_generation is not None
                and generation < state.execution_generation):
            return  # Delayed events cannot rewind the live stream or retire a newer prompt.
        sequence = payload.get('sequence')
        if type(sequence) is not int or sequence < 0:
            sequence = None
        new_turn = (generation is not None and generation != state.execution_generation)
        if not same_epoch or new_turn:
            state.last_sequence = None
            if not same_epoch or state.execution_generation is not None:
                state.cancel_pending_ops_timer()
                state.ops_pending_emit = False
                state.ops_last_emit_mono = 0.0
                state.list_ops_last_emit_mono = 0.0
                state.pending.clear()
                state.active_tool = None
                state.stage = None
                state.streaming_text = ''
                state.operations.clear()
            if not same_epoch:
                state.execution_generation = None
        elif sequence is not None and state.last_sequence is not None:
            if sequence <= state.last_sequence:
                return
            if sequence > state.last_sequence + 1:
                # Ask for a fresh snapshot on the next poll. Do not concatenate
                # fragments either side of a missing piece of the stream.
                state.attached = False
                state.streaming_text = ''
        state.revision += 1
        if generation is not None:
            state.execution_generation = generation
        if ev_type in ('turn.complete', 'message.complete', 'session.idle', 'turn.error',
                       'turn.failed', 'turn.cancelled', 'session.error'):
            state.retire_prompts(state.execution_generation)
        if sequence is not None:
            state.last_sequence = sequence
        if isinstance(payload.get('replay_epoch'), str) and payload['replay_epoch']:
            state.replay_epoch = payload['replay_epoch']

        if ev_type == 'tool.start':
            self._flush_pending_delta(pname, sid, state)
            tool_name = payload.get('tool_name') or payload.get('name') or payload.get('tool')
            clean_tool = str(tool_name).strip()[:80] if tool_name else 'tool'
            state.execution_state = 'running'
            state.stage = 'tool'
            state.active_tool = clean_tool
            op_id = str(payload.get('tool_call_id') or payload.get('call_id') or payload.get('id') or f'op-{len(state.operations) + 1}')[:80]
            op_entry: dict[str, Any] = {
                'id': op_id,
                'name': clean_tool,
                'status': 'running',
                'started_at': time.time(),
            }
            args_summary = _summarize_tool_args(payload)
            if args_summary:
                op_entry['args_summary'] = args_summary
            if len(state.operations) < _MAX_LIVE_OPERATIONS:
                state.operations.append(op_entry)
            self._emit_chat_ops_throttled(pname, sid, state, force=(len(state.operations) == 1))
            self._emit_list_update_for_ops_throttled(pname, sid, state)
            self._notify_activity_changed()
        elif ev_type in ('tool.complete', 'tool.error'):
            failed = ev_type == 'tool.error' or payload.get('success') is False or bool(payload.get('error'))
            op_status = 'failed' if failed else 'completed'
            op_id = payload.get('tool_call_id') or payload.get('call_id') or payload.get('id')
            tool_name = payload.get('tool_name') or payload.get('name') or payload.get('tool')
            res_preview = _summarize_tool_result(payload)
            matched = None
            for op in reversed(state.operations):
                if op.get('status') == 'running' and (
                    (op_id and op.get('id') == str(op_id))
                    or (not op_id and (not tool_name or op.get('name') == str(tool_name).strip()[:80]))
                ):
                    matched = op
                    break
            if matched is not None:
                matched['status'] = op_status
                matched['finished_at'] = time.time()
                if res_preview:
                    matched['result_preview'] = res_preview
            elif len(state.operations) < _MAX_LIVE_OPERATIONS:
                clean_tool = str(tool_name).strip()[:80] if tool_name else (state.active_tool or 'tool')
                op_entry = {
                    'id': str(op_id or f'op-{len(state.operations) + 1}')[:80],
                    'name': clean_tool,
                    'status': op_status,
                    'finished_at': time.time(),
                }
                if res_preview:
                    op_entry['result_preview'] = res_preview
                state.operations.append(op_entry)
            state.active_tool = None
            state.stage = 'thinking'
            self._emit_chat_ops_throttled(pname, sid, state, force=False)
            self._emit_list_update_for_ops_throttled(pname, sid, state)
        elif ev_type in ('turn.start', 'message.start'):
            was_idle = state.execution_state != 'running'
            state.execution_state = 'running'
            state.stage = 'thinking'
            if ev_type == 'turn.start' or was_idle:
                state.cancel_pending_delta_timer()
                state.cancel_pending_ops_timer()
                state.streaming_text = ''
                state.delta_pending = ''
                state.delta_pending_offset = 0
                state.delta_last_flush_mono = 0.0
                state.ops_pending_emit = False
                state.ops_last_emit_mono = 0.0
                state.list_ops_last_emit_mono = 0.0
                state.operations.clear()
            self._emit_live_stream(pname, sid, 'list_update', state)
            if was_idle:
                self._notify_activity_changed()
        elif ev_type in ('message.delta', 'text.delta', 'assistant.delta'):
            if state.ops_pending_emit:
                self._flush_pending_ops(pname, sid, state)
            state.execution_state = 'running'
            state.stage = 'streaming'
            delta = payload.get('text')
            if not isinstance(delta, str):
                delta = payload.get('delta')
            if not isinstance(delta, str):
                delta = payload.get('content')
            if isinstance(delta, str) and delta and len(state.streaming_text) < _MAX_STREAMING_CHARS:
                remaining = _MAX_STREAMING_CHARS - len(state.streaming_text)
                chunk = delta[:remaining]
                prev_utf16_len = _utf16_len(state.streaming_text)
                state.streaming_text += chunk
                if not state.delta_pending:
                    state.delta_pending_offset = prev_utf16_len
                state.delta_pending += chunk
                self._schedule_or_flush_delta(pname, sid, state)
        elif ev_type in ('reasoning.delta', 'thinking.delta'):
            state.execution_state = 'running'
            if state.stage != 'streaming':
                state.stage = 'thinking'
        elif ev_type in ('turn.complete', 'message.complete', 'session.idle'):
            was_running = state.execution_state == 'running'
            if state.ops_pending_emit:
                self._flush_pending_ops(pname, sid, state)
            state.cancel_pending_ops_timer()
            self._flush_pending_delta(pname, sid, state)
            state.cancel_pending_delta_timer()
            state.execution_state = 'idle'
            state.active_tool = None
            state.stage = None
            state.streaming_text = ''
            state.delta_pending = ''
            state.delta_pending_offset = 0
            state.delta_last_flush_mono = 0.0
            state.ops_pending_emit = False
            state.ops_last_emit_mono = 0.0
            state.list_ops_last_emit_mono = 0.0
            self._emit_live_stream(pname, sid, 'chat_refresh', state, reason='turn_complete')
            self._emit_live_stream(pname, sid, 'list_update', state)
            if was_running:
                self._notify_activity_changed()
            if was_running and ev_type in ('turn.complete', 'message.complete'):
                self._emit_or_defer_terminal_notification(
                    pname,
                    sid,
                    'completed',
                    {'prompt_id': f'turn-{state.execution_generation or 0}', 'execution_generation': state.execution_generation or 0},
                )
        elif ev_type in ('turn.error', 'turn.failed', 'turn.cancelled', 'session.error'):
            was_running = state.execution_state == 'running'
            if state.ops_pending_emit:
                self._flush_pending_ops(pname, sid, state)
            state.cancel_pending_ops_timer()
            self._flush_pending_delta(pname, sid, state)
            state.cancel_pending_delta_timer()
            state.execution_state = 'idle'
            state.active_tool = None
            state.stage = None
            state.streaming_text = ''
            state.delta_pending = ''
            state.delta_pending_offset = 0
            state.delta_last_flush_mono = 0.0
            state.ops_pending_emit = False
            state.ops_last_emit_mono = 0.0
            state.list_ops_last_emit_mono = 0.0
            self._emit_live_stream(pname, sid, 'chat_refresh', state, reason='turn_error')
            self._emit_live_stream(pname, sid, 'list_update', state)
            if was_running:
                self._notify_activity_changed()
            if was_running:
                self._emit_or_defer_terminal_notification(
                    pname,
                    sid,
                    'failed',
                    {'prompt_id': f'turn-{state.execution_generation or 0}', 'execution_generation': state.execution_generation or 0},
                )
        elif ev_type in ('approval.request', 'tool_approval.request'):
            item = _normalize_pending_item(payload, default_kind='approval')
            if item is not None:
                if item['execution_generation'] is None and state.execution_generation is not None:
                    item['execution_generation'] = state.execution_generation
                if item['execution_generation'] is not None:
                    state.pending[item['prompt_id']] = item
                    self._emit_live_notification(pname, sid, 'approval', item)
                    self._emit_live_stream(pname, sid, 'chat_refresh', state, reason='approval')
                    self._emit_live_stream(pname, sid, 'list_update', state)
                    self._notify_activity_changed()
        elif ev_type == 'clarify.request':
            item = _normalize_pending_item(payload, default_kind='clarify')
            if item is not None:
                if item['execution_generation'] is None and state.execution_generation is not None:
                    item['execution_generation'] = state.execution_generation
                if item['execution_generation'] is not None:
                    state.pending[item['prompt_id']] = item
                    self._emit_live_notification(pname, sid, 'clarify', item)
                    self._emit_live_stream(pname, sid, 'chat_refresh', state, reason='clarify')
                    self._emit_live_stream(pname, sid, 'list_update', state)
                    self._notify_activity_changed()
        elif ev_type in ('approval.settled', 'clarify.settled', 'approval.cancelled', 'request.cancel'):
            pid = payload.get('prompt_id') or payload.get('id')
            if isinstance(pid, str):
                state.pending.pop(pid, None)
            self._emit_live_stream(pname, sid, 'chat_refresh', state, reason='settled')
            self._emit_live_stream(pname, sid, 'list_update', state)
            self._notify_activity_changed()
        elif ev_type == 'session.title':
            new_title = payload.get('title')
            if isinstance(new_title, str) and new_title.strip():
                self._session_titles[(pname, sid)] = new_title.strip()[:80]
                self._emit_live_stream(pname, sid, 'list_update', state)
        elif ev_type == 'session.reclaimed':
            state.attached = False

    def _notify_activity_changed(self) -> None:
        cb = self.on_activity_changed
        if callable(cb):
            with contextlib.suppress(Exception):
                cb()

    def _flush_pending_delta(self, profile_name: str, session_id: str, state: _LiveSessionState) -> None:
        state.cancel_pending_delta_timer()
        if self._live_sessions.get((profile_name, session_id)) is not state:
            return
        if not state.delta_pending:
            return
        chunk = state.delta_pending
        offset = state.delta_pending_offset
        state.delta_pending = ''
        state.delta_last_flush_mono = time.monotonic()
        self._emit_live_stream(
            profile_name,
            session_id,
            'chat_delta',
            state,
            delta_chunk=chunk,
            delta_offset=offset,
        )

    def _schedule_or_flush_delta(self, profile_name: str, session_id: str, state: _LiveSessionState) -> None:
        now = time.monotonic()
        elapsed = now - state.delta_last_flush_mono
        if elapsed >= 0.15 or len(state.delta_pending) >= 512:
            self._flush_pending_delta(profile_name, session_id, state)
            return
        if state.delta_flush_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay_s = max(0.01, 0.15 - elapsed)
        state.delta_flush_handle = loop.call_later(
            delay_s,
            self._flush_pending_delta,
            profile_name,
            session_id,
            state,
        )

    def _flush_pending_ops(self, profile_name: str, session_id: str, state: _LiveSessionState) -> None:
        state.cancel_pending_ops_timer()
        if self._live_sessions.get((profile_name, session_id)) is not state:
            return
        if not state.ops_pending_emit:
            return
        state.ops_pending_emit = False
        state.ops_last_emit_mono = time.monotonic()
        self._emit_live_stream(profile_name, session_id, 'chat_ops', state)

    def _emit_chat_ops_throttled(
        self,
        profile_name: str,
        session_id: str,
        state: _LiveSessionState,
        *,
        force: bool = False,
    ) -> None:
        now = time.monotonic()
        elapsed = now - state.ops_last_emit_mono
        if force or state.ops_last_emit_mono == 0.0 or elapsed >= _LIVE_OPS_EMIT_INTERVAL_S:
            state.cancel_pending_ops_timer()
            state.ops_pending_emit = False
            state.ops_last_emit_mono = now
            self._emit_live_stream(profile_name, session_id, 'chat_ops', state)
            return
        state.ops_pending_emit = True
        if state.ops_flush_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay_s = max(0.02, _LIVE_OPS_EMIT_INTERVAL_S - elapsed)
        state.ops_flush_handle = loop.call_later(
            delay_s,
            self._flush_pending_ops,
            profile_name,
            session_id,
            state,
        )

    def _emit_list_update_for_ops_throttled(
        self,
        profile_name: str,
        session_id: str,
        state: _LiveSessionState,
    ) -> None:
        now = time.monotonic()
        if state.list_ops_last_emit_mono == 0.0 or (now - state.list_ops_last_emit_mono) >= _LIVE_LIST_OPS_EMIT_INTERVAL_S:
            state.list_ops_last_emit_mono = now
            self._emit_live_stream(profile_name, session_id, 'list_update', state)

    def get_live_session_snapshot(self, profile_ref: str, session_id: str) -> list[dict[str, Any]]:
        """Return full live snapshot (streaming text + operations) on subscribe or gap resync (H4)."""
        entry = self._profiles.get(profile_ref)
        if entry is None:
            return []
        state = self._live_sessions.get((entry.name, session_id))
        if state is None:
            return []
        events: list[dict[str, Any]] = []
        if state.streaming_text:
            events.append({
                'type': 'chat_delta',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'execution_generation': state.execution_generation,
                'stage': state.stage,
                'full': True,
                'offset': 0,
                'streaming_text': state.streaming_text,
                'total_length': _utf16_len(state.streaming_text),
            })
        if state.operations:
            events.append({
                'type': 'chat_ops',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'execution_generation': state.execution_generation,
                'execution_state': state.execution_state,
                'active_tool': state.active_tool,
                'stage': state.stage,
                'operations': _serialize_live_operations(state.operations),
            })
        return events

    def _emit_live_stream(
        self,
        profile_name: str,
        session_id: str,
        event_type: str,
        state: _LiveSessionState,
        *,
        reason: str | None = None,
        delta_chunk: str | None = None,
        delta_offset: int | None = None,
    ) -> None:
        cb = self.on_live_stream_event
        if not callable(cb):
            return
        entry = self._profiles_by_name.get(profile_name)
        if entry is None:
            return
        pending_vals = list(state.pending.values())
        pending_approvals = sum(1 for p in pending_vals if p.get('kind') in ('approval', 'tool_approval'))
        pending_clarifies = sum(1 for p in pending_vals if p.get('kind') == 'clarify')
        if event_type == 'chat_delta':
            ev: dict[str, Any] = {
                'type': 'chat_delta',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'execution_generation': state.execution_generation,
                'stage': state.stage,
                'offset': delta_offset if delta_offset is not None else 0,
                'delta': delta_chunk if delta_chunk is not None else '',
                'total_length': _utf16_len(state.streaming_text),
            }
        elif event_type == 'chat_ops':
            ev = {
                'type': 'chat_ops',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'execution_generation': state.execution_generation,
                'execution_state': state.execution_state,
                'active_tool': state.active_tool,
                'stage': state.stage,
                'operations': _serialize_live_operations(state.operations),
            }
        elif event_type == 'chat_refresh':
            ev = {
                'type': 'chat_refresh',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'execution_generation': state.execution_generation,
                'execution_state': state.execution_state,
                'reason': reason or 'update',
            }
        else:
            ev = {
                'type': 'list_update',
                'profile_ref': entry.ref,
                'session_id': session_id,
                'state': state.execution_state,
                'active_tool': state.active_tool,
                'needs_input': (pending_approvals + pending_clarifies) > 0,
                'pending_approvals': pending_approvals,
                'pending_clarifies': pending_clarifies,
                'title': self._session_titles.get((entry.name, session_id)),
            }
        with contextlib.suppress(Exception):
            cb(ev)

    def list_active_sessions_snapshot(self) -> list[dict[str, Any]]:
        """Return currently running or waiting sessions across profiles (no message content)."""
        items: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        candidates: list[tuple[str, str, str]] = list(self._bg_active_sessions)
        for (pname, sid), live in list(self._live_sessions.items()):
            entry = self._profiles_by_name.get(pname)
            if entry is None:
                continue
            if live.execution_state == 'running' or bool(live.pending):
                candidates.append((entry.ref, entry.name, sid))
        for pref, pname, sid in candidates:
            if (pref, sid) in seen:
                continue
            entry = self._profiles.get(pref)
            if entry is None:
                continue
            live = self._live_sessions.get((pname, sid))
            pending_vals = list(live.pending.values()) if live is not None else []
            pending_approvals = sum(1 for p in pending_vals if p.get('kind') in ('approval', 'tool_approval'))
            pending_clarifies = sum(1 for p in pending_vals if p.get('kind') == 'clarify')
            needs_input = (pending_approvals + pending_clarifies) > 0
            is_running = (live.execution_state == 'running') if live is not None else ((pref, pname, sid) in self._bg_active_sessions)
            if not is_running and not needs_input:
                continue
            seen.add((pref, sid))
            meta = self._session_meta.get((pname, sid), {})
            state_str = (
                'waiting_approval' if pending_approvals > 0
                else 'waiting_clarify' if pending_clarifies > 0
                else 'running'
            )
            items.append({
                'profile_ref': pref,
                'profile_name': entry.name,
                'profile_label': entry.label,
                'session_id': sid,
                'chat_title': self._session_titles.get((pname, sid)),
                'state': state_str,
                'active_tool': live.active_tool if live is not None else None,
                'needs_input': needs_input,
                'pending_count': pending_approvals + pending_clarifies,
                'project_id': meta.get('project_id'),
                'project_name': meta.get('project_name'),
                'pinned': bool(meta.get('pinned', False)),
                'last_active': meta.get('last_active'),
                'metadata_unknown': bool(meta.get('metadata_unknown', False)),
            })
        return items

    def _emit_live_notification(
        self,
        profile_name: str,
        session_id: str,
        kind: str,
        item: dict[str, Any],
        *,
        expected_profile_ref: str | None = None,
        expected_instance_id: str | None = None,
        expected_authority_epoch: int | None = None,
    ) -> bool:
        cb = self.on_live_event
        if not callable(cb):
            return True
        if expected_instance_id is not None and self._instance_id != expected_instance_id:
            return True
        if expected_authority_epoch is not None and self._authority_epoch != expected_authority_epoch:
            return True
        if expected_profile_ref is not None:
            entry = self._profiles.get(expected_profile_ref)
            if entry is None:
                return False
        else:
            entry = self._profiles_by_name.get(profile_name)
            if entry is None:
                return True
        try:
            res = cb({
                'profile_ref': entry.ref,
                'profile_name': entry.name,
                'profile_label': entry.label,
                'chat_title': self._session_titles.get((entry.name, session_id)),
                'session_id': session_id,
                'kind': kind,
                'prompt_id': item.get('prompt_id'),
                'execution_generation': item.get('execution_generation', 0),
            })
            return res is not False
        except Exception:
            return False

    def _emit_or_defer_terminal_notification(
        self,
        profile_name: str,
        session_id: str,
        kind: str,
        item: dict[str, Any],
        *,
        expected_profile_ref: str | None = None,
    ) -> bool:
        if expected_profile_ref is not None:
            pref = expected_profile_ref
        else:
            entry = self._profiles_by_name.get(profile_name)
            if entry is None:
                return True
            pref = entry.ref
        inst_id = self._instance_id
        auth_epoch = self._authority_epoch
        key = (
            pref,
            session_id,
            kind,
            int(item.get('execution_generation') or 0),
            str(item.get('prompt_id') or ''),
        )
        if self._emit_live_notification(
            profile_name,
            session_id,
            kind,
            item,
            expected_profile_ref=pref,
            expected_instance_id=inst_id,
            expected_authority_epoch=auth_epoch,
        ):
            self._deferred_terminal_notifications.pop(key, None)
            return True
        # If profile was already removed from a non-empty catalog before deferral, do not misroute to another profile.
        if pref not in self._profiles and self._profiles:
            return True
        record = (profile_name, session_id, kind, dict(item), pref, inst_id, auth_epoch, 0)
        if len(self._deferred_terminal_notifications) < 2048 or key in self._deferred_terminal_notifications:
            self._deferred_terminal_notifications[key] = record
        else:
            overflow_key = (pref, session_id)
            q = self._deferred_overflow_queues.get(overflow_key)
            if q is None and len(self._deferred_overflow_queues) < 2048:
                q = deque(maxlen=64)
                self._deferred_overflow_queues[overflow_key] = q
            if q is not None:
                if len(q) == q.maxlen:
                    q.popleft()
                    self._deferred_overflow_count = max(0, self._deferred_overflow_count - 1)
                if self._deferred_overflow_count < 4096:
                    q.append(record)
                    self._deferred_overflow_count += 1
            _LOGGER.warning(
                'Deferred terminal notification buffer saturated (2048); queued in bounded overflow for %s/%s',
                pref,
                session_id,
            )
        return False

    def _flush_deferred_terminal_notifications(self) -> int:
        flushed = 0
        for key, (pname, sid, kind, item, pref, inst_id, auth_epoch, misses) in list(self._deferred_terminal_notifications.items()):
            if pref not in self._profiles and self._profiles:
                if misses + 1 >= 3:
                    self._deferred_terminal_notifications.pop(key, None)
                else:
                    self._deferred_terminal_notifications[key] = (pname, sid, kind, item, pref, inst_id, auth_epoch, misses + 1)
                continue
            if self._emit_live_notification(
                pname,
                sid,
                kind,
                item,
                expected_profile_ref=pref,
                expected_instance_id=inst_id,
                expected_authority_epoch=auth_epoch,
            ):
                self._deferred_terminal_notifications.pop(key, None)
                flushed += 1
            elif misses + 1 >= 30:
                self._deferred_terminal_notifications.pop(key, None)
            else:
                self._deferred_terminal_notifications[key] = (pname, sid, kind, item, pref, inst_id, auth_epoch, misses + 1)
        for okey, q in list(self._deferred_overflow_queues.items()):
            remaining = deque(maxlen=64)
            while q:
                pname, sid, kind, item, pref, inst_id, auth_epoch, misses = q.popleft()
                self._deferred_overflow_count = max(0, self._deferred_overflow_count - 1)
                if pref not in self._profiles and self._profiles:
                    if misses + 1 < 3:
                        remaining.append((pname, sid, kind, item, pref, inst_id, auth_epoch, misses + 1))
                        self._deferred_overflow_count += 1
                    continue
                if self._emit_live_notification(
                    pname,
                    sid,
                    kind,
                    item,
                    expected_profile_ref=pref,
                    expected_instance_id=inst_id,
                    expected_authority_epoch=auth_epoch,
                ):
                    flushed += 1
                else:
                    remaining.append((pname, sid, kind, item, pref, inst_id, auth_epoch, misses))
                    self._deferred_overflow_count += 1
            if remaining:
                self._deferred_overflow_queues[okey] = remaining
            else:
                self._deferred_overflow_queues.pop(okey, None)
        return flushed

    def _observe_sessions(self) -> dict[tuple[str, str], tuple[_LiveSessionState, int]]:
        return {key: (live, live.revision) for key, live in self._live_sessions.items()}

    @staticmethod
    def _unchanged(
        previous: tuple[_LiveSessionState, int] | None, live: _LiveSessionState,
    ) -> bool:
        return previous is not None and previous[0] is live and previous[1] == live.revision

    async def sync_active_sessions_for_notifications(
        self,
        *,
        skip_completion_sessions: set[tuple[str, str]] | None = None,
    ) -> int:
        """Autonomously discover and attach active/waiting sessions across ALL profiles (normal & Sealed) so notifications work while the phone is locked."""
        self._flush_deferred_terminal_notifications()
        try:
            await self.ensure_connected()
        except (BackendUnavailable, _RpcError, TimeoutError):
            return 0
        profiles = list(self._profiles.values())
        currently_active: set[tuple[str, str, str]] = set()
        incomplete_profiles: set[str] = set()
        tracked_count = 0
        now_mono = time.monotonic()

        # The WebSocket reader keeps delivering events while the polling RPC awaits its reply.
        observed = self._observe_sessions()

        for entry in profiles:
            try:
                active_res = await self._ws_rpc('session.active_list', {'profile': entry.name}, timeout=5.0)
            except Exception:
                # Transient RPC error: mark profile incomplete and preserve previous active set (capped at 1024).
                incomplete_profiles.add(entry.ref)
                carried = 0
                for prev_pref, prev_pname, prev_sid in self._bg_active_sessions:
                    if prev_pref == entry.ref and carried < 1024:
                        currently_active.add((prev_pref, prev_pname, prev_sid))
                        carried += 1
                continue
            active_rows = active_res.get('sessions') if isinstance(active_res, dict) else active_res
            if not isinstance(active_rows, list):
                incomplete_profiles.add(entry.ref)
                carried = 0
                for prev_pref, prev_pname, prev_sid in self._bg_active_sessions:
                    if prev_pref == entry.ref and carried < 1024:
                        currently_active.add((prev_pref, prev_pname, prev_sid))
                        carried += 1
                continue

            had_malformed = False
            parsed_active: list[tuple[str, str]] = []
            for arow in active_rows[:512]:
                if not isinstance(arow, dict):
                    had_malformed = True
                    continue
                sid = arow.get('session_id') or arow.get('id')
                if not isinstance(sid, str) or not sid:
                    had_malformed = True
                    continue
                astatus = str(arow.get('status') or arow.get('state') or '').lower()
                if astatus == 'idle':
                    continue
                row_title = arow.get('title')
                if isinstance(row_title, str) and row_title.strip():
                    self._session_titles[(entry.name, sid)] = row_title.strip()[:80]
                parsed_active.append((sid, astatus))

            profile_active: set[tuple[str, str, str]] = set()
            if had_malformed or len(active_rows) > 512:
                incomplete_profiles.add(entry.ref)
                for prev_pref, prev_pname, prev_sid in self._bg_active_sessions:
                    if prev_pref == entry.ref and len(profile_active) < 1024:
                        profile_active.add((prev_pref, prev_pname, prev_sid))

            if parsed_active and now_mono - self._bg_title_refresh_at.get(entry.name, 0.0) >= 15.0:
                self._bg_title_refresh_at[entry.name] = now_mono
                active_sids = {sid for sid, _ in parsed_active}
                refreshed_sids: set[str] = set()
                project_map = await self._read_session_projects(entry)
                for page_offset in range(0, 500, 100):
                    try:
                        sdata = await self._native_http(
                            entry.profile_id,
                            'GET',
                            '/api/sessions',
                            params={'profile': entry.name, 'limit': 100, 'offset': page_offset, 'archived': 'exclude'},
                        )
                    except Exception:
                        break
                    srows = sdata.get('sessions') if isinstance(sdata, dict) else None
                    if not isinstance(srows, list):
                        break
                    for srow in srows:
                        if not isinstance(srow, dict):
                            continue
                        r_sid = srow.get('id') or srow.get('session_id')
                        if not isinstance(r_sid, str) or not r_sid:
                            continue
                        refreshed_sids.add(r_sid)
                        r_title = srow.get('title')
                        if isinstance(r_title, str) and r_title.strip():
                            self._session_titles[(entry.name, r_sid)] = r_title.strip()[:80]
                        self._record_session_metadata(entry.name, r_sid, srow, project_map)
                    if len(srows) < 100 or active_sids.issubset(refreshed_sids):
                        break
                for missing_sid in active_sids - refreshed_sids:
                    smeta = self._session_meta.setdefault((entry.name, missing_sid), {})
                    smeta.pop('project_id', None)
                    smeta.pop('project_name', None)
                    smeta.pop('pinned', None)
                    smeta.pop('last_active', None)
                    smeta['metadata_unknown'] = True

            attach_budget = 24
            # Resume the next scan after the last attempt, including failed
            # attempts. A stable prefix of waiting sessions cannot monopolize it.
            start = self._bg_attach_offset.get(entry.ref, 0) % max(1, len(parsed_active))
            rotated = parsed_active[start:] + parsed_active[:start]
            for position, (sid, astatus) in enumerate(rotated):
                profile_active.add((entry.ref, entry.name, sid))
                tracked_count += 1
                live = self._live_sessions.get((entry.name, sid))
                if (live is None or not live.attached or astatus == 'waiting') and attach_budget > 0:
                    attach_budget -= 1
                    self._bg_attach_offset[entry.ref] = (start + position + 1) % len(parsed_active)
                    with contextlib.suppress(Exception):
                        await self._ensure_session_attached(
                            entry,
                            sid,
                            force_refresh=(astatus == 'waiting' or live is None),
                        )
                live = self._live_sessions.get((entry.name, sid))
                if live is not None:
                    if (astatus in ('working', 'starting', 'running', 'waiting')
                            and live.execution_state != 'running' and self._unchanged(observed.get((entry.name, sid)), live)):
                        live.execution_state = 'running'
                        live.revision += 1
                    for p_item in list(live.pending.values()):
                        p_kind = p_item.get('kind')
                        if p_kind in ('approval', 'tool_approval', 'clarify'):
                            ev_kind = 'clarify' if p_kind == 'clarify' else 'approval'
                            self._emit_live_notification(entry.name, sid, ev_kind, p_item)

            currently_active.update(profile_active)
            self._evict_session_maps_if_needed()

        finished = self._bg_active_sessions - currently_active
        skipped = skip_completion_sessions or set()
        for pref, pname, sid in finished:
            if pref in incomplete_profiles:
                continue
            live = self._live_sessions.get((pname, sid))
            if live is not None and not self._unchanged(observed.get((pname, sid)), live):
                if live.execution_state == 'running':
                    currently_active.add((pref, pname, sid))
                continue
            if live is not None:
                live.retire_prompts(live.execution_generation)
            if live is not None and live.execution_state == 'running':
                if (pref, sid) not in skipped:
                    self._emit_or_defer_terminal_notification(
                        pname,
                        sid,
                        'completed',
                        {
                            'prompt_id': f'turn-{live.execution_generation or 0}',
                            'execution_generation': live.execution_generation or 0,
                        },
                        expected_profile_ref=pref,
                    )
                live.finish_turn()
        self._bg_active_sessions = currently_active
        return tracked_count

    async def ensure_connected(self, *, force: bool = False) -> None:
        if self._closed:
            raise BackendUnavailable('stock Hermes backend closed')
        now_fast = time.monotonic()
        if (
            not force
            and self.connected
            and self._profiles
            and (now_fast - self._last_health_ok_mono) < 2.5
        ):
            return
        async with self._connect_lock:
            if self._closed:
                raise BackendUnavailable('stock Hermes backend closed')
            now_locked = time.monotonic()
            if (
                not force
                and self.connected
                and self._profiles
                and (now_locked - self._last_health_ok_mono) < 2.5
            ):
                return
            try:
                ident = await identify_gateway(self._hermes_home, transport=self._control_transport)
            except StockControlError as exc:
                self._last_health_ok_mono = 0.0
                await self._drop_ws()
                raise BackendUnavailable('stock Hermes gateway unreachable') from exc

            ident_home = ident.get('hermes_home')
            if ident_home is not None:
                if (
                    not isinstance(ident_home, str)
                    or not ident_home.strip()
                    or os.path.normcase(canonical_hermes_home(ident_home)) != os.path.normcase(self._hermes_home)
                ):
                    self._last_health_ok_mono = 0.0
                    await self._drop_ws()
                    raise BackendUnavailable('stock Hermes home mismatch')
            else:
                served_ok = any(
                    isinstance(p, dict)
                    and isinstance(p.get('home'), str)
                    and os.path.normcase(canonical_hermes_home(p['home'])) == os.path.normcase(self._hermes_home)
                    for p in (ident.get('served_profiles') or [])
                )
                if not served_ok:
                    self._last_health_ok_mono = 0.0
                    await self._drop_ws()
                    raise BackendUnavailable('stock Hermes home unconfirmed')

            changed = (
                self._instance_id != ident['instance_id']
                or self._authority_epoch != ident['authority_epoch']
                or self._api_origin != ident['api_origin']
            )
            if changed:
                await self._reset_runtime()
                self._instance_id = ident['instance_id']
                self._authority_epoch = ident['authority_epoch']
                self._api_origin = ident['api_origin']

            served_list = ident['served_profiles']
            served_sig = tuple(
                (str(p.get('profile_id', '')), str(p.get('home', '')), str(p.get('name', '')))
                for p in (served_list or [])
                if isinstance(p, dict)
            )
            if (
                changed
                or not self._profiles
                or served_sig != self._last_served_profiles_sig
                or (now_locked - self._last_profiles_refresh_mono) >= 30.0
            ):
                # Do not serialize every profile's project I/O under the connection lock.
                await self._refresh_profiles(served_list, discover_projects=False)
                self._last_served_profiles_sig = served_sig
                self._last_profiles_refresh_mono = time.monotonic()

            if self._ws is None or self._ws_stale or self._ws_reader is None or self._ws_reader.done():
                await self._drop_ws()
                await self._open_ws()
                if not changed:
                    self._clear_live_sessions_with_refresh(reason='ws_reconnect')
                    self._generation += 1
            self._last_health_ok_mono = time.monotonic()

    async def _ws_rpc(
        self, method: str, params: dict[str, Any], *, timeout: float = 20.0,
        dispatch_state: dict[str, bool] | None = None,
    ) -> Any:
        if not self.connected:
            await self.ensure_connected()
        ws = self._ws
        if ws is None:
            raise BackendUnavailable('stock Hermes WebSocket unavailable')
        self._ws_next_id += 1
        req_id = self._ws_next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._ws_pending[req_id] = fut
        frame = json.dumps(
            {'jsonrpc': '2.0', 'id': req_id, 'method': method, 'params': params},
            separators=(',', ':'),
            ensure_ascii=False,
        )
        try:
            async with asyncio.timeout(timeout):
                # A reconnect failure is safe to retry. Once send starts, delivery is uncertain.
                if dispatch_state is not None:
                    dispatch_state['dispatched'] = True
                await ws.send(frame)
                result = await fut
                self._consecutive_rpc_timeouts = 0
                return result
        except TimeoutError as exc:
            self._consecutive_rpc_timeouts += 1
            if self._consecutive_rpc_timeouts >= 2 and timeout <= 15.0:
                self._consecutive_rpc_timeouts = 0
                self._last_health_ok_mono = 0.0
                self._ws_stale = True
                if self._ws_reader is not None:
                    with contextlib.suppress(Exception):
                        await self._drop_ws()
            raise BackendUnavailable('stock Hermes RPC timed out') from exc
        except _RpcError:
            self._consecutive_rpc_timeouts = 0
            raise
        except asyncio.CancelledError:
            if not fut.done():
                fut.cancel()
            raise
        except Exception as exc:
            self._last_health_ok_mono = 0.0
            self._ws_stale = True
            if self._ws_reader is not None:
                with contextlib.suppress(Exception):
                    await self._drop_ws()
            raise BackendUnavailable('stock Hermes RPC transport error') from exc
        finally:
            self._ws_pending.pop(req_id, None)

    def _resolve_profile(self, profile_ref: str) -> _ProfileEntry:
        entry = self._profiles.get(profile_ref)
        if entry is None:
            raise lp.LocalProfilesError('BLOCKED_PROFILE_ROUTE')
        return entry

    async def _resume_session(self, entry: _ProfileEntry, session_id: str) -> Any:
        try:
            return await self._ws_rpc(
                'session.resume',
                {'profile': entry.name, 'session_id': session_id, 'omit_messages': True},
            )
        except _RpcError as exc:
            err_text = f'{exc} {exc.data or ""}'.lower()
            is_omit_unsupported = (
                exc.code in (4000, 4001)
                and not any(tok in err_text for tok in ('permission_denied', 'not_found', 'profile_mismatch', 'unauthorized'))
                and any(tok in err_text for tok in ('invalid_params', 'omit_messages', 'unknown param', 'unexpected'))
            )
            if is_omit_unsupported:
                return await self._ws_rpc('session.resume', {'profile': entry.name, 'session_id': session_id})
            else:
                raise

    async def _ensure_session_attached(
        self,
        entry: _ProfileEntry,
        session_id: str,
        *,
        force_refresh: bool = False,
    ) -> _LiveSessionState:
        key = (entry.name, session_id)
        live = self._live_sessions.get(key)
        if live is not None and live.attached and not force_refresh:
            return live
        for attempt in range(2):
            before = self._live_sessions.get(key)
            revision = before.revision if before is not None else None
            res = await self._resume_session(entry, session_id)
            current = self._live_sessions.get(key)
            if current is None:
                break
            changed = current is not before or current.revision != revision
            snap = res if isinstance(res, dict) else {}
            generation, seq = snap.get('execution_generation'), snap.get('last_sequence')
            epoch = snap.get('replay_epoch')
            new_epoch = bool(isinstance(epoch, str) and epoch and current.replay_epoch
                             and epoch != current.replay_epoch)
            known_gen = type(generation) is int and generation >= 0 and current.execution_generation is not None
            known_seq = type(seq) is int and seq >= 0 and current.last_sequence is not None
            if not new_epoch and known_gen:
                if generation < current.execution_generation:
                    return current
                if generation == current.execution_generation and known_seq and seq < current.last_sequence:
                    return current
            newer = (not new_epoch and known_gen and (
                generation > current.execution_generation
                or (generation == current.execution_generation and known_seq and seq > current.last_sequence)
            ))
            if not changed or newer:
                break
            # The reader may have handled another event before this task ran.
            # If there is no comparable watermark, retry just once.
            if attempt:
                return current
        live = self._live_sessions.setdefault(key, _LiveSessionState())
        live.attached = True
        live.revision += 1
        if not isinstance(res, dict):
            if force_refresh:
                live.execution_generation = None
                live.pending.clear()
                raise BackendUnavailable('invalid session.resume response')
            return live
        prev_egen = live.execution_generation
        next_epoch = res.get('replay_epoch')
        changed_epoch = bool(isinstance(next_epoch, str) and next_epoch and live.replay_epoch
                             and next_epoch != live.replay_epoch)
        egen = res.get('execution_generation')
        if type(egen) is int and egen >= 0:
            live.execution_generation = egen
        elif force_refresh:
            live.execution_generation = None
            live.pending.clear()
        if type(res.get('running')) is bool:
            live.execution_state = 'running' if res['running'] else 'idle'
        else:
            raw_state = str(res.get('execution_state') or res.get('status') or '').lower()
            if raw_state in ('running', 'working', 'starting', 'waiting'):
                live.execution_state = 'running'
            elif raw_state == 'idle':
                live.execution_state = 'idle'
        if changed_epoch or live.execution_generation != prev_egen:
            live.last_sequence = None
        if (
            changed_epoch or live.execution_state == 'idle'
            or (prev_egen is not None and live.execution_generation != prev_egen)
        ):
            live.active_tool = None
            live.stage = None
            live.streaming_text = ''
        if isinstance(res.get('replay_epoch'), str) and res['replay_epoch']:
            live.replay_epoch = res['replay_epoch']
        if type(res.get('last_sequence')) is int and res['last_sequence'] >= 0:
            live.last_sequence = res['last_sequence']
        # Stock Hermes returns approval/clarify prompts in `prompts` while `pending`
        # holds queued/active AdmissionRecords. Always read `prompts` first so
        # pending submissions never shadow real approval/clarify prompts.
        has_authoritative_prompts = isinstance(res.get('prompts'), list)
        has_pending_list = isinstance(res.get('pending'), list)
        candidates: list[Any] = []
        if has_authoritative_prompts:
            candidates.extend(res['prompts'])
        if has_pending_list:
            for item in res['pending']:
                if isinstance(item, dict) and item.get('prompt_id') and str(item.get('kind') or '').lower() in ('approval', 'tool_approval', 'clarify'):
                    candidates.append(item)
        if (
            has_authoritative_prompts
            or changed_epoch
            or live.execution_state == 'idle'
            or (prev_egen is not None and live.execution_generation != prev_egen)
            or (has_pending_list and live.execution_state != 'running')
            or (force_refresh and not has_authoritative_prompts and not has_pending_list)
        ):
            live.pending.clear()
        for item in candidates:
            norm = _normalize_pending_item(item)
            if norm is not None:
                if norm['execution_generation'] is None and live.execution_generation is not None:
                    norm['execution_generation'] = live.execution_generation
                if norm['execution_generation'] is not None:
                    live.pending[norm['prompt_id']] = norm
        return live

    async def capabilities(self) -> dict[str, Any]:
        try:
            await self.ensure_connected(force=True)
        except BackendUnavailable:
            return {
                'configured': self.configured,
                'connected': False,
                'backend_mode': 'stock',
                'session_authority': False,
                'profile': self._profile,
                'attachments': False,
                'image_attachments': False,
                'secret_response': False,
                'clarify_response': False,
                'blocker': 'STOCK_HERMES_UNAVAILABLE',
            }
        images = self._allow_images and self._allow_mutations
        return {
            'configured': self.configured,
            'connected': True,
            'backend_mode': 'stock',
            'session_authority': True,
            'profile': self._profile,
            'instance_id': self._instance_id,
            'profile_id': f'stock:{home_hash(self._hermes_home)}',
            'authority_epoch': self._authority_epoch,
            'canonical_capabilities': ['durable-admission-v1', 'mobile-view-page-v1'],
            'submissions': self._allow_mutations,
            'sessions': True,
            'files': False,
            'decisions': self._allow_mutations,
            'secret_response': False,
            'clarify_response': self._allow_mutations,
            'mobile_clarify_response_available': self._allow_mutations,
            'mobile_view_available': True,
            'mobile_cancel_available': self._allow_mutations,
            'image_attachments': images,
            'attachments': images,
            'max_image_attachments': 5 if images else 0,
            'supported_attachment_mime_types': list(_IMAGE_MIMES) if images else [],
            'max_image_attachment_bytes': _MAX_IMAGE_BYTES if images else 0,
        }

    async def read_local_profiles(self, method: str, params: dict[str, Any], *, profile_ref: str | None = None, authorize: Callable[[], None]) -> dict[str, Any]:
        if (method != lp.CATALOGUE or params != {} or profile_ref is not None) and (
            not lp.valid_ref(profile_ref) or not lp.valid_addressed_params(method, params)
        ):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            if method == lp.CATALOGUE:
                return {
                    'profiles': [
                        {'profile_ref': p.ref, 'label': p.label}
                        for p in self._profiles.values()
                    ]
                }
            assert profile_ref is not None
            entry = self._resolve_profile(profile_ref)
            if method == lp.INVENTORY:
                result = await self._read_inventory(entry, limit=params['limit'], cursor=params.get('cursor'))
                authorize()
                return result
            if method == lp.VIEW:
                # A deep link may open a conversation before its inventory has loaded.
                if entry.ref not in self._profile_project_roots:
                    await self._read_session_projects(entry)
                    authorize()
                result = await self._read_view(
                    entry,
                    session_id=params['session_id'],
                    limit=params['limit'],
                    cursor=params.get('cursor'),
                    compact_ops=bool(params.get('compact_ops', False)),
                )
                authorize()
                return result
            if method == lp.STATE:
                return await self.state_local_profile(profile_ref, params['session_id'], authorize=authorize)
            raise lp.LocalProfilesError('BLOCKED_PROFILE_METHOD')
        except (BackendUnavailable, TimeoutError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    def _encode_inventory_cursor(self, entry: _ProfileEntry, offset: int) -> str:
        payload = json.dumps({
            'v': 1,
            'k': 'inv',
            'p': entry.profile_id,
            'i': self._instance_id or '',
            'e': self._authority_epoch,
            'o': offset,
        }, separators=(',', ':'), sort_keys=True).encode('utf-8')
        sig = hmac.new(self._cursor_secret, payload, hashlib.sha256).digest()[:16]
        return base64.urlsafe_b64encode(payload + b'.' + sig).decode('ascii')

    def _decode_inventory_cursor(self, cursor: str, entry: _ProfileEntry) -> int:
        if not isinstance(cursor, str) or not cursor or len(cursor) > 512:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        try:
            raw = base64.urlsafe_b64decode(cursor.encode('ascii'))
            # The fixed-width binary tag can itself contain the separator.
            if len(raw) <= 17 or raw[-17:-16] != b'.':
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            payload, sig = raw[:-17], raw[-16:]
            expected = hmac.new(self._cursor_secret, payload, hashlib.sha256).digest()[:16]
            if not hmac.compare_digest(sig, expected):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            obj = json.loads(payload.decode('utf-8'))
        except lp.LocalProfilesError:
            raise
        except Exception:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from None
        if not isinstance(obj, dict) or obj.get('v') != 1 or obj.get('k') != 'inv':
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if (
            obj.get('p') != entry.profile_id
            or obj.get('i') != (self._instance_id or '')
            or obj.get('e') != self._authority_epoch
        ):
            raise lp.LocalProfilesError('refresh_required')
        offset = obj.get('o')
        if type(offset) is not int or offset < 1 or offset > 1000:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        return offset

    async def _read_session_projects(self, entry: _ProfileEntry) -> dict[str, tuple[str, str]]:
        key = (self._generation, entry.ref)
        task = self._project_reads.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch_session_projects(entry, self._generation))
            self._project_reads[key] = task
            task.add_done_callback(lambda _: self._project_reads.pop(key, None))
        # Cancelling an individual caller must not cancel another caller's read.
        return await asyncio.shield(task)

    async def _fetch_session_projects(
        self, entry: _ProfileEntry, generation: int,
    ) -> dict[str, tuple[str, str]]:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1.0):
                tree = await self._native_http(
                    entry.profile_id,
                    'GET',
                    '/api/profiles/projects/tree',
                    params={'profile': entry.name, 'preview_limit': 200, 'session_limit': 2000},
                )
            if self._closed or self._generation != generation or self._profiles.get(entry.ref) != entry:
                return {}
            self._profile_project_roots[entry.ref] = set(_extract_project_roots(tree))
            catalog, paths_by_id = _extract_project_catalog(tree)
            self._project_catalog[entry.ref] = catalog
            self._project_paths_by_profile[entry.ref] = paths_by_id
            self._merge_profile_workspace_roots(entry.ref)
            return _extract_project_map(tree)
        return {}

    async def list_projects_local_profile(
        self,
        profile_ref: str,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if not lp.valid_ref(profile_ref):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            await self._read_session_projects(entry)
            authorize()
            return {
                'profile_ref': profile_ref,
                'projects': [dict(item) for item in self._project_catalog.get(entry.ref, [])],
            }
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def session_files_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        """Fetch bounded recent raw messages of one session to collect all verifiable result files."""
        if not lp.valid_ref(profile_ref) or not lp.literal(session_id):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            if entry.ref not in self._profile_project_roots:
                await self._read_session_projects(entry)
                authorize()
            encoded_sid = urllib.parse.quote(session_id, safe='')
            resp = await self._native_http(
                entry.profile_id,
                'GET',
                f'/api/sessions/{encoded_sid}/messages',
                params={
                    'profile': entry.name,
                    'limit': 200,
                    'offset': 0,
                    'order': 'latest',
                    'inline_images': 'false',
                    'include_compacted': 'true',
                },
            )
            authorize()
            raw_msgs = resp.get('messages')
            if not isinstance(raw_msgs, list):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
            projected_rows: list[dict[str, Any]] = []
            for idx, r in enumerate(raw_msgs):
                proj = project_display_row(r, fallback_id=f'file-scan-{idx}')
                if proj is not None:
                    projected_rows.append(proj)
            return {'session_id': session_id, 'messages': projected_rows}
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    def _record_session_metadata(
        self, profile: str, sid: str, row: dict[str, Any], projects: dict[str, tuple[str, str]],
    ) -> None:
        # Replace the snapshot so omitted/removed projects and pins cannot linger.
        meta = {key: row[key] for key in ('project_id', 'project_name', 'last_active') if row.get(key) is not None}
        meta['pinned'] = row.get('pinned') is True
        if sid in projects:
            meta['project_id'], meta['project_name'] = projects[sid]
        self._session_meta[(profile, sid)] = meta

    async def _read_inventory(
        self,
        entry: _ProfileEntry,
        *,
        limit: int,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        offset = self._decode_inventory_cursor(cursor, entry) if cursor is not None else 0
        data = await self._native_http(
            entry.profile_id,
            'GET',
            '/api/sessions',
            params={
                'profile': entry.name,
                'limit': limit,
                'offset': offset,
                'order': 'recent',
                'archived': 'exclude',
            },
        )
        raw_rows = data.get('sessions')
        if not isinstance(raw_rows, list):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')

        project_map = await self._read_session_projects(entry)

        observed = self._observe_sessions()
        active_status: dict[str, str] = {}
        with contextlib.suppress(Exception):
            active_res = await self._ws_rpc('session.active_list', {'profile': entry.name}, timeout=5.0)
            active_rows = active_res.get('sessions') if isinstance(active_res, dict) else active_res
            if isinstance(active_rows, list):
                for arow in active_rows:
                    if not isinstance(arow, dict):
                        continue
                    asid = arow.get('session_id') or arow.get('id')
                    astatus = str(arow.get('status') or arow.get('state') or '').lower()
                    if isinstance(asid, str) and asid:
                        active_status[asid] = astatus

        waiting_hydrated = 0
        recent_models_seen: list[str] = []
        sessions_out: list[dict[str, Any]] = []
        for row in raw_rows[:lp.LIST_LIMIT]:
            if not isinstance(row, dict):
                continue
            sid = row.get('id') or row.get('session_id')
            if not isinstance(sid, str) or not sid:
                continue
            row_model = row.get('model')
            if isinstance(row_model, str) and row_model.strip() and len(row_model.strip()) <= 200:
                m_clean = row_model.strip()
                if m_clean not in recent_models_seen and len(recent_models_seen) < 16:
                    recent_models_seen.append(m_clean)
            row_title = row.get('title') if isinstance(row.get('title'), str) else None
            if row_title and row_title.strip():
                self._session_titles[(entry.name, sid)] = row_title.strip()[:80]
            for root_key in ('cwd', 'workspace', 'project_path', 'working_dir'):
                raw_root = row.get(root_key)
                if isinstance(raw_root, str) and raw_root.strip():
                    cand = raw_root.strip()
                    if not _is_unc_or_device(cand):
                        p = Path(cand)
                        if '..' not in p.parts and p.is_absolute():
                            sess_roots = self._profile_session_roots.setdefault(entry.ref, set())
                            if p not in sess_roots and len(sess_roots) < 64:
                                sess_roots.add(p)
                                self._merge_profile_workspace_roots(entry.ref)
                    break
            self._record_session_metadata(entry.name, sid, row, project_map)
            self._evict_session_maps_if_needed()
            ast = active_status.get(sid, '')
            if ast == 'waiting' and waiting_hydrated < 3:
                with contextlib.suppress(Exception):
                    await self._ensure_session_attached(entry, sid, force_refresh=True)
                    waiting_hydrated += 1
            live = self._live_sessions.get((entry.name, sid))
            if live is not None and not self._unchanged(observed.get((entry.name, sid)), live):
                ast = ''  # The event stream or a fresh resume superseded active_list.
            if ast in ('working', 'starting', 'running', 'waiting') or (live and live.execution_state == 'running'):
                state_val = 'running'
            else:
                state_val = 'idle'
            needs_input = ast == 'waiting'
            out: dict[str, Any] = {
                'session_id': sid,
                'title': row.get('title') if isinstance(row.get('title'), str) else None,
                'state': state_val,
            }
            for bfield in ('pinned', 'archived', 'unread'):
                if type(row.get(bfield)) is bool:
                    out[bfield] = row[bfield]
            for tfield in ('started_at', 'last_active'):
                if row.get(tfield) is not None:
                    out[tfield] = row[tfield]
            if sid in project_map:
                out['project_id'], out['project_name'] = project_map[sid]
            if live is not None:
                if state_val == 'running' and live.active_tool:
                    out['active_tool'] = live.active_tool
                approvals = sum(1 for p in live.pending.values() if p.get('kind') in ('approval', 'tool_approval'))
                clarifies = sum(1 for p in live.pending.values() if p.get('kind') == 'clarify')
                if approvals:
                    out['pending_approvals'] = approvals
                    needs_input = True
                if clarifies:
                    out['pending_clarifies'] = clarifies
                    needs_input = True
            if needs_input:
                out['needs_input'] = True
            sessions_out.append(out)

        total = data.get('total')
        if type(total) is int:
            has_more = total > offset + len(sessions_out)
        else:
            has_more = bool(data.get('has_more') is True or len(raw_rows) >= limit)
        next_offset = offset + len(sessions_out)
        next_cursor: str | None = None
        if has_more and sessions_out and next_offset < 1000:
            next_cursor = self._encode_inventory_cursor(entry, next_offset)
        if recent_models_seen and offset == 0:
            self._recent_models[entry.name] = recent_models_seen
        return lp.inventory({
            'scope': 'stored',
            'sessions': sessions_out,
            'has_more': has_more,
            'next_cursor': next_cursor,
            'pagination_available': True,
        })

    async def view_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        limit: int = 15,
        cursor: str | None = None,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        params: dict[str, Any] = {'session_id': session_id, 'limit': limit}
        if cursor is not None:
            params['cursor'] = cursor
        return await self.read_local_profiles(lp.VIEW, params, profile_ref=profile_ref, authorize=authorize)

    async def find_local_profile_message(
        self,
        profile_ref: str,
        session_id: str,
        message_id: int | str,
        *,
        authorize: Callable[[], None],
        max_scan_rows: int = 12_000,
    ) -> dict[str, Any]:
        """Fast 500-row batch message lookup for TTS on older visible messages."""
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_params(lp.VIEW, {'session_id': session_id, 'limit': 1}):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            encoded_sid = urllib.parse.quote(session_id, safe='')
            batch_limit = 500
            for _attempt in range(2):
                head_fp: str | None = None
                matches: list[dict[str, Any]] = []
                offset = 0
                drifted = False
                while offset < max_scan_rows:
                    authorize()
                    resp = await self._native_http(
                        entry.profile_id,
                        'GET',
                        f'/api/sessions/{encoded_sid}/messages',
                        params={
                            'profile': entry.name,
                            'limit': batch_limit,
                            'offset': offset,
                            'order': 'latest',
                            'inline_images': 'false',
                            'include_compacted': 'true',
                        },
                    )
                    authorize()
                    batch_msgs = resp.get('messages')
                    if not isinstance(batch_msgs, list):
                        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
                    if offset == 0:
                        head_fp = compute_head_fingerprint(batch_msgs[-1] if batch_msgs else None)
                    total_in_batch = len(batch_msgs)
                    for idx, raw_row in enumerate(batch_msgs):
                        tail_pos = offset + (total_in_batch - 1 - idx)
                        proj = project_display_row(raw_row, fallback_id=f'raw-{tail_pos}')
                        if proj is None:
                            continue
                        item = dict(proj)
                        if 'id' not in item and 'row_id' in item:
                            item['id'] = item['row_id']
                        if type(item.get('id')) is type(message_id) and item.get('id') == message_id:
                            matches.append(item)
                    if matches:
                        return {'session_id': session_id, 'messages': matches}
                    if total_in_batch < batch_limit:
                        break
                    offset += total_in_batch
                    if offset >= batch_limit and head_fp is not None:
                        head_check = await self._native_http(
                            entry.profile_id,
                            'GET',
                            f'/api/sessions/{encoded_sid}/messages',
                            params={
                                'profile': entry.name,
                                'limit': 1,
                                'offset': 0,
                                'order': 'latest',
                                'inline_images': 'false',
                                'include_compacted': 'true',
                            },
                        )
                        authorize()
                        h_msgs = head_check.get('messages')
                        cur_fp = compute_head_fingerprint(h_msgs[-1] if isinstance(h_msgs, list) and h_msgs else None)
                        if cur_fp != head_fp:
                            drifted = True
                            break
                if not drifted:
                    return {'session_id': session_id, 'messages': matches}
            return {'session_id': session_id, 'messages': []}
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    @staticmethod
    def _dedupe_prepend_raw_batch(
        older_batch: list[dict[str, Any]],
        acc_raw: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Prepend older_batch to acc_raw while dropping overlapping seam rows caused by live appends."""
        if not older_batch:
            return acc_raw
        if not acc_raw:
            return list(older_batch)
        existing_head_ids: set[str] = set()
        for row in acc_raw[:min(len(acc_raw), 64)]:
            rid = _raw_row_id(row)
            if rid is not None:
                existing_head_ids.add(str(rid))
        if not existing_head_ids:
            return older_batch + acc_raw
        trimmed = list(older_batch)
        while trimmed:
            rid = _raw_row_id(trimmed[-1])
            if rid is not None and str(rid) in existing_head_ids:
                trimmed.pop()
            else:
                break
        return trimmed + acc_raw

    @staticmethod
    def _count_compacted_groups_fast(raw_rows: list[dict[str, Any]]) -> tuple[int, bool]:
        """Fast O(N) count of compacted display items without running secret-redaction regexes.

        Returns ``(item_count, oldest_item_is_operation_group)``.
        """
        count = 0
        in_op_run = False
        first_is_op: bool | None = None
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            if row.get('display_kind') == 'hidden' or row.get('model_only') is True or row.get('hidden') is True:
                continue
            raw_dm = row.get('display_metadata')
            if isinstance(raw_dm, dict) and (raw_dm.get('hidden') is True or raw_dm.get('model_only') is True):
                continue
            role = row.get('role')
            if role not in ('user', 'assistant', 'system', 'tool'):
                continue
            is_op = role == 'tool'
            if not is_op and role == 'assistant' and row.get('tool_calls'):
                txt = row.get('display_content') if isinstance(row.get('display_content'), str) else row.get('content')
                has_text = isinstance(txt, str) and bool(txt.strip())
                has_media = isinstance(raw_dm, dict) and bool(raw_dm.get('reply_media'))
                if not has_text and not has_media:
                    is_op = True
            if is_op:
                if not in_op_run:
                    count += 1
                    if first_is_op is None:
                        first_is_op = True
                    in_op_run = True
            else:
                in_op_run = False
                count += 1
                if first_is_op is None:
                    first_is_op = False
        return count, bool(first_is_op)

    async def operations_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        from_row_id: str,
        to_row_id: str,
        offset: int = 0,
        limit: int = 30,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if (
            not lp.valid_ref(profile_ref)
            or not lp.literal(session_id)
            or not isinstance(from_row_id, str) or not from_row_id.strip() or len(from_row_id) > 128
            or not isinstance(to_row_id, str) or not to_row_id.strip() or len(to_row_id) > 128
            or type(offset) is not int or not 0 <= offset <= 5000
            or type(limit) is not int or not 1 <= limit <= 100
        ):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            cache_key = (profile_ref, session_id, from_row_id, to_row_id)
            now_mono = time.monotonic()
            cached_entry = self._ops_steps_cache.get(cache_key)
            if cached_entry is not None and (now_mono - cached_entry[0]) <= 60.0:
                all_steps = cached_entry[1]
                total = len(all_steps)
                return {
                    'session_id': session_id,
                    'from_row_id': from_row_id,
                    'to_row_id': to_row_id,
                    'total': total,
                    'offset': offset,
                    'limit': limit,
                    'has_more': (offset + limit) < total,
                    'operations': all_steps[offset:offset + limit],
                }

            encoded_sid = urllib.parse.quote(session_id, safe='')
            batch_limit = 500
            max_batches = 24
            scan_offset = 0
            acc_raw: list[dict[str, Any]] = []
            found_from = False
            found_to = False
            from_idx_in_batch = -1
            for _batch in range(max_batches):
                authorize()
                resp = await self._native_http(
                    entry.profile_id,
                    'GET',
                    f'/api/sessions/{encoded_sid}/messages',
                    params={
                        'profile': entry.name,
                        'limit': batch_limit,
                        'offset': scan_offset,
                        'order': 'latest',
                        'inline_images': 'false',
                        'include_compacted': 'true',
                    },
                )
                authorize()
                batch_msgs = resp.get('messages')
                if not isinstance(batch_msgs, list):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
                scan_offset += len(batch_msgs)

                # Scan only this batch O(len(batch)) and discard newer rows once to_row_id is located.
                to_idx_in_batch = -1
                from_idx_in_batch = -1
                for idx, row in enumerate(batch_msgs):
                    rid = _raw_row_id(row)
                    if rid is None:
                        continue
                    rid_s = str(rid)
                    if rid_s == to_row_id:
                        to_idx_in_batch = idx
                    if rid_s == from_row_id and from_idx_in_batch < 0:
                        from_idx_in_batch = idx

                if not found_to:
                    if to_idx_in_batch >= 0:
                        found_to = True
                        acc_raw = list(batch_msgs[:to_idx_in_batch + 1])
                        if from_idx_in_batch >= 0 and from_idx_in_batch <= to_idx_in_batch:
                            found_from = True
                    # If neither from nor to is in this batch, discard it to keep RAM tiny!
                else:
                    acc_raw = self._dedupe_prepend_raw_batch(batch_msgs, acc_raw)
                    if from_idx_in_batch >= 0:
                        found_from = True

                if len(batch_msgs) < batch_limit:
                    break
                if found_from and found_to:
                    # Ensure at least 2 preceding rows exist for args_summary resolution if available.
                    if from_idx_in_batch >= 2:
                        break
                    # Otherwise fetch 1 more small batch of 4 rows to capture preceding tool_calls assistant row.
                    extra = await self._native_http(
                        entry.profile_id,
                        'GET',
                        f'/api/sessions/{encoded_sid}/messages',
                        params={
                            'profile': entry.name,
                            'limit': 4,
                            'offset': scan_offset,
                            'order': 'latest',
                            'inline_images': 'false',
                            'include_compacted': 'true',
                        },
                    )
                    authorize()
                    extra_msgs = extra.get('messages')
                    if isinstance(extra_msgs, list) and extra_msgs:
                        acc_raw = self._dedupe_prepend_raw_batch(extra_msgs, acc_raw)
                    break

            if not (found_from and found_to):
                return {
                    'session_id': session_id,
                    'from_row_id': from_row_id,
                    'to_row_id': to_row_id,
                    'total': 0,
                    'offset': offset,
                    'limit': limit,
                    'has_more': False,
                    'not_found': True,
                    'operations': [],
                }

            if len(acc_raw) > 100:
                full_sliced = await asyncio.to_thread(
                    project_operation_steps_slice,
                    acc_raw,
                    from_row_id=from_row_id,
                    to_row_id=to_row_id,
                    offset=0,
                    limit=5100,
                )
            else:
                full_sliced = project_operation_steps_slice(
                    acc_raw,
                    from_row_id=from_row_id,
                    to_row_id=to_row_id,
                    offset=0,
                    limit=5100,
                )
            all_steps = full_sliced['operations']
            if len(self._ops_steps_cache) >= 16:
                self._ops_steps_cache.pop(next(iter(self._ops_steps_cache)), None)
            self._ops_steps_cache[cache_key] = (time.monotonic(), all_steps)
            total = len(all_steps)
            return {
                'session_id': session_id,
                'from_row_id': from_row_id,
                'to_row_id': to_row_id,
                'total': total,
                'offset': offset,
                'limit': limit,
                'has_more': (offset + limit) < total,
                'operations': all_steps[offset:offset + limit],
            }
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def _read_view(
        self,
        entry: _ProfileEntry,
        *,
        session_id: str,
        limit: int,
        cursor: str | None,
        compact_ops: bool = False,
    ) -> dict[str, Any]:
        assert self._instance_id is not None and self._authority_epoch is not None
        owner = {
            'instance_id': self._instance_id,
            'profile_id': entry.profile_id,
            'authority_epoch': self._authority_epoch,
        }
        raw_offset = 0
        latest_raw_row: dict[str, Any] | None = None
        encoded_sid = urllib.parse.quote(session_id, safe='')
        decoded: dict[str, Any] | None = None
        frozen_head_fingerprint: str | None = None

        if cursor is not None:
            decoded = decode_cursor(
                cursor,
                secret_key=self._cursor_secret,
                session_id=session_id,
                owner=owner,
            )
            raw_offset = decoded['off']

        anchor_id = decoded.get('aid') if (compact_ops and isinstance(decoded, dict)) else None
        fetch_limit = 500 if compact_ops else min(500, limit * 6 + 32)
        max_hidden_skip_batches = 8
        scan_offset = raw_offset
        acc_raw: list[dict[str, Any]] = []
        last_batch_len = 0

        if compact_ops and anchor_id is not None and decoded is not None:
            # Stable anchor-ID backward scan: immune to rapid live tool appends at head.
            frozen_head_fingerprint = decoded['hf']
            anchor_str = str(anchor_id)
            scan_offset = max(0, raw_offset - 32)
            anchor_found = False
            for _batch in range(max_hidden_skip_batches):
                batch_offset = scan_offset
                resp = await self._native_http(
                    entry.profile_id,
                    'GET',
                    f'/api/sessions/{encoded_sid}/messages',
                    params={
                        'profile': entry.name,
                        'limit': fetch_limit,
                        'offset': batch_offset,
                        'order': 'latest',
                        'inline_images': 'false',
                        'include_compacted': 'true',
                    },
                )
                batch_msgs = resp.get('messages')
                if not isinstance(batch_msgs, list):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
                last_batch_len = len(batch_msgs)
                scan_offset = batch_offset + last_batch_len
                if not anchor_found:
                    found_idx: int | None = None
                    for idx in range(last_batch_len - 1, -1, -1):
                        rid = _raw_row_id(batch_msgs[idx])
                        if rid is not None and str(rid) == anchor_str:
                            found_idx = idx
                            break
                    if found_idx is None:
                        if last_batch_len < fetch_limit:
                            break
                        continue
                    anchor_found = True
                    # Index `found_idx` is the anchor row; strictly older rows are `batch_msgs[:found_idx]`.
                    raw_offset = batch_offset + (last_batch_len - found_idx)
                    acc_raw = list(batch_msgs[:found_idx])
                else:
                    acc_raw = self._dedupe_prepend_raw_batch(batch_msgs, acc_raw)

                compacted_count, oldest_is_op = self._count_compacted_groups_fast(acc_raw)
                enough = compacted_count > limit or (compacted_count == limit and not oldest_is_op)
                if enough or last_batch_len < fetch_limit:
                    break
            if not anchor_found:
                raise lp.LocalProfilesError('refresh_required')
        else:
            projected_count = 0
            for _batch in range(max_hidden_skip_batches):
                resp = await self._native_http(
                    entry.profile_id,
                    'GET',
                    f'/api/sessions/{encoded_sid}/messages',
                    params={
                        'profile': entry.name,
                        'limit': fetch_limit,
                        'offset': scan_offset,
                        'order': 'latest',
                        'inline_images': 'false',
                        'include_compacted': 'true',
                    },
                )
                batch_msgs = resp.get('messages')
                if not isinstance(batch_msgs, list):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
                if cursor is None and latest_raw_row is None and scan_offset == 0 and batch_msgs:
                    latest_raw_row = batch_msgs[-1]
                last_batch_len = len(batch_msgs)
                acc_raw = self._dedupe_prepend_raw_batch(batch_msgs, acc_raw)
                scan_offset += last_batch_len
                if compact_ops:
                    compacted_count, oldest_is_op = self._count_compacted_groups_fast(acc_raw)
                    enough = compacted_count > limit or (compacted_count == limit and not oldest_is_op)
                    if enough or last_batch_len < fetch_limit:
                        break
                else:
                    projected_count += sum(1 for r in batch_msgs if project_display_row(r, fallback_id='probe') is not None)
                    if projected_count >= limit or last_batch_len < fetch_limit:
                        break

        has_more_in_db = last_batch_len >= fetch_limit

        # R15-24: look back up to 3 small batches for tool-generated media split across the raw fetch cutoff.
        preceding_boundary_media: list[str] | None = None
        if has_more_in_db and acc_raw and needs_boundary_media_lookback_fast(
            acc_raw,
            limit=limit,
            compact_ops=compact_ops,
            has_more_in_db=has_more_in_db,
        ):
            lb_paths: list[str] = []
            lb_offset = scan_offset
            lb_limit = 64
            for _lb in range(3):
                lb_resp = await self._native_http(
                    entry.profile_id,
                    'GET',
                    f'/api/sessions/{encoded_sid}/messages',
                    params={
                        'profile': entry.name,
                        'limit': lb_limit,
                        'offset': lb_offset,
                        'order': 'latest',
                        'inline_images': 'false',
                        'include_compacted': 'true',
                    },
                )
                lb_msgs = lb_resp.get('messages')
                if not isinstance(lb_msgs, list) or not lb_msgs:
                    break
                found_paths, hit_stop = extract_trailing_tool_media(lb_msgs)
                if found_paths:
                    lb_paths = found_paths + lb_paths
                if hit_stop or len(lb_msgs) < lb_limit:
                    break
                lb_offset += len(lb_msgs)
            if lb_paths:
                preceding_boundary_media = lb_paths

        live = self._live_sessions.get((entry.name, session_id))
        execution = {
            'state': live.execution_state if live is not None else 'idle',
            'execution_generation': live.execution_generation if live is not None else None,
            'inflight': None,
        }
        stream = {
            'replay_epoch': live.replay_epoch if live is not None else None,
            'last_sequence': live.last_sequence if live is not None else None,
        }

        # Validate the cursor against the owner *after* the offset-based reads. An
        # append during paging shifts those offsets even when the cursor was fresh.
        # Anchor-ID paging resolves the exact row ID and preserves the frozen head fingerprint.
        if cursor is not None and frozen_head_fingerprint is None:
            head_resp = await self._native_http(
                entry.profile_id,
                'GET',
                f'/api/sessions/{encoded_sid}/messages',
                params={
                    'profile': entry.name,
                    'limit': 1,
                    'offset': 0,
                    'order': 'latest',
                    'inline_images': 'false',
                    'include_compacted': 'true',
                },
            )
            head_msgs = head_resp.get('messages')
            latest_raw_row = head_msgs[-1] if isinstance(head_msgs, list) and head_msgs else None

        if len(acc_raw) > 250:
            page = await asyncio.to_thread(
                project_view_page,
                acc_raw,
                session_id=session_id,
                owner=owner,
                limit=limit,
                cursor=cursor,
                raw_offset=raw_offset,
                fetch_limit=fetch_limit,
                latest_raw_row=latest_raw_row,
                secret_key=self._cursor_secret,
                execution=execution,
                stream=stream,
                is_initial_head=(cursor is None),
                has_more_in_db=has_more_in_db,
                preceding_boundary_media=preceding_boundary_media,
                compact_ops=compact_ops,
                frozen_head_fingerprint=frozen_head_fingerprint,
            )
        else:
            page = project_view_page(
                acc_raw,
                session_id=session_id,
                owner=owner,
                limit=limit,
                cursor=cursor,
                raw_offset=raw_offset,
                fetch_limit=fetch_limit,
                latest_raw_row=latest_raw_row,
                secret_key=self._cursor_secret,
                execution=execution,
                stream=stream,
                is_initial_head=(cursor is None),
                has_more_in_db=has_more_in_db,
                preceding_boundary_media=preceding_boundary_media,
                compact_ops=compact_ops,
                frozen_head_fingerprint=frozen_head_fingerprint,
            )

        # R15-03: resolve visible_head across trailing tool/hidden rows when initial head has_more_in_db.
        if cursor is None and isinstance(page.get('window'), dict) and page['window'].get('visible_head') is None and has_more_in_db:
            vh_offset = scan_offset
            vh_limit = 76
            resolved_vh: str | None = None
            exhausted = False
            for _vh_batch in range(8):
                vh_resp = await self._native_http(
                    entry.profile_id,
                    'GET',
                    f'/api/sessions/{encoded_sid}/messages',
                    params={
                        'profile': entry.name,
                        'limit': vh_limit,
                        'offset': vh_offset,
                        'order': 'latest',
                        'inline_images': 'false',
                        'include_compacted': 'true',
                    },
                )
                vh_msgs = vh_resp.get('messages')
                if not isinstance(vh_msgs, list):
                    break
                for raw_row in reversed(vh_msgs):
                    if not isinstance(raw_row, dict) or raw_row.get('role') not in ('user', 'assistant'):
                        continue
                    proj = project_display_row(raw_row, fallback_id='vh')
                    if _is_visible_conversation_row(raw_row, proj):
                        resolved_vh = f'vis-{compute_head_fingerprint(raw_row)}'
                        break
                if resolved_vh is not None:
                    break
                if len(vh_msgs) < vh_limit:
                    exhausted = True
                    break
                vh_offset += len(vh_msgs)
            if resolved_vh is not None:
                page['window']['visible_head'] = resolved_vh
            elif exhausted:
                page['window']['visible_head'] = 'empty'

        return lp.view(page, {'session_id': session_id, 'limit': limit, 'cursor': cursor}, instance_id=self._instance_id)

    async def state_local_profile(self, profile_ref: str, session_id: str, *, authorize: Callable[[], None]) -> dict[str, Any]:
        params = {'session_id': session_id}
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_params(lp.STATE, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            live = await self._ensure_session_attached(entry, session_id, force_refresh=True)
            authorize()
            result: dict[str, Any] = {
                'session_id': session_id,
                'pending': list(live.pending.values()),
                'execution_generation': live.execution_generation,
                'execution_state': live.execution_state,
                'profile_ref': profile_ref,
            }
            if live.execution_state == 'running':
                if live.active_tool:
                    result['active_tool'] = live.active_tool
                if live.stage:
                    result['stage'] = live.stage
                if live.streaming_text:
                    result['streaming_text'] = live.streaming_text
            if live.operations:
                result['operations'] = [dict(op) for op in live.operations]
            return result
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def create_local_profile(
        self,
        profile_ref: str,
        request_id: str,
        title: str | None = None,
        *,
        project_id: str | None = None,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        params: dict[str, Any] = {'request_id': request_id}
        if title is not None:
            params['title'] = title
        if project_id is not None:
            params['project_id'] = project_id
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.CREATE, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            wire: dict[str, Any] = {'profile': entry.name, 'source': 'gui', 'request_id': request_id}
            if title is not None:
                wire['title'] = title
            if project_id is not None:
                paths_map = self._project_paths_by_profile.get(entry.ref, {})
                if project_id not in paths_map:
                    await self._read_session_projects(entry)
                    authorize()
                    paths_map = self._project_paths_by_profile.get(entry.ref, {})
                resolved_proj = paths_map.get(project_id)
                if resolved_proj is None:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                raw_stock_pid, resolved_proj_path = resolved_proj
                wire['project_id'] = raw_stock_pid
                wire['cwd'] = str(resolved_proj_path)
                wire['cwd_explicit'] = True
            raw = await self._ws_rpc('session.create', wire)
            authorize()
            if not isinstance(raw, dict) or not lp.literal(raw.get('session_id')):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
            result_payload: dict[str, Any] = {
                'session_id': raw['session_id'],
                'title': raw.get('title') if isinstance(raw.get('title'), str) else (title or ''),
                'profile_ref': profile_ref,
            }
            if project_id is not None:
                result_payload['project_id'] = project_id
            return result_payload
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def submit_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        submission_id: str,
        text: str,
        *,
        authorize: Callable[[], None],
        image_attachment: dict[str, Any] | None = None,
        image_attachments: list[dict[str, Any]] | None = None,
        _dispatch_state: dict[str, bool] | None = None,
        expected_visible_head: str | None = None,
    ) -> dict[str, Any]:
        all_images: list[dict[str, Any]] = []
        if image_attachments:
            all_images.extend(image_attachments)
        elif image_attachment is not None:
            all_images.append(image_attachment)
        params: dict[str, Any] = {'session_id': session_id, 'text': text, 'submission_id': submission_id}
        if len(all_images) == 1 and image_attachments is None:
            params['image_attachment'] = all_images[0]
        elif all_images:
            params['image_attachments'] = all_images
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.SUBMIT, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations or (all_images and not self._allow_images):
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            await self._ensure_session_attached(entry, session_id)
            wire: dict[str, Any] = {
                'profile': entry.name,
                'session_id': session_id,
                'text': text,
                'submission_id': submission_id,
            }
            if expected_visible_head is not None:
                authorize()
                head_page = await self._read_view(
                    entry, session_id=session_id, limit=15, cursor=None, compact_ops=True,
                )
                live_vh = (head_page.get('window') or {}).get('visible_head') if isinstance(head_page, dict) else None
                if live_vh is None or live_vh != expected_visible_head:
                    raise lp.LocalProfilesError('HISTORY_CHANGED_CONFLICT')
            attached_list: list[dict[str, Any]] = []
            try:
                if all_images:
                    for img in all_images:
                        authorize()
                        attached = await self._ws_rpc(
                            'image.attach_bytes',
                            {
                                'profile': entry.name,
                                'session_id': session_id,
                                'content_base64': img['content_base64'],
                                'filename': img['filename'],
                                'ext': img['ext'],
                            },
                        )
                        if (not isinstance(attached, dict) or not isinstance(attached.get('path'), str)
                                or not attached['path'].strip()):
                            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
                        attached_list.append({
                            'path': attached['path'],
                            'mime': attached.get('mime') or ('image/png' if img['ext'] == 'png' else 'image/jpeg'),
                        })
                    wire['attachments'] = attached_list
                authorize()
                raw = await self._ws_rpc('prompt.submit', wire, dispatch_state=_dispatch_state)
            except BaseException:
                if attached_list and not (_dispatch_state and _dispatch_state.get('dispatched')):
                    for item in attached_list:
                        with contextlib.suppress(Exception):
                            await self._ws_rpc(
                                'image.detach',
                                {
                                    'profile': entry.name,
                                    'session_id': session_id,
                                    'path': item['path'],
                                },
                                timeout=3.0,
                            )
                raise
            authorize()
            if not isinstance(raw, dict):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
            wrapped = {
                'receipt': raw.get('receipt') if isinstance(raw.get('receipt'), dict) else raw,
                'session_id': raw.get('session_id') or session_id,
                'authority_epoch': self._authority_epoch,
            }
            return lp.project_write_receipt(
                wrapped,
                requested_session_id=session_id,
                submission_id=submission_id,
                profile_ref=profile_ref,
            )
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def receipt_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        submission_id: str,
        admission_id: str,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        params = {'session_id': session_id, 'admission_id': admission_id}
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.RECEIPT, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            raw = await self._ws_rpc(
                'prompt.receipt',
                {
                    'profile': entry.name,
                    'session_id': session_id,
                    'admission_id': admission_id,
                    'include_result': True,
                },
            )
            authorize()
            if not isinstance(raw, dict):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
            wrapped = {
                'receipt': raw.get('receipt') if isinstance(raw.get('receipt'), dict) else raw,
                'session_id': raw.get('session_id') or session_id,
                'authority_epoch': self._authority_epoch,
            }
            return lp.project_write_receipt(
                wrapped,
                requested_session_id=session_id,
                submission_id=submission_id,
                profile_ref=profile_ref,
                expected_admission_id=admission_id,
            )
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def decide_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        execution_generation: int,
        prompt_id: str,
        choice: str,
        *,
        authorize: Callable[[], None],
        _dispatch_state: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        params = {
            'session_id': session_id,
            'execution_generation': execution_generation,
            'prompt_id': prompt_id,
            'choice': choice,
        }
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.DECIDE, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            state_data = await self.state_local_profile(profile_ref, session_id, authorize=authorize)
            live_gen = state_data.get('execution_generation') if isinstance(state_data, dict) else None
            if type(live_gen) is not int or live_gen != execution_generation:
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            pending_list = state_data.get('pending') if isinstance(state_data, dict) else []
            matched = next(
                (
                    p for p in (pending_list or [])
                    if isinstance(p, dict)
                    and p.get('prompt_id') == prompt_id
                    and p.get('execution_generation') == execution_generation
                ),
                None,
            )
            if matched is None:
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            if matched.get('kind') not in ('approval', 'tool_approval') or choice not in (matched.get('choices') or ()):
                raise lp.LocalProfilesError('LOCAL_PROFILES_DESKTOP_REQUIRED')
            authorize()
            if _dispatch_state is not None:
                _dispatch_state['dispatched'] = True
            raw = await self._ws_rpc('approval.respond', {'profile': entry.name, **params})
            authorize()
            if not isinstance(raw, dict):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if 'prompt_id' in raw and raw.get('prompt_id') != prompt_id:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if raw.get('status') == 'already_resolved':
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            if 'decision' in raw and raw.get('decision') != choice:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            canonical_resolved = raw.get('status') == 'resolved'
            decision_ok = (
                (raw.get('accepted') is None or type(raw.get('accepted')) is bool)
                and (raw.get('ok') is None or type(raw.get('ok')) is bool)
                and raw.get('accepted') is not False
                and raw.get('ok') is not False
                and (
                    canonical_resolved
                    or (
                        raw.get('decision') == choice
                        if 'decision' in raw
                        else (raw.get('accepted') is True or raw.get('ok') is True)
                    )
                )
            )
            if not decision_ok:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            live = self._live_sessions.get((entry.name, session_id))
            if live is not None:
                live.pending.pop(prompt_id, None)
            return {
                'accepted': True,
                'session_id': session_id,
                'prompt_id': prompt_id,
                'choice': choice,
                'profile_ref': profile_ref,
                'decision': raw.get('decision') if isinstance(raw, dict) else None,
            }
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def clarify_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        execution_generation: int,
        prompt_id: str,
        answer: str,
        *,
        authorize: Callable[[], None],
        _dispatch_state: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        params = {
            'session_id': session_id,
            'execution_generation': execution_generation,
            'prompt_id': prompt_id,
            'answer': answer,
        }
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.CLARIFY, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            state_data = await self.state_local_profile(profile_ref, session_id, authorize=authorize)
            live_gen = state_data.get('execution_generation') if isinstance(state_data, dict) else None
            if type(live_gen) is not int or live_gen != execution_generation:
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            pending_items = state_data.get('pending') if isinstance(state_data, dict) else None
            match = None
            if isinstance(pending_items, list):
                for item in pending_items:
                    if (
                        isinstance(item, dict)
                        and item.get('prompt_id') == prompt_id
                        and item.get('execution_generation') == execution_generation
                    ):
                        match = item
                        break
            if match is None:
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            if match.get('kind') != 'clarify':
                raise lp.LocalProfilesError('LOCAL_PROFILES_DESKTOP_REQUIRED')
            authorize()
            if _dispatch_state is not None:
                _dispatch_state['dispatched'] = True
            raw = await self._ws_rpc('clarify.respond', {'profile': entry.name, **params})
            authorize()
            if not isinstance(raw, dict):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if 'prompt_id' in raw and raw.get('prompt_id') != prompt_id:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if raw.get('status') == 'already_resolved':
                raise lp.LocalProfilesError('LOCAL_PROFILES_STALE_PROMPT')
            canonical_resolved = raw.get('status') == 'resolved'
            clarify_ok = (
                (raw.get('answered') is None or type(raw.get('answered')) is bool)
                and (raw.get('accepted') is None or type(raw.get('accepted')) is bool)
                and (raw.get('ok') is None or type(raw.get('ok')) is bool)
                and raw.get('answered') is not False
                and raw.get('accepted') is not False
                and raw.get('ok') is not False
                and (
                    canonical_resolved
                    or raw.get('answered') is True
                    or raw.get('accepted') is True
                    or raw.get('ok') is True
                )
            )
            if not clarify_ok:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            live = self._live_sessions.get((entry.name, session_id))
            if live is not None:
                live.pending.pop(prompt_id, None)
            return {
                'accepted': True,
                'session_id': session_id,
                'prompt_id': prompt_id,
                'profile_ref': profile_ref,
                'result': raw if isinstance(raw, dict) else None,
            }
        except lp.LocalProfilesError:
            raise
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def mutate_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        operation: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if operation == 'rename':
            params: dict[str, Any] = {'session_id': session_id, 'operation': 'rename', 'title': title}
            payload: dict[str, Any] = {'title': title}
        elif operation == 'sidebar':
            params = {'session_id': session_id, 'operation': 'sidebar', 'pinned': pinned}
            payload = {'pinned': pinned}
        else:
            raise lp.LocalProfilesError('BLOCKED_PROFILE_METHOD')
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.MUTATE, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            encoded_sid = urllib.parse.quote(session_id, safe='')
            snap = await self._native_http(
                entry.profile_id,
                'GET',
                f'/api/sessions/{encoded_sid}/mutation-snapshot',
                params={'profile': entry.name},
            )
            expected_rev = snap.get('revision') if type(snap.get('revision')) is int else 0
            req_id = f'hm-{uuid.uuid4().hex[:16]}'
            raw: Any = None
            for attempt in range(2):
                try:
                    authorize()
                    raw = await self._ws_rpc(
                        'session.mutate',
                        {
                            'profile': entry.name,
                            'session_id': session_id,
                            'request_id': req_id if attempt == 0 else f'hm-{uuid.uuid4().hex[:16]}',
                            'expected_revision': expected_rev,
                            'operation': operation,
                            'payload': payload,
                        },
                    )
                    break
                except _RpcError as exc:
                    data = exc.data if isinstance(exc.data, dict) else {}
                    if attempt == 0 and (
                        str(exc.code) == 'revision_conflict'
                        or 'revision' in str(exc).lower()
                    ) and type(data.get('revision')) is int:
                        expected_rev = data['revision']
                        continue
                    raise
            authorize()
            mutate_ok = (
                isinstance(raw, dict)
                and (raw.get('ok') is None or type(raw.get('ok')) is bool)
                and (raw.get('applied') is None or type(raw.get('applied')) is bool)
                and raw.get('ok') is not False
                and raw.get('applied') is not False
                and (
                    (type(raw.get('revision')) is int and raw['revision'] >= 0)
                    or raw.get('applied') is True
                    or raw.get('ok') is True
                )
            )
            if not mutate_ok:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            return {
                'applied': True,
                'session_id': session_id,
                'profile_ref': profile_ref,
                'operation': operation,
                'title': title,
                'pinned': pinned,
                'result': raw,
            }
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    @staticmethod
    def _validate_mutate_result(raw: Any, *, allow_statuses: tuple[str, ...] = ()) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
        for flag in ('ok', 'applied', 'accepted'):
            if flag in raw and raw[flag] is not None and type(raw[flag]) is not bool:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if raw.get(flag) is False:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
        if allow_statuses and raw.get('status') in allow_statuses:
            return raw
        if (
            (type(raw.get('revision')) is int and raw['revision'] >= 0)
            or (type(raw.get('runtime_revision')) is int and raw['runtime_revision'] >= 0)
            or raw.get('applied') is True
            or raw.get('ok') is True
            or raw.get('accepted') is True
            or raw.get('compacted') is True
            or raw.get('status') in ('applied', 'ok', 'completed')
        ):
            return raw
        raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')

    async def _mutate_with_retry(
        self,
        entry: _ProfileEntry,
        session_id: str,
        operation: str,
        payload: dict[str, Any],
        *,
        authorize: Callable[[], None] | None = None,
    ) -> Any:
        encoded_sid = urllib.parse.quote(session_id, safe='')
        for attempt in range(3):
            snap = await self._native_http(
                entry.profile_id,
                'GET',
                f'/api/sessions/{encoded_sid}/mutation-snapshot',
                params={'profile': entry.name},
            )
            if not isinstance(snap, dict):
                snap = {}
            raw_rev = snap.get('runtime_revision')
            if type(raw_rev) is not int:
                raw_rev = snap.get('revision')
            expected_rev = raw_rev if type(raw_rev) is int and raw_rev >= 0 else 0
            raw_gen = snap.get('runtime_generation')
            if type(raw_gen) is not int:
                raw_gen = snap.get('execution_generation')
            rpc_params: dict[str, Any] = {
                'profile': entry.name,
                'session_id': session_id,
                'request_id': f'hm-{uuid.uuid4().hex[:16]}',
                'expected_revision': expected_rev,
                'operation': operation,
                'payload': payload,
            }
            if type(raw_gen) is int and raw_gen >= 0:
                rpc_params['expected_generation'] = raw_gen
            elif operation in {'model', 'reasoning', 'workspace', 'editor_mcp', 'edit_policy', 'compress'}:
                rpc_params['expected_generation'] = 0
            try:
                if authorize is not None:
                    authorize()
                return await self._ws_rpc('session.mutate', rpc_params)
            except _RpcError as exc:
                haystack = f'{exc.code} {exc}'.lower()
                if attempt < 2 and (
                    'revision_conflict' in haystack
                    or 'stale_generation' in haystack
                    or 'revision' in haystack
                ):
                    continue
                raise
        return None

    async def _get_model_options(
        self,
        entry: _ProfileEntry,
        session_id: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        cache_key = (entry.name, session_id or '')
        lock = self._model_options_locks.setdefault(cache_key, asyncio.Lock())
        entry_ver = self._model_options_cache_ver.get(cache_key, 0)
        async with lock:
            now = time.monotonic()
            cur_ver = self._model_options_cache_ver.get(cache_key, 0)
            cached = self._model_options_cache.get(cache_key)
            if cached is not None and cached[0] > now and (not force_refresh or cur_ver > entry_ver):
                return cached[1]
            params: dict[str, Any] = {'profile': entry.name}
            if session_id:
                params['session_id'] = session_id
            raw = await self._ws_rpc('model.options', params, timeout=15.0)
            providers_out: list[dict[str, Any]] = []
            raw_providers = raw.get('providers') if isinstance(raw, dict) and isinstance(raw.get('providers'), list) else []
            for prov in raw_providers:
                if not isinstance(prov, dict):
                    continue
                slug = str(prov.get('slug') or '').strip()
                if not slug:
                    continue
                is_current = prov.get('is_current') is True
                authenticated = prov.get('authenticated') is True
                if not (authenticated or is_current):
                    continue
                raw_models = prov.get('models') if isinstance(prov.get('models'), list) else []
                models = [
                    str(m).strip()
                    for m in raw_models
                    if isinstance(m, str) and m.strip() and len(m.strip()) <= 200
                ][:120]
                raw_featured = prov.get('featured_models') if isinstance(prov.get('featured_models'), list) else []
                featured = [
                    str(m).strip()
                    for m in raw_featured
                    if isinstance(m, str) and m.strip() and len(m.strip()) <= 200
                ][:20]
                if not models and not is_current:
                    continue
                providers_out.append({
                    'slug': slug[:80],
                    'name': _clean_label(prov.get('name') or slug, fallback=slug),
                    'is_current': is_current,
                    'models': models,
                    'featured_models': featured,
                })
            providers_out.sort(key=lambda p: (not p['is_current'],))
            projected = {
                'model': str(raw.get('model') or '').strip() if isinstance(raw, dict) else '',
                'provider': str(raw.get('provider') or '').strip() if isinstance(raw, dict) else '',
                'providers': providers_out,
            }
            self._model_options_cache[cache_key] = (time.monotonic() + _MODEL_OPTIONS_CACHE_TTL_S, projected)
            self._model_options_cache_ver[cache_key] = cur_ver + 1
            while len(self._model_options_cache) > 128:
                oldest = next(iter(self._model_options_cache))
                if oldest == cache_key:
                    break
                self._model_options_cache.pop(oldest, None)
                self._model_options_cache_ver.pop(oldest, None)
                old_lock = self._model_options_locks.get(oldest)
                if old_lock is not None and not old_lock.locked():
                    self._model_options_locks.pop(oldest, None)
            return projected

    def _ui_preferences_root(self) -> Path:
        raw_orig = str(getattr(self, '_raw_hermes_home', self._hermes_home))
        if (
            not raw_orig
            or raw_orig.startswith('~')
            or _is_unc_or_device_path(raw_orig)
            or _has_unsafe_vis_chars(raw_orig)
        ):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        raw_p = Path(raw_orig)
        if '..' in raw_p.parts or not raw_p.is_absolute() or raw_p == Path(raw_p.anchor):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if os.name == 'nt' and not (len(raw_p.drive) == 2 and raw_p.drive[1] == ':' and raw_p.drive[0].isalpha()):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if _has_reparse_in_chain(raw_p):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        raw_home = str(self._hermes_home)
        if not raw_home or _is_unc_or_device_path(raw_home) or _has_unsafe_vis_chars(raw_home):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        home = Path(raw_home)
        if '..' in home.parts or not home.is_absolute() or home == Path(home.anchor):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if _has_reparse_in_chain(home):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        candidate = home.parent.parent if home.parent.name.lower() == 'profiles' else home
        if _is_unc_or_device_path(candidate) or candidate == Path(candidate.anchor) or _has_reparse_in_chain(candidate):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        root = candidate.resolve()
        if _is_unc_or_device_path(root) or root == Path(root.anchor) or _has_reparse_in_chain(root):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        return root

    def _read_desktop_visible_models(self) -> tuple[bool, list[str], list[str]]:
        """Read-only lookup of Hermes Desktop's curated ``hermes.desktop.visible-models``."""
        try:
            root = self._ui_preferences_root()
            pref_path = root / 'ui-preferences.json'
            if _is_reparse_or_link(pref_path):
                return (False, [], [])
            if pref_path.exists() and pref_path.resolve().parent != root:
                return (False, [], [])
            raw_bytes = _read_regular_file_bounded(pref_path, _UI_PREFS_MAX_TOTAL_CHARS)
            if raw_bytes is None:
                return (False, [], [])
            doc = json.loads(raw_bytes.decode('utf-8-sig'))
            ver = doc.get('version', 1) if isinstance(doc, dict) else None
            if not isinstance(doc, dict) or type(ver) is not int or ver != 1:
                return (False, [], [])
            values = doc.get('values')
            if not isinstance(values, dict) or 'hermes.desktop.visible-models' not in values:
                return (False, [], [])
            raw_val = values.get('hermes.desktop.visible-models')
            if isinstance(raw_val, str):
                parsed = json.loads(raw_val)
            elif isinstance(raw_val, list):
                parsed = raw_val
            else:
                return (False, [], [])
            if not isinstance(parsed, list):
                return (False, [], [])
            visible_models: list[str] = []
            visible_seen: set[str] = set()
            hidden_providers: list[str] = []
            hidden_seen: set[str] = set()
            for item in parsed[:_UI_PREFS_MAX_VISIBLE_ITEMS]:
                if not isinstance(item, str) or '::' not in item or len(item) > 284:
                    continue
                prov_slug, model_id = item.split('::', 1)
                prov_slug = prov_slug.strip()
                model_id = model_id.strip()
                if not prov_slug or len(prov_slug) > 80 or _has_unsafe_vis_chars(prov_slug):
                    continue
                if not model_id:
                    if prov_slug not in hidden_seen and len(hidden_providers) < 64:
                        hidden_seen.add(prov_slug)
                        hidden_providers.append(prov_slug)
                elif len(model_id) <= 200 and '::' not in model_id and not _has_unsafe_vis_chars(model_id):
                    key = f'{prov_slug}::{model_id}'
                    if key not in visible_seen and len(visible_models) < 100:
                        visible_seen.add(key)
                        visible_models.append(key)
            return (True, visible_models, hidden_providers)
        except (lp.LocalProfilesError, OSError, ValueError, TypeError):
            return (False, [], [])

    def _write_desktop_visible_model(
        self,
        action: str,
        provider_slug: str,
        model_id: str,
        providers_list: list[dict[str, Any]],
        *,
        authorize: Callable[[], None],
    ) -> tuple[bool, list[str], list[str]]:
        """Atomically update ``hermes.desktop.visible-models`` in ``ui-preferences.json``.

        Follows the exact Hermes 1.0 ``hermes_cli/ui_preferences.py`` + Electron
        ``ui-preferences.ts`` cross-process directory-lock and revision contract.
        """
        root = self._ui_preferences_root()
        pref_path = root / 'ui-preferences.json'
        lock_dir = root / 'ui-preferences.json.lock'
        if _is_reparse_or_link(pref_path) or _is_reparse_or_link(lock_dir):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if pref_path.parent.resolve() != root:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')

        owner_file = lock_dir / 'owner'
        token = f'{os.getpid()}-{secrets.token_hex(8)}'

        def _owns_lock() -> bool:
            if _is_reparse_or_link(lock_dir) or _is_reparse_or_link(owner_file):
                return False
            try:
                raw_owner = _read_regular_file_bounded(owner_file, 128)
            except (lp.LocalProfilesError, OSError):
                return False
            if raw_owner is None:
                return False
            try:
                return raw_owner.decode('utf-8-sig') == token
            except UnicodeDecodeError:
                return False

        def _break_stale_lock() -> None:
            try:
                lst = lock_dir.lstat()
            except FileNotFoundError:
                return
            except OSError as exc:
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from exc
            if stat.S_ISLNK(lst.st_mode) or bool(getattr(lst, 'st_file_attributes', 0) & 0x400) or not stat.S_ISDIR(lst.st_mode):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            if time.time() - lst.st_mtime <= _UI_PREFS_LOCK_STALE_S:
                return
            if _is_reparse_or_link(owner_file):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            try:
                raw_owner = _read_regular_file_bounded(owner_file, 128)
            except lp.LocalProfilesError:
                raise
            except OSError:
                return
            if raw_owner is not None:
                try:
                    owner_str = raw_owner.decode('utf-8-sig').strip()
                except UnicodeDecodeError:
                    return
                pid_str = owner_str.split('-', 1)[0]
                if not pid_str.isdigit():
                    return
                pid_val = int(pid_str)
                if pid_val <= 0 or pid_val > 0x7FFFFFFF or _is_pid_alive(pid_val):
                    return
                if _is_reparse_or_link(lock_dir):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                if not _delete_verified_regular_file(owner_file, raw_owner):
                    return
            if _is_reparse_or_link(lock_dir):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            with contextlib.suppress(OSError):
                os.rmdir(lock_dir)

        root.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + _UI_PREFS_LOCK_WAIT_S
        with _UI_PREFS_THREAD_LOCK:
            while True:
                if _is_reparse_or_link(lock_dir):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                try:
                    os.mkdir(lock_dir)
                    break
                except FileExistsError:
                    _break_stale_lock()
                    if time.monotonic() > deadline:
                        raise BackendUnavailable('preferences store is busy') from None
                    time.sleep(_UI_PREFS_LOCK_POLL_S)
            try:
                if _is_reparse_or_link(lock_dir) or _is_reparse_or_link(owner_file):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                _write_exclusive_private_file(owner_file, token.encode('utf-8'))
                authorize()

                corrupt = False
                current_rev = 0
                current_gen = ''
                base_doc: dict[str, Any] = {}
                values: dict[str, Any] = {}
                raw_bytes: bytes | None = None
                if pref_path.exists():
                    if _is_reparse_or_link(pref_path) or pref_path.resolve().parent != root:
                        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                    raw_bytes = _read_regular_file_bounded(pref_path, _UI_PREFS_MAX_TOTAL_CHARS)
                    if raw_bytes is not None:
                        try:
                            doc = json.loads(raw_bytes.decode('utf-8-sig'))
                        except (ValueError, UnicodeDecodeError):
                            doc = None
                        if isinstance(doc, dict):
                            if 'version' in doc and (type(doc['version']) is not int or doc['version'] != 1):
                                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                            rev = doc.get('revision', 0)
                            gen = doc.get('generation', '')
                            has_values = 'values' in doc
                            raw_vals = doc.get('values')
                            if (
                                type(rev) is not int
                                or rev < 0
                                or not has_values
                                or not isinstance(raw_vals, dict)
                            ):
                                corrupt = True
                            else:
                                current_rev = rev
                                current_gen = gen if isinstance(gen, str) else ''
                                base_doc = dict(doc)
                                values = dict(raw_vals)
                        else:
                            corrupt = True

                has_vis_key = 'hermes.desktop.visible-models' in values
                raw_vis = values.get('hermes.desktop.visible-models')
                stored: list[str] | None = None
                parsed_vis: Any = None
                if has_vis_key:
                    if isinstance(raw_vis, str):
                        try:
                            parsed_vis = json.loads(raw_vis)
                        except ValueError:
                            corrupt = True
                    elif isinstance(raw_vis, list):
                        parsed_vis = raw_vis
                    else:
                        corrupt = True
                    if parsed_vis is not None and not isinstance(parsed_vis, list):
                        corrupt = True
                if isinstance(parsed_vis, list):
                    if len(parsed_vis) > _UI_PREFS_MAX_VISIBLE_ITEMS:
                        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                    seen_s: set[str] = set()
                    stored = []
                    for item in parsed_vis:
                        if isinstance(item, str) and '::' in item and len(item) <= 284 and item not in seen_s:
                            seen_s.add(item)
                            stored.append(item)

                if stored is None:
                    stored = []
                    seen_seed: set[str] = set()
                    for prov in providers_list:
                        slug = str(prov.get('slug') or '').strip()
                        if not slug:
                            continue
                        featured = prov.get('featured_models') or []
                        seed_models = featured if featured else (prov.get('models') or [])[:50]
                        for m in seed_models:
                            k = f'{slug}::{m}'
                            if k not in seen_seed:
                                seen_seed.add(k)
                                stored.append(k)

                target_key = f'{provider_slug}::{model_id}'
                sentinel_key = f'{provider_slug}::'
                prov_prefix = f'{provider_slug}::'
                catalog_slugs = {str(p.get('slug') or '').strip() for p in providers_list if str(p.get('slug') or '').strip()}
                had_target = target_key in stored
                had_prov_entry = any(k.startswith(prov_prefix) for k in stored)

                if action == 'remove':
                    if provider_slug not in catalog_slugs and not had_prov_entry:
                        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                    if not had_target:
                        return self._read_desktop_visible_models()
                    stored = [k for k in stored if k != target_key]
                    has_remaining = any(
                        k.startswith(prov_prefix) and not k.endswith('::')
                        for k in stored
                    )
                    if not has_remaining and sentinel_key not in stored:
                        stored.append(sentinel_key)
                else:
                    stored = [k for k in stored if k != sentinel_key]
                    if target_key not in stored:
                        stored.append(target_key)

                if len(stored) > _UI_PREFS_MAX_VISIBLE_ITEMS:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')

                vis_json = json.dumps(stored, separators=(',', ':'), ensure_ascii=False)
                if len(vis_json) > _UI_PREFS_MAX_VALUE_CHARS:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                values['hermes.desktop.visible-models'] = vis_json

                known_list: list[str] = []
                known_seen: set[str] = set()
                has_known_key = 'hermes.desktop.known-models' in values
                raw_known = values.get('hermes.desktop.known-models')
                parsed_known: Any = None
                if has_known_key:
                    if isinstance(raw_known, str):
                        try:
                            parsed_known = json.loads(raw_known)
                        except ValueError:
                            corrupt = True
                    elif isinstance(raw_known, list):
                        parsed_known = raw_known
                    else:
                        corrupt = True
                    if parsed_known is not None and not isinstance(parsed_known, list):
                        corrupt = True
                if isinstance(parsed_known, list):
                    for item in parsed_known:
                        if isinstance(item, str) and '::' in item and item not in known_seen:
                            known_seen.add(item)
                            known_list.append(item)
                for prov in providers_list:
                    slug = str(prov.get('slug') or '').strip()
                    if not slug:
                        continue
                    for m in prov.get('models') or []:
                        k = f'{slug}::{m}'
                        if k not in known_seen and len(known_list) < 4096:
                            known_seen.add(k)
                            known_list.append(k)
                if (action == 'add' or had_target) and target_key not in known_seen and len(known_list) < 4096:
                    known_seen.add(target_key)
                    known_list.append(target_key)
                known_json = json.dumps(known_list, separators=(',', ':'), ensure_ascii=False)
                if len(known_json) <= _UI_PREFS_MAX_VALUE_CHARS:
                    values['hermes.desktop.known-models'] = known_json

                if len(values) > _UI_PREFS_MAX_KEYS:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')

                next_doc = dict(base_doc)
                next_doc['version'] = 1
                next_doc['generation'] = current_gen or secrets.token_hex(8)
                next_doc['revision'] = current_rev + 1
                next_doc['values'] = values
                body_bytes = (json.dumps(next_doc, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
                if len(body_bytes) > _UI_PREFS_MAX_TOTAL_CHARS:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')

                if not _owns_lock():
                    raise BackendUnavailable('preferences store lock was taken over')
                authorize()

                if corrupt and raw_bytes is not None:
                    backup_path = root / f'{pref_path.name}.corrupt-{int(time.time() * 1000)}-{secrets.token_hex(4)}'
                    _write_exclusive_private_file(backup_path, raw_bytes)

                tmp_path = root / f'.ui-preferences.json.{os.getpid()}.{secrets.token_hex(6)}.tmp'
                commit_fn = getattr(authorize, 'commit_locked', None)
                try:
                    _write_exclusive_private_file(tmp_path, body_bytes)
                    for attempt in range(5):
                        if not _owns_lock():
                            raise BackendUnavailable('preferences store lock was taken over')
                        try:
                            if callable(commit_fn):
                                commit_fn(lambda: os.replace(tmp_path, pref_path))
                            else:
                                authorize()
                                os.replace(tmp_path, pref_path)
                            break
                        except PermissionError:
                            if attempt == 4:
                                raise
                            time.sleep(0.025)
                except BaseException:
                    with contextlib.suppress(OSError):
                        tmp_path.unlink(missing_ok=True)
                    raise
            finally:
                if _owns_lock():
                    with contextlib.suppress(OSError):
                        if _delete_verified_regular_file(owner_file, token.encode('utf-8')) and not _is_reparse_or_link(lock_dir):
                            os.rmdir(lock_dir)
        return self._read_desktop_visible_models()

    async def controls_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        authorize: Callable[[], None],
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        if not lp.valid_ref(profile_ref) or not lp.literal(session_id):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            info: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                raw_info = await self._ws_rpc('session.info', {'profile': entry.name, 'session_id': session_id}, timeout=10.0)
                if isinstance(raw_info, dict):
                    info = raw_info
            stats: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                raw_stats = await self._ws_rpc('session.stats', {'profile': entry.name, 'session_id': session_id}, timeout=10.0)
                if isinstance(raw_stats, dict):
                    stats = raw_stats
            breakdown: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                raw_cb = await self._ws_rpc(
                    'session.context_breakdown',
                    {'profile': entry.name, 'session_id': session_id},
                    timeout=8.0,
                )
                if isinstance(raw_cb, dict):
                    breakdown = raw_cb
            opts = {'model': '', 'provider': '', 'providers': []}
            with contextlib.suppress(Exception):
                opts = await self._get_model_options(entry, session_id, force_refresh=force_refresh)
            authorize()
            ctx_tokens = stats.get('context_tokens')
            if type(ctx_tokens) is not int or ctx_tokens < 0:
                last_p = stats.get('last_prompt_tokens')
                ctx_tokens = last_p if type(last_p) is int and last_p >= 0 else None
            ctx_len = stats.get('context_length')
            if type(ctx_len) is not int or ctx_len <= 0:
                cfg_len = stats.get('config_context_length')
                ctx_len = cfg_len if type(cfg_len) is int and cfg_len > 0 else 0
            if ctx_len <= 0:
                info_len = info.get('context_length')
                if type(info_len) is int and info_len > 0:
                    ctx_len = info_len
            ctx_estimated = bool(
                stats.get('context_source') and stats.get('context_source') != 'provider_usage'
            )
            cb_used = breakdown.get('context_used')
            cb_max = breakdown.get('context_max')
            cb_est_total = breakdown.get('estimated_total')
            cb_pct = breakdown.get('context_percent')
            cb_est_flag = breakdown.get('context_estimated')
            cb_source = breakdown.get('context_source')
            cb_pct_override: int | None = None
            if (type(cb_used) is int and cb_used >= 0) or (type(cb_max) is int and cb_max > 0):
                used_fallback_est = False
                if type(cb_used) is int and cb_used > 0:
                    ctx_tokens = cb_used
                elif not ctx_tokens and type(cb_est_total) is int and cb_est_total > 0:
                    ctx_tokens = cb_est_total
                    used_fallback_est = True
                elif type(cb_used) is int and cb_used == 0 and ctx_tokens is None:
                    ctx_tokens = 0
                if type(cb_max) is int and cb_max > 0:
                    ctx_len = cb_max
                if used_fallback_est:
                    ctx_estimated = True
                elif isinstance(cb_est_flag, bool):
                    ctx_estimated = cb_est_flag
                elif isinstance(cb_source, str) and cb_source:
                    ctx_estimated = cb_source != 'provider_usage'
                if (
                    not used_fallback_est
                    and type(cb_used) is int
                    and type(cb_pct) is int
                    and 0 <= cb_pct <= 100
                    and ctx_len > 0
                    and ctx_tokens == cb_used
                ):
                    cb_pct_override = cb_pct
            if not ctx_tokens:
                with contextlib.suppress(Exception):
                    usage_res = await self._ws_rpc(
                        'slash.exec',
                        {'profile': entry.name, 'session_id': session_id, 'command': '/usage'},
                        timeout=5.0,
                    )
                    usage_out = usage_res.get('output') if isinstance(usage_res, dict) else None
                    if isinstance(usage_out, str) and usage_out:
                        ratio_m = _USAGE_CTX_RATIO_RE.search(usage_out)
                        if ratio_m is not None:
                            ctx_tokens = int(ratio_m.group(1).replace(',', ''))
                            if ctx_len <= 0:
                                parsed_len = int(ratio_m.group(2).replace(',', ''))
                                if parsed_len > 0:
                                    ctx_len = parsed_len
                            ctx_estimated = True
                        else:
                            est_m = _USAGE_EST_RE.search(usage_out)
                            if est_m is not None:
                                ctx_tokens = int(est_m.group(1).replace(',', ''))
                                ctx_estimated = True
            ctx_pct = (
                cb_pct_override
                if cb_pct_override is not None and ctx_tokens == cb_used
                else (min(100, round(ctx_tokens * 100 / ctx_len))
                      if ctx_len > 0 and ctx_tokens is not None else None)
            )
            total_tokens = stats.get('total_tokens')
            if type(total_tokens) is not int or total_tokens <= 0:
                info_usage = info.get('usage') if isinstance(info.get('usage'), dict) else {}
                info_total = info_usage.get('total')
                if type(info_total) is int and info_total >= 0:
                    total_tokens = info_total
            comp_count = stats.get('compression_count')
            raw_effort = info.get('reasoning_effort') or info.get('reasoning_effort_wire') or ''
            effort = raw_effort.strip().lower() if isinstance(raw_effort, str) else ''
            raw_wire = info.get('reasoning_effort_wire') or ''
            effort_wire = raw_wire.strip().lower() if isinstance(raw_wire, str) else ''
            cur_model = str(info.get('model') or opts.get('model') or '').strip()
            cur_provider = str(info.get('provider') or opts.get('provider') or '').strip()
            providers_list = opts.get('providers', [])
            suggested: list[dict[str, str]] = []
            seen_pairs: set[tuple[str, str]] = set()

            def _add_suggested(m: str, prov_slug: str) -> None:
                m_clean = m.strip()
                p_clean = prov_slug.strip()
                if not m_clean or len(suggested) >= 8:
                    return
                if not p_clean:
                    for p_item in providers_list:
                        if m_clean in p_item.get('models', []):
                            p_clean = p_item['slug']
                            break
                key = (p_clean, m_clean)
                if key in seen_pairs:
                    return
                seen_pairs.add(key)
                suggested.append({'model': m_clean, 'provider': p_clean})

            if cur_model:
                _add_suggested(cur_model, cur_provider)
            if opts.get('model'):
                _add_suggested(str(opts['model']), str(opts.get('provider') or ''))
            for rm in self._recent_models.get(entry.name, []):
                _add_suggested(rm, '')
            current_prov_entry = next((p for p in providers_list if p.get('is_current')), None)
            if current_prov_entry is not None:
                for fm in current_prov_entry.get('featured_models', []):
                    _add_suggested(fm, current_prov_entry['slug'])
                for top_m in current_prov_entry.get('models', []):
                    if len(suggested) >= 3:
                        break
                    _add_suggested(top_m, current_prov_entry['slug'])
            public_providers = [
                {
                    'slug': p['slug'],
                    'name': p['name'],
                    'is_current': p['is_current'],
                    'models': p['models'],
                }
                for p in providers_list
            ]
            desktop_customized, raw_visible, raw_hidden_providers = await asyncio.to_thread(
                self._read_desktop_visible_models
            )
            available_pairs = {
                f"{p['slug']}::{m}"
                for p in providers_list
                for m in p.get('models', [])
            }
            available_provider_slugs = {p['slug'] for p in providers_list}
            if cur_provider:
                available_provider_slugs.add(cur_provider)
            if cur_provider and cur_model:
                available_pairs.add(f'{cur_provider}::{cur_model}')
            visible_models = [k for k in raw_visible if k in available_pairs] if available_pairs else []
            hidden_providers = [s for s in raw_hidden_providers if s in available_provider_slugs] if available_provider_slugs else []
            return {
                'session_id': session_id,
                'profile_ref': profile_ref,
                'model': cur_model,
                'provider': cur_provider,
                'reasoning_effort': effort,
                'reasoning_effort_wire': effort_wire,
                'context_available': ctx_tokens is not None,
                'context_tokens': ctx_tokens,
                'context_length': ctx_len or None,
                'context_percent': ctx_pct,
                'context_estimated': ctx_tokens is not None and ctx_estimated,
                'total_tokens': total_tokens if type(total_tokens) is int and total_tokens >= 0 else 0,
                'compression_count': comp_count if type(comp_count) is int and comp_count >= 0 else 0,
                'suggested_models': suggested,
                'providers': public_providers,
                'visible_models': visible_models,
                'hidden_providers': hidden_providers,
                'desktop_visible_customized': desktop_customized,
                'visible_models_sync': bool(self._allow_mutations),
            }
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def update_controls_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        model: str | None = None,
        provider: str | None = None,
        reasoning_effort: str | None = None,
        confirm: str | None = None,
        visibility_action: str | None = None,
        visibility_provider: str | None = None,
        visibility_model: str | None = None,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if not lp.valid_ref(profile_ref) or not lp.literal(session_id):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        clean_model = model.strip() if isinstance(model, str) and model.strip() else None
        clean_provider = provider.strip() if isinstance(provider, str) and provider.strip() else None
        clean_effort = reasoning_effort.strip().lower() if isinstance(reasoning_effort, str) and reasoning_effort.strip() else None
        clean_confirm = confirm.strip() if isinstance(confirm, str) and confirm.strip() and len(confirm.strip()) <= 512 else None
        clean_vis_action = visibility_action.strip().lower() if isinstance(visibility_action, str) and visibility_action.strip() else None
        clean_vis_prov = visibility_provider.strip() if isinstance(visibility_provider, str) and visibility_provider.strip() else None
        clean_vis_model = visibility_model.strip() if isinstance(visibility_model, str) and visibility_model.strip() else None
        if clean_vis_action is not None and (
            clean_vis_action not in ('add', 'remove')
            or not clean_vis_prov
            or '::' in clean_vis_prov
            or len(clean_vis_prov) > 80
            or _has_unsafe_vis_chars(clean_vis_prov)
            or not clean_vis_model
            or '::' in clean_vis_model
            or len(clean_vis_model) > 200
            or _has_unsafe_vis_chars(clean_vis_model)
        ):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if clean_model is None and clean_effort is None and clean_vis_action is None:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if clean_vis_action == 'remove' and (clean_model is not None or clean_effort is not None):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if clean_effort is not None and clean_effort not in _VALID_REASONING_EFFORTS:
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            extra: dict[str, Any] = {}
            vis_providers: list[dict[str, Any]] = []
            resolved_provider = clean_provider
            if clean_vis_action is not None or clean_model is not None:
                opts = await self._get_model_options(entry, session_id)
                vis_providers = opts.get('providers', [])
                needs_refresh = False
                if clean_vis_action == 'add' and not any(
                    p['slug'] == clean_vis_prov and clean_vis_model in p.get('models', [])
                    for p in vis_providers
                ):
                    needs_refresh = True
                if clean_model is not None and not any(
                    (not clean_provider or p['slug'] == clean_provider) and clean_model in p.get('models', [])
                    for p in vis_providers
                ):
                    needs_refresh = True
                if needs_refresh:
                    opts = await self._get_model_options(entry, session_id, force_refresh=True)
                    vis_providers = opts.get('providers', [])
                if clean_vis_action == 'add' and not any(
                    p['slug'] == clean_vis_prov and clean_vis_model in p.get('models', [])
                    for p in vis_providers
                ):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                if clean_model is not None:
                    matched = False
                    for prov in vis_providers:
                        if clean_provider and prov['slug'] != clean_provider:
                            continue
                        if clean_model in prov.get('models', []):
                            resolved_provider = prov['slug']
                            matched = True
                            break
                    if not matched or not resolved_provider:
                        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            if clean_vis_action is not None and clean_model is None and clean_effort is None:
                # Confirm target session exists on this profile before persisting preferences.
                raw_info = await self._ws_rpc('session.info', {'profile': entry.name, 'session_id': session_id}, timeout=10.0)
                if not isinstance(raw_info, dict):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
                authorize()
            if clean_model is not None:
                payload: dict[str, Any] = {'model': clean_model, 'provider': resolved_provider}
                if clean_effort is not None and clean_effort != 'reset':
                    payload['reasoning'] = clean_effort
                if clean_confirm is not None:
                    payload['confirm'] = clean_confirm
                try:
                    mut_res = self._validate_mutate_result(
                        await self._mutate_with_retry(entry, session_id, 'model', payload, authorize=authorize),
                        allow_statuses=('confirmation_required', 'deferred'),
                    )
                except _RpcError as exc:
                    if clean_effort is None or clean_effort == 'reset' or not _is_effort_refusal(exc):
                        raise
                    mut_res = None
                    for cand in _effort_fallback_candidates(clean_effort):
                        authorize()
                        fb_payload = {**payload, 'reasoning': cand}
                        try:
                            mut_res = self._validate_mutate_result(
                                await self._mutate_with_retry(entry, session_id, 'model', fb_payload, authorize=authorize),
                                allow_statuses=('confirmation_required', 'deferred'),
                            )
                        except _RpcError as fb_exc:
                            if _is_effort_refusal(fb_exc):
                                continue
                            raise
                        extra['requested_reasoning_effort'] = clean_effort
                        extra['applied_reasoning_effort'] = cand
                        extra['effort_clamped'] = True
                        break
                    if mut_res is None:
                        raise
                if mut_res.get('status') == 'confirmation_required':
                    authorize()
                    current_ctrl = await self.controls_local_profile(profile_ref, session_id, authorize=authorize)
                    return {
                        **current_ctrl,
                        'confirm_required': True,
                        'confirm_token': str(mut_res.get('confirm') or ''),
                        'confirm_message': str(mut_res.get('confirm_message') or ''),
                        'pending_model': str(mut_res.get('target_model') or clean_model),
                        'pending_provider': str(mut_res.get('target_provider') or resolved_provider),
                    }
                if mut_res.get('status') == 'deferred':
                    extra['deferred'] = True
                if clean_effort == 'reset':
                    self._validate_mutate_result(
                        await self._mutate_with_retry(entry, session_id, 'reasoning', {'effort': None}, authorize=authorize),
                        allow_statuses=('deferred',),
                    )
                self._model_options_cache.pop((entry.name, session_id), None)
                self._model_options_cache.pop((entry.name, ''), None)
            elif clean_effort is not None:
                effort_val = None if clean_effort == 'reset' else clean_effort
                try:
                    mut_res = self._validate_mutate_result(
                        await self._mutate_with_retry(entry, session_id, 'reasoning', {'effort': effort_val}, authorize=authorize),
                        allow_statuses=('deferred',),
                    )
                    if mut_res.get('status') == 'deferred':
                        extra['deferred'] = True
                except _RpcError as exc:
                    if effort_val is None or not _is_effort_refusal(exc):
                        raise
                    applied_cand: str | None = None
                    for cand in _effort_fallback_candidates(effort_val):
                        authorize()
                        try:
                            fb_res = self._validate_mutate_result(
                                await self._mutate_with_retry(entry, session_id, 'reasoning', {'effort': cand}, authorize=authorize),
                                allow_statuses=('deferred',),
                            )
                        except _RpcError as fb_exc:
                            if _is_effort_refusal(fb_exc):
                                continue
                            raise
                        applied_cand = cand
                        extra['requested_reasoning_effort'] = effort_val
                        extra['applied_reasoning_effort'] = cand
                        extra['effort_clamped'] = True
                        if fb_res.get('status') == 'deferred':
                            extra['deferred'] = True
                        break
                    if applied_cand is None:
                        raise
            if clean_vis_action is not None:
                authorize()
                if clean_model is not None or clean_effort is not None:
                    try:
                        await asyncio.to_thread(
                            self._write_desktop_visible_model,
                            clean_vis_action,
                            clean_vis_prov,
                            clean_vis_model,
                            vis_providers,
                            authorize=authorize,
                        )
                    except lp.LocalProfilesError as exc:
                        if exc.code in (
                            'LOCAL_PROFILES_GRANT_REQUIRED',
                            'LOCAL_PROFILES_GRANT_CHANGED',
                            'LOCAL_PROFILES_CHANNEL_CHANGED',
                        ):
                            raise
                        extra['visibility_sync_error'] = True
                    except (BackendUnavailable, OSError):
                        extra['visibility_sync_error'] = True
                else:
                    await asyncio.to_thread(
                        self._write_desktop_visible_model,
                        clean_vis_action,
                        clean_vis_prov,
                        clean_vis_model,
                        vis_providers,
                        authorize=authorize,
                    )
            authorize()
            updated = await self.controls_local_profile(profile_ref, session_id, authorize=authorize)
            return {**updated, **extra}
        except lp.LocalProfilesError:
            raise
        except _RpcError as exc:
            if _is_rpc_refusal(exc):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from None
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        except (BackendUnavailable, TimeoutError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def steer_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        text: str,
        execution_generation: int | None,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if (
            not lp.valid_ref(profile_ref)
            or not lp.literal(session_id)
            or not isinstance(text, str)
            or not text.strip()
            or len(text.encode('utf-8')) > 16384
        ):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if execution_generation is not None and (type(execution_generation) is not int or execution_generation < 0):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            live = await self._ensure_session_attached(entry, session_id)
            egen = execution_generation if execution_generation is not None else (live.execution_generation or 0)
            authorize()
            raw = await self._ws_rpc(
                'session.steer',
                {
                    'profile': entry.name,
                    'session_id': session_id,
                    'text': text.strip(),
                    'execution_generation': egen,
                },
            )
            authorize()
            if (
                not isinstance(raw, dict)
                or not isinstance(raw.get('status'), str)
                or not raw['status'].strip()
                or (raw.get('ok') is not None and type(raw.get('ok')) is not bool)
                or (raw.get('accepted') is not None and type(raw.get('accepted')) is not bool)
                or raw.get('ok') is False
                or raw.get('accepted') is False
            ):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            status = raw['status'].strip()
            if 'delivered' in raw:
                if type(raw['delivered']) is not bool:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
                delivered = raw['delivered']
            else:
                delivered = status in ('queued', 'redirected')
            return {
                'status': status,
                'delivered': delivered,
                'execution_generation': raw.get('execution_generation', egen),
                'session_id': session_id,
                'profile_ref': profile_ref,
            }
        except _RpcError as exc:
            if _is_rpc_refusal(exc):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from None
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        except (BackendUnavailable, TimeoutError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def compact_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if not lp.valid_ref(profile_ref) or not lp.literal(session_id):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            mut_res = self._validate_mutate_result(
                await self._mutate_with_retry(entry, session_id, 'compress', {}, authorize=authorize),
                allow_statuses=('deferred',),
            )
            authorize()
            is_deferred = isinstance(mut_res, dict) and mut_res.get('status') == 'deferred'
            controls = await self.controls_local_profile(profile_ref, session_id, authorize=authorize)
            return {
                'compacted': not is_deferred,
                'deferred': is_deferred,
                'status': 'deferred' if is_deferred else 'completed',
                **controls,
            }
        except lp.LocalProfilesError:
            raise
        except _RpcError as exc:
            if _is_rpc_refusal(exc):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from None
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        except (BackendUnavailable, TimeoutError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def interrupt_local_profile(
        self,
        profile_ref: str,
        session_id: str,
        execution_generation: int,
        *,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        params = {'session_id': session_id, 'execution_generation': execution_generation}
        if not lp.valid_ref(profile_ref) or not lp.valid_addressed_write_params(lp.INTERRUPT, params):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        if not self._allow_mutations:
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            raw = await self._ws_rpc('session.interrupt', {'profile': entry.name, **params})
            authorize()
            if (
                not isinstance(raw, dict)
                or (raw.get('ok') is not None and type(raw.get('ok')) is not bool)
                or raw.get('ok') is False
            ):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            # Validate canonical session handle identity fields whenever present BEFORE any legacy ok=True shortcut.
            if 'ref' in raw and raw.get('ref') is not None:
                raw_ref = raw.get('ref')
                if not isinstance(raw_ref, dict) or raw_ref.get('session_id') != session_id:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
                ref_pid = raw_ref.get('profile_id')
                if ref_pid is not None:
                    if not isinstance(ref_pid, str) or not ref_pid.strip():
                        raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
                    try:
                        ref_pid_norm = os.path.normcase(canonical_hermes_home(ref_pid))
                        entry_pid_norm = os.path.normcase(canonical_hermes_home(entry.profile_id))
                    except ValueError as exc:
                        raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from exc
                    if ref_pid_norm not in (entry_pid_norm, os.path.normcase(entry.home)):
                        raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if (
                'instance_id' in raw
                and raw.get('instance_id') is not None
                and (not isinstance(raw['instance_id'], str) or raw['instance_id'] != self._instance_id)
            ):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if (
                'authority_epoch' in raw
                and raw.get('authority_epoch') is not None
                and (type(raw['authority_epoch']) is not int or raw['authority_epoch'] != self._authority_epoch)
            ):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            raw_gen = raw.get('execution_generation')
            if 'execution_generation' in raw and raw_gen is not None and (type(raw_gen) is not int or raw_gen < 0):
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if 'interrupted' in raw:
                if type(raw['interrupted']) is not bool:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
                stopped = raw['interrupted']
            elif 'stopped' in raw:
                if type(raw['stopped']) is not bool:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
                stopped = raw['stopped']
            elif isinstance(raw.get('execution_state'), str) and raw.get('execution_state').strip() and (
                isinstance(raw.get('ref'), dict) or type(raw_gen) is int
            ):
                # Hermes 1.0 CanonicalSessionHandle response (checked BEFORE legacy ok=True shortcut)
                raw_state = raw['execution_state'].strip().lower()
                if raw_state in ('idle', 'terminal', 'stopped', 'interrupted', 'cancelled'):
                    stopped = True
                elif raw_state in ('running', 'stopping', 'cancelling', 'busy'):
                    stopped = False
                else:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            elif raw.get('ok') is True:
                stopped = True
            else:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            if stopped:
                live = self._live_sessions.get((entry.name, session_id))
                if live is not None and live.execution_generation is not None and live.execution_generation > execution_generation:
                    stopped = False
                elif raw_gen is None:
                    # Legacy replies do not identify the interrupted turn.
                    live = await self._ensure_session_attached(entry, session_id, force_refresh=True)
                    raw_gen = live.execution_generation
                if raw_gen != execution_generation:
                    stopped = False
                elif stopped and live is not None:
                    live.execution_generation = execution_generation
                    live.finish_turn()
            return {
                'stopped': stopped,
                'session_id': session_id,
                'profile_ref': profile_ref,
                'interrupted': raw.get('interrupted'),
            }
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def _native_http_any(
        self,
        profile_id: str,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        if not self._api_origin:
            raise BackendUnavailable('stock Hermes origin unavailable')
        url = self._api_origin + path
        client = self._get_http_client()
        for attempt in range(2):
            ticket = await self._mint_native_http_ticket(profile_id, force_refresh=attempt > 0)
            headers = {'X-Hermes-Gateway-Ticket': ticket}
            try:
                resp = await client.request(method, url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                raise BackendUnavailable('stock Hermes HTTP unavailable') from exc
            if resp.status_code in (401, 403) and attempt == 0:
                self._http_tickets.pop(profile_id, None)
                continue
            if resp.status_code >= 400:
                raise BackendUnavailable(f'stock Hermes HTTP {resp.status_code}')
            try:
                return resp.json()
            except ValueError as exc:
                raise BackendUnavailable('stock Hermes invalid JSON') from exc
        raise BackendUnavailable('stock Hermes HTTP authorization failed')

    async def skills_local_profile(
        self,
        profile_ref: str,
        *,
        session_id: str | None = None,
        authorize: Callable[[], None],
    ) -> dict[str, Any]:
        if not lp.valid_ref(profile_ref):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        if session_id is not None and not lp.literal(session_id):
            raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
        authorize()
        try:
            await self.ensure_connected()
            authorize()
            entry = self._resolve_profile(profile_ref)
            cache_key = (entry.name, session_id or '')
            now = time.monotonic()
            cached = self._skills_cache.get(cache_key)
            if cached is not None and cached[0] > now:
                return {'profile_ref': profile_ref, 'skills': list(cached[1]), 'count': len(cached[1])}

            items: list[dict[str, Any]] = []
            catalog_available = False
            try:
                rpc_params: dict[str, Any] = {'profile': entry.name}
                if session_id:
                    rpc_params['session_id'] = session_id
                raw = await self._ws_rpc('commands.catalog', rpc_params, timeout=10.0)
                if isinstance(raw, dict):
                    desc_by_cmd: dict[str, str] = {}
                    for pair in raw.get('pairs') or []:
                        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                            k = str(pair[0] or '').strip()
                            v = str(pair[1] or '').strip()
                            if k:
                                desc_by_cmd[k] = v
                    raw_skills = raw.get('skills')
                    if isinstance(raw_skills, dict):
                        catalog_available = True
                        for raw_cmd, meta in raw_skills.items():
                            cmd = str(raw_cmd or '').strip()
                            if not cmd:
                                continue
                            if not cmd.startswith('/'):
                                cmd = '/' + cmd
                            name = cmd.lstrip('/')
                            if not name:
                                continue
                            meta_d = meta if isinstance(meta, dict) else {}
                            usage_raw = meta_d.get('usage', 0)
                            usage = int(usage_raw) if isinstance(usage_raw, int) and not isinstance(usage_raw, bool) else 0
                            origin = str(meta_d.get('origin') or '').strip()[:32]
                            items.append({
                                'command': cmd[:96],
                                'name': name[:95],
                                'description': desc_by_cmd.get(cmd, '')[:200],
                                'origin': origin,
                                'usage': max(0, usage),
                            })
                        items.sort(key=lambda it: (-it['usage'], it['name'].lower()))
            except (BackendUnavailable, TimeoutError, _RpcError, ValueError):
                items = []

            if not items:
                with contextlib.suppress(Exception):
                    raw_rest = await self._native_http_any(
                        entry.profile_id,
                        'GET',
                        '/api/skills',
                        params={'profile': entry.name},
                    )
                    rows = raw_rest if isinstance(raw_rest, list) else (
                        raw_rest.get('skills') if isinstance(raw_rest, dict) else None
                    )
                    if isinstance(rows, list):
                        catalog_available = True
                        for row in rows:
                            if not isinstance(row, dict) or row.get('enabled') is False:
                                continue
                            name = str(row.get('name') or '').strip().lstrip('/')
                            if not name:
                                continue
                            desc = str(row.get('description') or '').strip()
                            origin = str(row.get('provenance') or row.get('source') or '').strip()[:32]
                            items.append({
                                'command': f'/{name}'[:96],
                                'name': name[:95],
                                'description': desc[:200],
                                'origin': origin,
                                'usage': 0,
                            })
                        items.sort(key=lambda it: it['name'].lower())

            if not catalog_available:
                raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE')
            items = items[:250]
            authorize()
            self._skills_cache[cache_key] = (now + _SKILLS_CACHE_TTL_S, items)
            if len(self._skills_cache) > 128:
                self._skills_cache.pop(next(iter(self._skills_cache)), None)
            return {'profile_ref': profile_ref, 'skills': items, 'count': len(items)}
        except (BackendUnavailable, TimeoutError, _RpcError):
            raise lp.LocalProfilesError('LOCAL_PROFILES_TRANSPORT_UNAVAILABLE') from None
        finally:
            authorize()

    async def close(self) -> None:
        self._closed = True
        reads = list(self._project_reads.values())
        for task in reads:
            task.cancel()
        if reads:
            await asyncio.gather(*reads, return_exceptions=True)
        await self._drop_ws()
        if self._http_client is not None and not self._http_client.is_closed:
            with contextlib.suppress(Exception):
                await self._http_client.aclose()
        self._http_client = None
