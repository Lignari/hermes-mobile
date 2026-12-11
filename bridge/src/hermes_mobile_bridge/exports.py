"""Explicit local operator exports, NOT a native output reader or HTTP publisher."""
import hashlib
import math
import os
import re
import sqlite3
import stat
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from .secrets import protect

PROJECT_ROOT = Path(os.environ.get('HERMES_MOBILE_ROOT') or Path(__file__).resolve().parents[3])
SOURCE_ROOT = PROJECT_ROOT / 'Exports'
MAX_BYTES = 10 * 1024 * 1024
IDENTITY = re.compile(r'exp_[0-9a-f]{32}')
SESSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9 _.-]{0,119}')


class ExportError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(status)


def _guard(path):
    """Reject reparse points in every existing path component (including junctions)."""
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ExportError('unsafe_path')


@contextmanager
def _locked_dirs(path):
    """On production Windows pin every directory against rename/junction swaps."""
    handles = []
    if os.name != 'nt':
        raise ExportError('windows_required')
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    try:
        for directory in reversed((path, *path.parents)):
            # READ_ATTRIBUTES alone does not prevent directory renames on
            # Windows. FILE_LIST_DIRECTORY makes the deny-delete share binding.
            handle = create(str(directory), 0x81, 3, None, 3, 0x02200000, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ExportError('unsafe_path')
            handles.append(handle)
            _guard(directory)
        yield
    finally:
        for handle in reversed(handles):
            close(handle)


@contextmanager
def _open_regular(path):
    with _locked_dirs(path.parent), _open_regular_inner(path) as opened:
        yield opened


@contextmanager
def _open_regular_inner(path):
    _guard(path)
    if os.name == 'nt':
        import ctypes
        import msvcrt
        from ctypes import wintypes
        create = ctypes.WinDLL('kernel32', use_last_error=True).CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        # Deny concurrent writes/deletes, open the reparse point itself, never its target.
        handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ExportError('unsafe_path')
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
            raise
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ExportError('unsafe_path')
        _guard(path)
        if not os.path.samestat(before, path.stat()):
            raise ExportError('source_changed')
        yield stream, before
        after = os.fstat(stream.fileno())
        _guard(path)
        current = path.stat()
        if (not os.path.samestat(before, current) or after.st_nlink != 1
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ExportError('source_changed')


def _mime(name, data):
    suffix = Path(name).suffix.lower()
    signatures = {'.png': ('image/png', data.startswith(b'\x89PNG\r\n\x1a\n')),
        '.jpg': ('image/jpeg', data.startswith(b'\xff\xd8\xff')),
        '.jpeg': ('image/jpeg', data.startswith(b'\xff\xd8\xff')),
        '.pdf': ('application/pdf', data.startswith(b'%PDF-')),
        '.zip': ('application/zip', data.startswith((b'PK\x03\x04', b'PK\x05\x06'))),
        '.wav': ('audio/wav', data.startswith(b'RIFF') and data[8:12] == b'WAVE'),
        '.mp3': ('audio/mpeg', data.startswith(b'ID3') or (len(data)>1 and data[0] == 255 and data[1] & 0xe0 == 0xe0)),
        '.mp4': ('video/mp4', len(data)>12 and data[4:8] == b'ftyp'),
        '.webm': ('video/webm', data.startswith(b'\x1aE\xdf\xa3'))}
    if suffix == '.txt':
        if any(valid for _, valid in signatures.values()):
            raise ExportError('mime_mismatch')
        try:
            text = data.decode('utf-8')
        except UnicodeError:
            raise ExportError('mime_mismatch') from None
        if any(ord(c)<32 and c not in '\n\r\t' for c in text):
            raise ExportError('mime_mismatch')
        return 'text/plain'
    mime, valid = signatures.get(suffix, ('', False))
    if not valid:
        raise ExportError('mime_mismatch')
    return mime


@contextmanager
def _process_lock(root):
    """Kernel mutex shared by all local processes using this physical store.

    An abandoned mutex is acquired: durable pending records recover its work.
    The directory pins prevent a name change while this identity is in use.
    """
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    release = kernel.ReleaseMutex
    release.argtypes = [wintypes.HANDLE]
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    info = root.stat()
    key = f'{info.st_dev}:{info.st_ino}'.encode()
    name = 'Global\\HermesMobileExports-' + hashlib.sha256(key).hexdigest()
    handle = create(None, False, name)
    if not handle:
        raise ExportError('unavailable')
    acquired = False
    try:
        acquired = wait(handle, 30000) in (0, 0x80)
        if not acquired:
            raise ExportError('unavailable')
        yield
    finally:
        if acquired:
            release(handle)
        close(handle)


class PublishedExports:
    """store: profile + approved_device(device, profile), no token access.

    authorize(device, session, profile) must return literal True after CURRENT
    backend ownership lookup; used again on every list/read and before commit.
    """
    def __init__(self, store, root, source_root=None, *, authorize,
                 quota_bytes=100*1024*1024, quota_files=100, ttl_seconds=86400):
        self.store, self.authorize = store, authorize
        self._profile = store.profile
        self.closed = False
        self.source_root = Path(source_root or SOURCE_ROOT).absolute()
        self.root = Path(root).absolute()
        if ('..' in self.root.parts or not isinstance(self.profile, str)
                or not SESSION.fullmatch(self.profile) or '..' in self.profile):
            raise ExportError('invalid_profile_or_root')
        if self.source_root != SOURCE_ROOT.absolute():
            raise ExportError('unsafe_source_root')
        if not self.root.is_relative_to(PROJECT_ROOT.absolute()) or self.root == PROJECT_ROOT.absolute():
            raise ExportError('unsafe_store_root')
        if self.root == self.source_root or self.root.is_relative_to(self.source_root):
            raise ExportError('unsafe_store_root')
        if (type(quota_bytes) is not int or type(quota_files) is not int
                or not 0 < quota_bytes <= 2**63-1 or not 0 < quota_files <= 2**63-1
                or type(ttl_seconds) not in (int, float) or not 0 < ttl_seconds <= 2**31
                or not math.isfinite(ttl_seconds)):
            raise ExportError('invalid_limits')
        if not callable(authorize):
            raise ExportError('session_forbidden')
        self.quota_bytes, self.quota_files, self.ttl = quota_bytes, quota_files, ttl_seconds
        self.lock = threading.RLock()
        self._active = False
        self._pins = ExitStack()
        try:
            # Pin parent BEFORE mkdir, root BEFORE SQLite opens any path. Retain
            # these handles until after SQLite closes (including journals).
            self._pins.enter_context(_locked_dirs(self.root.parent))
            self.root.mkdir(exist_ok=True)
            self._pins.enter_context(_locked_dirs(self.root))
            with _process_lock(self.root):
                metadata = self.root / 'exports.sqlite3'
                for candidate in (metadata, *(self.root / ('exports.sqlite3' + suffix)
                                              for suffix in ('-journal', '-wal', '-shm'))):
                    if candidate.exists() or candidate.is_symlink():
                        _guard(candidate)
                        info = candidate.stat()
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise ExportError('unsafe_path')
                self.db = sqlite3.connect(metadata, check_same_thread=False)
                self.db.row_factory = sqlite3.Row
                self.db.execute('PRAGMA synchronous=FULL')
                self.db.execute('CREATE TABLE IF NOT EXISTS exports (artifact_id TEXT PRIMARY KEY, profile TEXT, device TEXT, session_id TEXT, display_name TEXT, mime TEXT, size INTEGER, sha256 TEXT, expires_at REAL)')
                self.db.execute('CREATE TABLE IF NOT EXISTS export_pending (artifact_id TEXT PRIMARY KEY, profile TEXT NOT NULL, size INTEGER NOT NULL, expires_at REAL NOT NULL)')
                self._check()
                self.db.commit()
        except BaseException:
            if hasattr(self, 'db'):
                self.db.close()
            self._pins.close()
            self.closed = True
            raise

    @contextmanager
    def _operation(self):
        with self.lock:
            self._check()
            if self._active:
                raise ExportError('unavailable')
            with _process_lock(self.root):
                self._check()
                self._active = True
                try:
                    yield
                finally:
                    self._active = False

    @property
    def profile(self):
        return self._profile

    def _check(self):
        if self.closed or self.store.profile != self.profile:
            raise ExportError('unavailable')

    def _authorize(self, device, session, authorize=None):
        self._check()
        try:
            valid = str(uuid.UUID(device)) == device
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid or not isinstance(session, str) or not SESSION.fullmatch(session) or '..' in session:
            raise ExportError('invalid_identity')
        approved = self.store.approved_device(device, self.profile)
        self._check()
        if approved is not True:
            raise ExportError('device_not_approved')
        for callback in (self.authorize, *(() if authorize is None else (authorize,))):
            self._check()
            if not callable(callback):
                raise ExportError('session_forbidden')
            result = callback(device, session, self.profile)
            self._check()
            if result is not True:
                raise ExportError('session_forbidden')

    @staticmethod
    def _ref(row):
        return {k: row[k] for k in ('artifact_id', 'session_id', 'display_name', 'mime', 'size', 'sha256', 'expires_at')} | {'status': 'published_local', 'hermes_accepted': False}

    def publish(self, name, device, session, expected_sha256, authorize=None):
        with self._operation():
            return self._publish(name, device, session, expected_sha256, authorize)

    def _publish(self, name, device, session, expected_sha256, authorize):
        self._authorize(device, session, authorize)
        if (not isinstance(name, str) or not NAME.fullmatch(name) or '..' in name
                or name.endswith((' ', '.')) or name.split('.')[0].upper() in
                {'CON','PRN','AUX','NUL', *(f'COM{i}' for i in range(10)), *(f'LPT{i}' for i in range(10))}):
            raise ExportError('unsafe_name')
        if not isinstance(expected_sha256, str) or not re.fullmatch('[0-9a-f]{64}', expected_sha256):
            raise ExportError('invalid_sha256')
        identity = 'exp_' + uuid.uuid4().hex
        path = self.root / identity
        with _open_regular(self.source_root / name) as (stream, info):
            if info.st_size > MAX_BYTES:
                raise ExportError('oversize')
            data = stream.read(MAX_BYTES+1)
            if not data or len(data)>MAX_BYTES:
                raise ExportError('oversize')
            sha = hashlib.sha256(data).hexdigest()
            if sha != expected_sha256:
                raise ExportError('sha256_mismatch')
            mime = _mime(name, data)
        # Re-open locked source through commit, checking identity and hash again.
        with _open_regular(self.source_root / name) as (stream, info2), self.lock, _locked_dirs(self.root):
            if not os.path.samestat(info, info2) or hashlib.sha256(stream.read(MAX_BYTES+1)).hexdigest() != sha:
                raise ExportError('source_changed')
            created = False
            self._cleanup()
            try:
                self._authorize(device, session, authorize)
                count, size = self._usage()
                if count >= self.quota_files or size+len(data)>self.quota_bytes:
                    raise ExportError('quota_exceeded')
                if path.exists() or path.is_symlink():
                    raise ExportError('unsafe_path')
                expires = time.time()+self.ttl
                # Persist ownership before any file can survive a process crash.
                self.db.execute('INSERT INTO export_pending VALUES(?,?,?,?)',
                                (identity, self.profile, len(data), expires))
                self._check()
                self.db.commit()
                self._check()
                _guard(self.root)
                with path.open('xb') as out:
                    created = True
                    out.write(b'HME1'+protect(data))
                    out.flush()
                    os.fsync(out.fileno())
                self.db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?,?,?,?)', (identity, self.profile, device, session, name, mime, len(data), sha, expires))
                self._authorize(device, session, authorize)
                _guard(self.source_root / name)
                final = os.fstat(stream.fileno())
                if (final.st_nlink != 1 or not os.path.samestat(final, (self.source_root / name).stat())
                        or (final.st_size, final.st_mtime_ns, final.st_ctime_ns)
                        != (info2.st_size, info2.st_mtime_ns, info2.st_ctime_ns)):
                    raise ExportError('source_changed')
                self.db.execute('DELETE FROM export_pending WHERE artifact_id=? AND profile=?', (identity, self.profile))
                self._check()
                self.db.commit()
                self._check()
            except BaseException:
                self.db.rollback()
                if created:
                    with suppress(OSError):
                        path.unlink()
                # A failed unlink retains the durable pending record for TTL.
                if not created or not path.exists():
                    self.db.execute('DELETE FROM export_pending WHERE artifact_id=? AND profile=?', (identity, self.profile))
                    if created:
                        self.db.execute('DELETE FROM exports WHERE artifact_id=? AND profile=?', (identity, self.profile))
                    self.db.commit()
                raise
        row = self.db.execute('SELECT * FROM exports WHERE artifact_id=? AND profile=?', (identity, self.profile)).fetchone()
        self._check()
        return self._ref(row)

    def list_for(self, device, session):
        with self._operation():
            self._authorize(device, session)
            result = [self._ref(r) for r in self.db.execute('SELECT * FROM exports WHERE profile=? AND device=? AND session_id=? AND expires_at>? ORDER BY rowid', (self.profile, device, session, time.time()))]
            self._check()
            return result

    def read(self, identity, device):
        if not isinstance(identity, str) or not IDENTITY.fullmatch(identity):
            raise ExportError('unavailable')
        with self._operation():
            row = self.db.execute('SELECT * FROM exports WHERE artifact_id=? AND profile=? AND device=? AND expires_at>?', (identity, self.profile, device, time.time())).fetchone()
            if row is None:
                raise ExportError('unavailable')
            self._authorize(device, row['session_id'])
            try:
                with _open_regular(self.root / identity) as (stream, info):
                    if info.st_size > MAX_BYTES+65536:
                        raise ExportError('integrity_failure')
                    blob = stream.read(MAX_BYTES+65537)
                    if not blob.startswith(b'HME1'):
                        raise ExportError('integrity_failure')
                    data = protect(blob[4:], decrypt=True)
                if len(data)!=row['size'] or hashlib.sha256(data).hexdigest()!=row['sha256'] or _mime(row['display_name'], data)!=row['mime']:
                    raise ExportError('integrity_failure')
            except (OSError, ValueError):
                raise ExportError('integrity_failure') from None
            self._authorize(device, row['session_id'])
            return self._ref(row), data

    def _usage(self):
        # Logical plaintext quota for known objects; unowned/legacy files are
        # charged by physical size, never silently ignored or guessed as ours.
        sizes = {}
        for table in ('exports', 'export_pending'):
            for row in self.db.execute(f'SELECT artifact_id, size FROM {table}'):
                sizes[row[0]] = max(sizes.get(row[0], 0), row[1])
        for path in self.root.iterdir():
            if IDENTITY.fullmatch(path.name):
                _guard(path)
                info = path.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ExportError('unsafe_path')
                if info.st_size > MAX_BYTES + 65536:
                    raise ExportError('quota_exceeded')
                sizes.setdefault(path.name, info.st_size)
        return len(sizes), sum(sizes.values())

    def _cleanup(self):
        removed = 0
        self._check()
        with self.db:
            for table in ('exports', 'export_pending'):
                rows = self.db.execute(f'SELECT artifact_id FROM {table} WHERE profile=? AND expires_at<=?', (self.profile, time.time())).fetchall()
                for row in rows:
                    self._check()
                    identity = row[0]
                    if not isinstance(identity, str) or not IDENTITY.fullmatch(identity):
                        continue
                    # Never reconcile a pending file that has a published owner,
                    # or an identity claimed by another profile in either table.
                    if table == 'export_pending' and self.db.execute('SELECT 1 FROM exports WHERE artifact_id=?', (identity,)).fetchone():
                        continue
                    if any(self.db.execute(f'SELECT 1 FROM {other} WHERE artifact_id=? AND profile!=?', (identity, self.profile)).fetchone()
                           for other in ('exports', 'export_pending')):
                        continue
                    path = self.root / identity
                    try:
                        info = path.lstat()
                        _guard(path)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            continue
                        path.unlink()
                    except FileNotFoundError:
                        pass
                    except (OSError, ExportError):
                        continue
                    self.db.execute(f'DELETE FROM {table} WHERE artifact_id=? AND profile=?', (identity, self.profile))
                    removed += 1
            self._check()
        self._check()
        return removed

    def cleanup(self):
        with self._operation():
            return self._cleanup()

    def close(self):
        with self.lock:
            if self.closed:
                return
            if self._active:
                raise ExportError('unavailable')
            self.closed = True
            try:
                self.db.close()
            finally:
                self._pins.close()
