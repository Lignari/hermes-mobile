"""Opt-in local Windows Event; no network authority or force-stop fallback.

Descriptor schema 1 is public, not a credential. The existing protected bridge
application directory and exact process ownership remain the trust boundary.
"""
import ctypes
import json
import os
import re
import threading
import uuid
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path

from .exports import _guard, _locked_dirs, _open_regular

PIN_KEYS = {'instance_id', 'profile_id', 'authority_epoch'}
KEYS = {'schema_version', 'pid', 'creation_filetime', 'event_name',
        'approved_runtime', 'profile', 'push_configured'}


def runtime(value):
    if (not isinstance(value, dict) or set(value) != PIN_KEYS
            or any(type(value[k]) is not str or not value[k] for k in ('instance_id', 'profile_id'))
            or type(value['authority_epoch']) is not int or value['authority_epoch'] < 0):
        raise ValueError('literal runtime required')
    return (value['instance_id'], value['profile_id'], value['authority_epoch'])


def kernel32():
    if os.name != 'nt':
        raise ValueError('Windows lifecycle capability required')
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateEventW': ([wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        'OpenEventW': ([wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        'OpenProcess': ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        'GetCurrentProcess': ([], wintypes.HANDLE),
        'GetProcessTimes': ([wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4, wintypes.BOOL),
        'WaitForSingleObject': ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        'SetEvent': ([wintypes.HANDLE], wintypes.BOOL),
        'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
        'CreateFileW': ([wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE], wintypes.HANDLE),
        'ReOpenFile': ([wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
        'GetFileInformationByHandle': ([wintypes.HANDLE, wintypes.LPVOID], wintypes.BOOL),
        'SetFileInformationByHandle': ([wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD], wintypes.BOOL),
        'GetExitCodeProcess': ([wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        'QueryFullProcessImageNameW': ([wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        getattr(k, name).argtypes = args
        getattr(k, name).restype = result
    return k


def creation_filetime(k, handle):
    times = [wintypes.FILETIME() for _ in range(4)]
    if not k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        raise ValueError('process creation time unavailable')
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def control_path(path, data_dir):
    path, root = Path(path), Path(data_dir).absolute()
    if (not path.is_absolute() or '..' in path.parts or path.parent != root
            or path.suffix != '.json' or ':' in path.name):
        raise ValueError('descriptor must be a direct application JSON file')
    _guard(root)
    if path.exists() or path.is_symlink():
        _guard(path)
    return path


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate descriptor field')
        result[key] = value
    return result


def read_json(path):
    with _open_regular(Path(path).absolute()) as (stream, info):
        if info.st_size > 8192:
            raise ValueError('public file too large')
        return json.loads(stream.read(8193), object_pairs_hook=_pairs)


def read_descriptor(path, data_dir):
    path = control_path(path, data_dir)
    value = read_json(path)
    if (not isinstance(value, dict) or set(value) != KEYS
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or type(value['pid']) is not int or value['pid'] <= 0
            or type(value['creation_filetime']) is not int or value['creation_filetime'] <= 0
            or type(value['event_name']) is not str
            or re.fullmatch(r'Local\\HermesMobileBridge-[0-9a-f]{32}', value['event_name']) is None
            or value['profile'] != 'default' or type(value['push_configured']) is not bool):
        raise ValueError('invalid lifecycle descriptor')
    runtime(value['approved_runtime'])
    return value


@contextmanager
def _lifecycle_dirs(path, k):
    """Short strict pin for the immediate publication/cleanup namespace only.

    Long-lived ancestor pins use _locked_dirs (share-write). Acquire this
    OPEN_REPARSE_POINT handle before checking the namespace or opening a child;
    a pre-existing directory writer conflicts, and an existing junction is
    rejected by _guard without opening its descriptor alias.
    """
    handle = k.CreateFileW(str(path), 0x81, 1, None, 3, 0x02200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _guard(path)
        yield
    finally:
        k.CloseHandle(handle)


class Lifecycle:
    def __init__(self, server, path, data_dir, approved_runtime, profile, push_configured):
        runtime(approved_runtime)
        if profile != 'default' or type(push_configured) is not bool:
            raise ValueError('invalid lifecycle binding')
        self.server, self.path = server, control_path(path, data_dir)
        self.k = kernel32()
        self.event = None
        self.stack = ExitStack()
        self.stop = threading.Event()
        self.observed = threading.Event()
        self.thread = None
        self.watch_error = None
        self.cleanup_error = None
        self._cleanup_error_reported = False
        self._lifecycle_lock = threading.RLock()
        self._entered = False
        self._terminal = False
        self._deferred_cleanup = False
        self._resources_closed = False
        self.value = dict(schema_version=1, pid=os.getpid(),
                          creation_filetime=creation_filetime(self.k, self.k.GetCurrentProcess()),
                          event_name='Local\\HermesMobileBridge-' + uuid.uuid4().hex,
                          approved_runtime=dict(approved_runtime), profile=profile,
                          push_configured=push_configured)
        self.published = False
        self.descriptor = None
        self.cleanup_status = 'not_published'

    def _file_identity(self, handle):
        class Info(ctypes.Structure):
            _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
                        ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
                        ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD),
                        ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
                        ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]
        info = Info()
        if not self.k.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & (0x400 | 0x10) or info.links != 1:
            raise ValueError('owned descriptor is not a single-link regular file')
        return info.volume, info.index_high, info.index_low

    def _delete_handle(self, handle):
        self._file_identity(handle)
        delete = wintypes.BOOLEAN(True)
        if not self.k.SetFileInformationByHandle(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)):
            raise ctypes.WinError(ctypes.get_last_error())

    def _create_descriptor(self, path, flags):
        import msvcrt
        # CREATE_NEW retains open('x') exclusivity; deny writers/deleters until
        # publication finishes. DELETE permits owned partial-write rollback.
        handle = self.k.CreateFileW(path, 0x40010080, 1, None, 1, 0x00200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # A live attribute-only handle prevents file-ID reuse without
            # conflicting with existing guarded readers' FILE_SHARE_READ.
            self.descriptor = self.k.ReOpenFile(handle, 0x80, 7, 0)
            if self.descriptor == wintypes.HANDLE(-1).value:
                self.descriptor = None
                raise ctypes.WinError(ctypes.get_last_error())
            self.identity = self._file_identity(self.descriptor)
            fd = msvcrt.open_osfhandle(handle, flags)
        except BaseException:
            self.cleanup_status = 'refused'
            try:
                # CREATE_NEW succeeded and this handle still denies foreign
                # writers/renames, even when the long-lived pin could not open.
                self._delete_handle(handle)
            finally:
                self.k.CloseHandle(handle)
            if self.descriptor is not None:
                self.k.CloseHandle(self.descriptor)
                self.descriptor = None
            self.cleanup_status = 'deleted_owned_publication'
            raise
        self.published = True
        self.cleanup_status = 'published'
        self._writer_handle = handle
        return fd

    def _cleanup_descriptor(self):
        if not self.published:
            return
        self.cleanup_status = 'refused'
        if self.descriptor is None:
            raise ValueError('descriptor ownership handle unavailable')
        # Directory pins are still held. Lock the candidate against writes and
        # namespace replacement BEFORE checking identity and disposing by handle.
        _guard(self.path)
        handle = self.k.CreateFileW(str(self.path), 0x80010080, 1, None, 3, 0x00200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if self._file_identity(handle) != self.identity:
                raise ValueError('owned descriptor identity changed')
            import msvcrt
            # Read through this same locked candidate, not through its path.
            read_handle = self.k.ReOpenFile(handle, 0x80000000, 7, 0)
            if read_handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                fd = msvcrt.open_osfhandle(read_handle, os.O_RDONLY | os.O_BINARY)
            except BaseException:
                self.k.CloseHandle(read_handle)
                raise
            with os.fdopen(fd, 'rb') as stream:
                if stream.read(len(self.payload) + 1) != self.payload:
                    raise ValueError('owned descriptor bytes changed')
            self._delete_handle(handle)
        finally:
            self.k.CloseHandle(handle)
        self.k.CloseHandle(self.descriptor)
        self.descriptor = None
        self.published = False
        self.cleanup_status = 'deleted_owned_publication'

    def __enter__(self):
        with self._lifecycle_lock:
            if self._entered or self._terminal:
                raise ValueError('lifecycle is one-shot')
            self._entered = True
            return self._start()

    def _start(self):
        publication = ExitStack()
        try:
            self.stack.enter_context(_locked_dirs(self.path.parent))
            publication.enter_context(_lifecycle_dirs(self.path.parent, self.k))
            self.event = self.k.CreateEventW(None, True, False, self.value['event_name'])
            if not self.event or ctypes.get_last_error() == 183:
                raise ValueError('exclusive lifecycle event unavailable')
            # Exclusive publication: never adopt, overwrite or delete a stale file.
            self.payload = json.dumps(self.value).encode('utf-8')
            with open(self.path, 'xb', buffering=0, opener=self._create_descriptor) as stream:
                try:
                    view = memoryview(self.payload)
                    while view:
                        written = stream.write(view)
                        if not written:
                            raise OSError('descriptor write made no progress')
                        view = view[written:]
                    os.fsync(stream.fileno())
                except BaseException:
                    # This CREATE_NEW handle still denies all foreign writes and
                    # renames; even a partial publication is provably ours.
                    self.cleanup_status = 'refused'
                    self._delete_handle(self._writer_handle)
                    self.published = False
                    self.cleanup_status = 'deleted_owned_publication'
                    raise
                finally:
                    self._writer_handle = None
            self.thread = threading.Thread(target=self._wait, name='bridge-lifecycle')
            self.thread.start()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise
        finally:
            # Includes partial-publication rollback, pin close and absence
            # readback on startup failure; no strict pin survives normal LIVE.
            publication.close()

    def _wait(self):
        try:
            while not self.stop.is_set():
                try:
                    result = self.k.WaitForSingleObject(self.event, 100)
                except Exception as exc:
                    self.watch_error = exc
                    result = 0xffffffff
                # A returned signal/error does not authorize an action after
                # stop. Serialize that decision with terminal shutdown.
                with self._lifecycle_lock:
                    if self.stop.is_set():
                        return
                    if result != 258:
                        self.server.should_exit = True
                        self.observed.set()
                        return
        finally:
            with self._lifecycle_lock:
                if self._deferred_cleanup:
                    try:
                        self._close_resources()
                    except BaseException as exc:
                        # No caller remains to receive a deferred refusal.
                        # Keep it explicit; never emit a thread-only warning or
                        # claim successful descriptor cleanup.
                        self.cleanup_error = exc

    def __exit__(self, *_):
        with self._lifecycle_lock:
            self._terminal = True
            self.stop.set()
            # Arm the worker handoff BEFORE joining: otherwise it can pass its
            # final lock just before a timed-out caller requests deferred close.
            self._deferred_cleanup = True
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join(2)
        with self._lifecycle_lock:
            if self.thread is not None and self.thread.is_alive():
                # The worker may still be in a native wait: neither its event
                # nor either pin may close in this caller.
                self.cleanup_status = 'refused'
                raise ValueError('lifecycle watcher has not stopped')
            if self.cleanup_error is not None and not self._cleanup_error_reported:
                self._cleanup_error_reported = True
                raise self.cleanup_error
            self._close_resources()

    def _close_resources(self):
        # Called only under _lifecycle_lock, by the joined caller or by the
        # deferred worker after its FINAL native wait. A stale worker cannot
        # close resources belonging to a later start: lifecycle is one-shot.
        if self._resources_closed:
            if self.published:
                raise ValueError('descriptor ownership handle unavailable')
            return
        critical = ExitStack()
        try:
            try:
                if self.published or self.cleanup_status == 'deleted_owned_publication':
                    if self.published:
                        self.cleanup_status = 'refused'
                    critical.enter_context(_lifecycle_dirs(self.path.parent, self.k))
                self._cleanup_descriptor()
            finally:
                try:
                    if self.descriptor is not None:
                        self.k.CloseHandle(self.descriptor)
                        self.descriptor = None
                    if self.event:
                        self.k.CloseHandle(self.event)
                        self.event = None
                    if self.cleanup_status == 'deleted_owned_publication':
                        self.cleanup_status = 'refused'
                        # Classic disposition may remain delete-pending while a
                        # foreign SHARE_DELETE reader lives. Absence, not a success
                        # return from SetFileInformationByHandle, completes cleanup.
                        try:
                            self.path.lstat()
                        except FileNotFoundError:
                            self.cleanup_status = 'deleted_owned_publication'
                        else:
                            raise ValueError('descriptor deletion completion not confirmed')
                finally:
                    try:
                        # Keep strict protection through the final ownership
                        # pin close and deletion-completion namespace readback.
                        critical.close()
                    finally:
                        self.stack.close()
        finally:
            self._resources_closed = True


def request_stop(path, data_dir, pin, candidate, verify, *, timeout=8):
    """Signal only after exact caller ownership AND held-HANDLE reinspection.

    verify(handle, kernel) must recheck exact argv, image and candidate identity.
    No PROCESS_TERMINATE access is acquired, even on timeout or failure.
    """
    runtime(pin)
    k = kernel32()
    handle = k.OpenProcess(0x100000 | 0x1000, False, candidate['pid'])
    if not handle:
        raise ValueError('owned process handle unavailable')
    event = None
    try:
        verify(handle, k)
        with _locked_dirs(control_path(path, data_dir).parent):
            value = read_descriptor(path, data_dir)
            if (value['pid'] != candidate['pid']
                    or value['creation_filetime'] != creation_filetime(k, handle)
                    or runtime(value['approved_runtime']) != runtime(pin)
                    or k.WaitForSingleObject(handle, 0) != 258):
                raise ValueError('lifecycle process/runtime binding changed')
            event = k.OpenEventW(0x2, False, value['event_name'])
            if not event:
                raise ValueError('lifecycle capability unavailable')
            verify(handle, k)
            if creation_filetime(k, handle) != value['creation_filetime']:
                raise ValueError('lifecycle process identity changed')
            if not k.SetEvent(event):
                raise ValueError('lifecycle signal refused')
        if k.WaitForSingleObject(handle, int(timeout * 1000)) != 0:
            raise ValueError('graceful exit not confirmed; no force fallback')
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 0:
            raise ValueError('normal exit zero not confirmed')
    finally:
        if event:
            k.CloseHandle(event)
        k.CloseHandle(handle)
