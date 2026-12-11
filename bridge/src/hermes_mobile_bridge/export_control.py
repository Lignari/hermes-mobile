"""Wyłącznie lokalna, jawna publikacja operatora; bez HTTP i tokenów telefonu."""
import asyncio
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from . import exports
from .secrets import protect

MAX_JSON = 8192
TIMEOUT = 3.0  # Per-frame deadline; handshake uses multiple short frames.
AUTHORITY_TIMEOUT = 15.0  # Fresh native capability -> sessions -> capability.
OPERATION_TIMEOUT = 60.0  # Cooperative operation budget, not hard disk-I/O preemption.
KEYS = {'op', 'basename', 'device', 'session', 'expected_sha256', 'explicitconfirmation'}


class ControlError(ValueError):
    def __init__(self):
        super().__init__('authority_unavailable')


def control_root(root, profile):
    root = Path(root).absolute()
    if (profile != 'default' or root.name != 'ExportService' or '..' in root.parts
            or not root.is_relative_to(exports.PROJECT_ROOT.absolute())
            or root == exports.PROJECT_ROOT.absolute()
            or root.is_relative_to(exports.SOURCE_ROOT.absolute())):
        raise ControlError()
    exports._guard(root if root.exists() else root.parent)
    return root


def pipe_name(root, profile):
    canonical = os.path.normcase(str(control_root(root, profile).resolve()))
    return r'\\.\pipe\HermesMobileExports-' + hashlib.sha256((canonical + '\0' + profile).encode()).hexdigest()


def _current_user_sid() -> str:
    """Resolve current process TokenUser SID via Win32 API (never spawns whoami via PATH)."""
    import ctypes.wintypes as wt

    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    TOKEN_QUERY = 0x0008
    TokenUser = 1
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
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise ControlError()
    try:
        needed = wt.DWORD(0)
        advapi.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise ControlError()
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, TokenUser, buf, needed.value, ctypes.byref(needed)):
            raise ControlError()
        sid_ptr = ctypes.c_void_p.from_buffer(buf)
        str_sid = ctypes.c_wchar_p()
        if not advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
            raise ControlError()
        try:
            sid = str_sid.value or ''
        finally:
            kernel.LocalFree(str_sid)
    finally:
        kernel.CloseHandle(token)
    if not sid.startswith('S-1-'):
        raise ControlError()
    return sid


def _private(root):
    # Only this new application directory: never modify native ACLs.
    sid = _current_user_sid()
    descriptor = ctypes.c_void_p()
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    if not convert('D:P(A;OICI;FA;;;' + sid + ')', 1, ctypes.byref(descriptor), None):
        raise ControlError()
    try:
        setter = advapi.SetFileSecurityW
        setter.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
        if not setter(str(root), 0x80000004, descriptor):
            raise ControlError()
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)


def _key(root, create=False):
    path = root / 'ipc.dpapi'
    if create and not path.exists():
        with path.open('xb') as stream:
            stream.write(protect(secrets.token_bytes(32)))
            stream.flush()
            os.fsync(stream.fileno())
    with exports._open_regular(path) as (stream, info):
        if info.st_size > 4096:
            raise ControlError()
        key = protect(stream.read(4097), decrypt=True)
    if len(key) != 32:
        raise ControlError()
    return key


def _decode(raw):
    if len(raw) > MAX_JSON:
        raise ControlError()
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ControlError()
            result[k] = v
        return result
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ControlError()
    return value


def _io(conn, operation, timeout=None):
    cancel = ctypes.WinDLL('kernel32', use_last_error=True).CancelIoEx
    cancel.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    timer = threading.Timer(TIMEOUT if timeout is None else timeout,
                            lambda: cancel(conn.fileno(), None))
    timer.start()
    try:
        return operation()
    finally:
        timer.cancel()
        timer.join()


def _receive(conn, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    if not conn.poll(timeout):
        raise ControlError()
    frame_start = time.monotonic()
    frame_deadline = min(deadline, frame_start + TIMEOUT)
    remaining = frame_deadline - frame_start
    if remaining <= 0:
        raise ControlError()
    raw = _io(conn, lambda: conn.recv_bytes(MAX_JSON), remaining)
    if time.monotonic() >= frame_deadline:
        raise ControlError()
    return raw


def _send(conn, data):
    if len(data) > MAX_JSON:
        raise ControlError()
    _io(conn, lambda: conn.send_bytes(data))


def _validate(payload):
    if (set(payload) != KEYS or payload['op'] != 'publish'
            or payload['explicitconfirmation'] is not True
            or any(not isinstance(payload[k], str) for k in KEYS - {'explicitconfirmation'})):
        raise ControlError()


def _mac(key, challenge, raw, label):
    return hmac.digest(key, label + challenge + raw, 'sha256')


def publish_local(root, profile, payload):
    """Synchronous LOCAL CLI; returns only a committed publication acknowledgement."""
    try:
        import _winapi
        from multiprocessing.connection import PipeConnection
        root = control_root(root, profile)
        _validate(payload)
        key = _key(root)
        address = pipe_name(root, profile)
        _winapi.WaitNamedPipe(address, int(TIMEOUT * 1000))
        handle = _winapi.CreateFile(address, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                   0, 0, _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, 0)
        _winapi.SetNamedPipeHandleState(handle, _winapi.PIPE_READMODE_MESSAGE, None, None)
        with PipeConnection(handle) as conn:
            challenge = _receive(conn)
            if len(challenge) != 32:
                raise ControlError()
            raw = json.dumps(payload, separators=(',', ':')).encode()
            if len(raw) + 32 > MAX_JSON:
                raise ControlError()
            _send(conn, _mac(key, challenge, raw, b'request') + raw)
            # Exactly one attempt: a lost acknowledgement is an uncertain result,
            # never permission to replay publication under a new connection.
            response = _receive(conn, OPERATION_TIMEOUT + TIMEOUT)
            if not hmac.compare_digest(response[:32], _mac(key, challenge, response[32:], b'response')):
                raise ControlError()
            value = _decode(response[32:])
            if set(value) != {'ok', 'reference'} or value['ok'] is not True:
                raise ControlError()
            _send(conn, b'done')
            return value['reference']
    except Exception:
        raise ControlError() from None


class LocalExportService:
    def __init__(self, backend, store, root):
        self.backend, self.store = backend, store
        self.profile = store.profile
        self.root = control_root(root, self.profile)
        self.pin = getattr(backend, '_expected_runtime', None)
        self.stopping = threading.Event()
        self.published = None
        self.thread = None
        self.handle = None
        self.state = 'new'
        self._startup_lock = threading.Lock()
        self._operation = threading.local()

    def approved_device(self, device, profile):
        if profile != self.profile or self.store.profile != self.profile:
            return False
        with self.store.lock:
            row = self.store.db.execute('SELECT id,profile,status FROM devices WHERE id=? AND profile=?', (device, profile)).fetchone()
        return row is not None and tuple(row) == (device, profile, 'approved')

    async def _authorize(self, device, session, profile):
        def current():
            return (not self.stopping.is_set() and self.store.profile == self.profile == profile
                    and self.pin and getattr(self.backend, '_expected_runtime', None) == self.pin)
        if not current() or not self.approved_device(device, profile):
            return False
        def valid(c):
            return (c.get('connected') is True and c.get('session_authority') is True
                    and c.get('profile') == profile
                    and tuple(c.get(k) for k in ('instance_id', 'profile_id', 'authority_epoch')) == self.pin)
        if not valid(await self.backend.capabilities()) or not current():
            return False
        sessions = await self.backend.list_sessions()
        if not current():
            return False
        return (valid(await self.backend.capabilities())
                and current()
                and self.approved_device(device, profile)
                and any(row.get('session_id') == session for row in sessions))

    def authorize(self, device, session, profile):
        # Never wait on the event-loop thread itself.
        if (self.state != 'running' or self.stopping.is_set() or
                threading.get_ident() == getattr(self, 'loop_thread', None)):
            return False
        remaining = getattr(self._operation, 'deadline', float('inf')) - time.monotonic()
        if remaining <= 0:
            raise exports.ExportError('authority_unavailable')
        future = asyncio.run_coroutine_threadsafe(self._authorize(device, session, profile), self.loop)
        try:
            return future.result(min(AUTHORITY_TIMEOUT, remaining)) is True
        except Exception:
            future.cancel()
            raise exports.ExportError('authority_unavailable') from None

    def _construct_published(self):
        # The executor owns this resource even if its awaiting task is cancelled.
        # Publish-or-dispose and stop's flag are one short, non-I/O critical section.
        value = exports.PublishedExports(self, self.root, authorize=self.authorize)
        with self._startup_lock:
            if not self.stopping.is_set():
                self.published = value
                return
        value.close()

    async def start(self):
        import _winapi
        if self.state != 'new' or self.thread is not None or self.stopping.is_set():
            raise ControlError()
        self.state = 'starting'
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        try:
            self.root.mkdir(exist_ok=True)
            exports._guard(self.root)
            with exports._locked_dirs(self.root):
                await asyncio.to_thread(_private, self.root)
                if self.stopping.is_set():
                    raise ControlError()
                self.key = await asyncio.to_thread(_key, self.root, True)
            if self.stopping.is_set():
                raise ControlError()
            await asyncio.to_thread(self._construct_published)
            if self.stopping.is_set():
                raise ControlError()
            # Create first instance synchronously with owner-only DACL before claiming readiness.
            sid = _current_user_sid()
            sec_desc = ctypes.c_void_p()
            advapi = ctypes.WinDLL('advapi32', use_last_error=True)
            convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
            convert.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
            if not convert(f'D:P(A;;GA;;;{sid})(A;;GA;;;SY)(A;;GA;;;BA)', 1, ctypes.byref(sec_desc), None):
                raise ControlError()
            try:
                class _SECURITY_ATTRIBUTES(ctypes.Structure):
                    _fields_ = [
                        ('nLength', ctypes.c_uint32),
                        ('lpSecurityDescriptor', ctypes.c_void_p),
                        ('bInheritHandle', ctypes.c_int),
                    ]
                sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), sec_desc.value, 0)
                self.handle = _winapi.CreateNamedPipe(
                    pipe_name(self.root, self.profile),
                    _winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE,
                    _winapi.PIPE_TYPE_MESSAGE | _winapi.PIPE_READMODE_MESSAGE | _winapi.PIPE_WAIT | 8,
                    1, MAX_JSON, MAX_JSON, 0, ctypes.addressof(sa),
                )
            finally:
                ctypes.windll.kernel32.LocalFree(sec_desc)
            if self.stopping.is_set():
                raise ControlError()
            self.thread = threading.Thread(target=self._serve, name='local-export-control', daemon=True)
            self.state = 'running'
            self.thread.start()
            if not self.thread.is_alive():
                raise ControlError()
        except BaseException as error:
            self.state = 'failed'
            self.stopping.set()
            await self.stop()
            if isinstance(error, asyncio.CancelledError):
                raise
            raise ControlError() from None

    def _serve(self):
        import _winapi
        from multiprocessing.connection import PipeConnection
        try:
            while not self.stopping.is_set():
                try:
                    ov = _winapi.ConnectNamedPipe(self.handle, overlapped=True)
                    while _winapi.WaitForMultipleObjects([ov.event], False, 100) == _winapi.WAIT_TIMEOUT:
                        if self.stopping.is_set():
                            ov.cancel()
                            with suppress(OSError):
                                ov.GetOverlappedResult(True)
                            return
                    ov.GetOverlappedResult(True)
                except OSError:
                    disconnect = ctypes.WinDLL('kernel32', use_last_error=True).DisconnectNamedPipe
                    disconnect.argtypes = [ctypes.c_void_p]
                    disconnect(self.handle)
                    continue
                # Duplicate ownership: connection closes duplicate, listener retains original.
                duplicate = _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), self.handle,
                    _winapi.GetCurrentProcess(), 0, False, _winapi.DUPLICATE_SAME_ACCESS)
                with PipeConnection(duplicate) as conn:
                    try:
                        challenge = secrets.token_bytes(32)
                        _send(conn, challenge)
                        wire = _receive(conn)
                        raw = wire[32:]
                        if not hmac.compare_digest(wire[:32], _mac(self.key, challenge, raw, b'request')):
                            raise ControlError()
                        payload = _decode(raw)
                        _validate(payload)
                        self._operation.deadline = time.monotonic() + OPERATION_TIMEOUT
                        # Mandatory instance authority already runs at all three
                        # fences. Do not run the identical callback twice.
                        ref = self.published.publish(payload['basename'], payload['device'], payload['session'], payload['expected_sha256'])
                        if time.monotonic() >= self._operation.deadline:
                            raise ControlError()
                        raw = json.dumps({'ok': True, 'reference': ref}, separators=(',', ':')).encode()
                        _send(conn, _mac(self.key, challenge, raw, b'response') + raw)
                        _receive(conn)  # Client consumed ACK before disconnect discards buffers.
                    except Exception:
                        pass  # No metadata, paths or detailed authentication oracle.
                    finally:
                        self._operation.__dict__.clear()
                disconnect = ctypes.WinDLL('kernel32', use_last_error=True).DisconnectNamedPipe
                disconnect.argtypes = [ctypes.c_void_p]
                disconnect(self.handle)
        finally:
            _winapi.CloseHandle(self.handle)
            self.handle = None
            if not self.stopping.is_set():
                self.state = 'failed'
                self.stopping.set()

    async def stop(self):
        with self._startup_lock:
            self.stopping.set()
        if self.state != 'failed':
            self.state = 'stopping'
        if self.thread is not None and self.thread.ident is not None:
            await asyncio.to_thread(self.thread.join, OPERATION_TIMEOUT + TIMEOUT * 3)
            if self.thread.is_alive():
                self.state = 'failed'
                raise ControlError()
        elif self.handle is not None:
            import _winapi
            _winapi.CloseHandle(self.handle)
            self.handle = None
        if self.published is not None:
            await asyncio.to_thread(self.published.close)
            self.published = None
        if self.state != 'failed':
            self.state = 'stopped'


def install_local_exports(app, backend, store, root):
    """Wrap existing lifespan; caller must offload all synchronous export reads."""
    previous = app.router.lifespan_context
    service = LocalExportService(backend, store, root)
    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            try:
                await service.start()
                application.state.published_exports = service.published
                yield
            finally:
                application.state.published_exports = None
                await service.stop()
    app.router.lifespan_context = lifespan
    return service
