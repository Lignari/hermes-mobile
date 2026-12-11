import hashlib
import uuid

import pytest

from hermes_mobile_bridge import exports


class Devices:
    profile = 'default'
    approved = True

    def approved_device(self, device, profile):
        return self.approved and profile == self.profile


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(exports, 'SOURCE_ROOT', tmp_path / 'Exports')
    (tmp_path / 'Exports').mkdir()
    device, session = str(uuid.uuid4()), 'session-123'
    def owner(d, s, p):
        return d == device and s == session and p == 'default'
    svc = exports.PublishedExports(Devices(), tmp_path / 'copies', authorize=owner)
    yield svc, device, session
    svc.close()


def publish(service, name='hello.txt', data=b'hello'):
    svc, device, session = service
    (svc.source_root / name).write_bytes(data)
    return svc.publish(name, device, session, hashlib.sha256(data).hexdigest(), svc.authorize)


def test_roundtrip_dpapi_and_source_retained(service):
    svc, device, session = service
    ref = publish(service)
    assert ref['artifact_id'].startswith('exp_')
    row, data = svc.read(ref['artifact_id'], device)
    assert data == b'hello' and row['session_id'] == session
    assert (svc.source_root / 'hello.txt').read_bytes() == data
    assert b'hello' not in (svc.root / ref['artifact_id']).read_bytes()
    assert svc.list_for(device, session) == [ref]


@pytest.mark.parametrize('name', ['../x.txt', '/x.txt', 'C:\\x.txt', 'a/b.txt', 'a:stream.txt', 'CON.txt', 'x..txt'])
def test_bad_names(service, name):
    svc, d, s = service
    with pytest.raises(exports.ExportError, match='unsafe_name'):
        svc.publish(name, d, s, '0'*64, svc.authorize)


def test_revoke_and_session_rechecked(service):
    svc, d, s = service
    ref = publish(service)
    svc.store.approved = False
    with pytest.raises(exports.ExportError, match='device_not_approved'):
        svc.read(ref['artifact_id'], d)
    svc.store.approved = True
    svc.authorize = lambda *args: False
    with pytest.raises(exports.ExportError, match='session_forbidden'):
        svc.read(ref['artifact_id'], d)


def test_integrity_expiry_cleanup_only_copy(service):
    svc, d, s = service
    ref = publish(service)
    (svc.root / ref['artifact_id']).write_bytes(b'corrupt')
    with pytest.raises(exports.ExportError, match='integrity_failure'):
        svc.read(ref['artifact_id'], d)
    svc.db.execute('UPDATE exports SET expires_at=0')
    svc.db.commit()
    with pytest.raises(exports.ExportError, match='unavailable'):
        svc.read(ref['artifact_id'], d)
    assert svc.cleanup() == 1
    assert (svc.source_root / 'hello.txt').exists()


@pytest.mark.parametrize('name,data,error', [('fake.pdf', b'hello', 'mime_mismatch'), ('large.txt', b'x'*(exports.MAX_BYTES+1), 'oversize'), ('disguised.txt', b'%PDF-1.7', 'mime_mismatch')], ids=['mime-mismatch', 'oversize', 'pdf-as-text'])
def test_bad_content(service, name, data, error):
    with pytest.raises(exports.ExportError, match=error):
        publish(service, name, data)


def test_hardlink(service):
    import os
    svc, d, s = service
    (svc.source_root / 'first.txt').write_bytes(b'hello')
    os.link(svc.source_root / 'first.txt', svc.source_root / 'second.txt')
    with pytest.raises(exports.ExportError, match='unsafe_path'):
        svc.publish('second.txt', d, s, hashlib.sha256(b'hello').hexdigest(), svc.authorize)


def test_quota(service):
    svc, d, s = service
    svc.quota_files = 1
    publish(service)
    with pytest.raises(exports.ExportError, match='quota_exceeded'):
        publish(service, 'second.txt')


@pytest.mark.parametrize('device,session', [('bad', 'valid'), (str(uuid.uuid4()), '../session')])
def test_invalid_identity(service, device, session):
    svc, _, _ = service
    with pytest.raises(exports.ExportError, match='invalid_identity'):
        svc.publish('hello.txt', device, session, '0'*64, svc.authorize)


def test_wrong_hash_and_foreign_device(service):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    with pytest.raises(exports.ExportError, match='sha256_mismatch'):
        svc.publish('hello.txt', d, s, '0'*64, svc.authorize)
    ref = publish(service)
    with pytest.raises(exports.ExportError, match='unavailable'):
        svc.read(ref['artifact_id'], str(uuid.uuid4()))
    with pytest.raises(exports.ExportError, match='session_forbidden'):
        svc.list_for(d, 'foreign-session')
    svc.store.profile = 'foreign'
    with pytest.raises(exports.ExportError, match='unavailable'):
        svc.read(ref['artifact_id'], d)


def test_authorization_revoked_before_commit(service):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    calls = []
    def authorize(*args):
        calls.append(args)
        return len(calls) < 3
    with pytest.raises(exports.ExportError, match='session_forbidden'):
        svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), authorize)
    assert svc.list_for(d, s) == []
    assert not list(svc.root.glob('exp_*'))


def test_junction_source_rejected(service, tmp_path):
    import subprocess
    svc, d, s = service
    svc.source_root.rmdir()
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'hello.txt').write_bytes(b'hello')
    result = subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(svc.source_root), str(other)], capture_output=True)
    assert result.returncode == 0, result.stderr
    try:
        with pytest.raises(exports.ExportError, match='unsafe_path'):
            svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), svc.authorize)
    finally:
        svc.source_root.rmdir()


def test_source_locked_against_writer_before_commit(service):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    calls = []
    def authorize(*args):
        calls.append(args)
        if len(calls) == 2:
            with pytest.raises(PermissionError):
                (svc.source_root / 'hello.txt').write_bytes(b'evil!')
        return True
    ref = svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), authorize)
    assert svc.read(ref['artifact_id'], d)[1] == b'hello'


@pytest.mark.parametrize('name,data', [('a.png', b'\x89PNG\r\n\x1a\nfixture'), ('a.jpg', b'\xff\xd8\xfffixture'), ('a.pdf', b'%PDF-1.7\nfixture'), ('a.zip', b'PK\x05\x06'+b'\0'*18), ('a.wav', b'RIFF\0\0\0\0WAVEfixture'), ('a.mp3', b'ID3fixture'), ('a.mp4', b'\0\0\0\x18ftypmp42fixture'), ('a.webm', b'\x1aE\xdf\xa3fixture')], ids=['png','jpeg','pdf','zip','wav','mp3','mp4','webm'])
def test_allowed_magic_synthetic_not_decoder_validation(service, name, data):
    svc, d, _ = service
    ref = publish(service, name, data)
    assert svc.read(ref['artifact_id'], d)[1] == data


def test_real_generated_png_wav_zip(service):
    import io
    import struct
    import wave
    import zipfile
    import zlib
    svc, d, _ = service
    def chunk(kind, payload):
        return struct.pack('!I', len(payload))+kind+payload+struct.pack('!I', zlib.crc32(kind+payload))
    png = b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR', struct.pack('!2I5B', 1, 1, 8, 2, 0, 0, 0))+chunk(b'IDAT', zlib.compress(b'\0\xff\0\0'))+chunk(b'IEND', b'')
    wav = io.BytesIO()
    with wave.open(wav, 'wb') as writer:
        writer.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        writer.writeframes(b'\0\0'*80)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as writer:
        writer.writestr('fixture.txt', 'generated fixture')
    for name, data in [('real.png', png), ('real.wav', wav.getvalue()), ('real.zip', archive.getvalue())]:
        ref = publish(service, name, data)
        assert svc.read(ref['artifact_id'], d)[1] == data


def test_nonfixed_source_and_outside_store_rejected(service, tmp_path):
    svc, _, _ = service
    with pytest.raises(exports.ExportError, match='unsafe_source_root'):
        exports.PublishedExports(svc.store, tmp_path / 'other-copy', source_root=tmp_path, authorize=svc.authorize)
    with pytest.raises(exports.ExportError, match='unsafe_store_root'):
        exports.PublishedExports(svc.store, tmp_path.parent / 'outside', authorize=svc.authorize)


def test_argument_cannot_replace_instance_authority(service):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    svc.authorize = lambda *a: False
    with pytest.raises(exports.ExportError, match='session_forbidden'):
        svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), lambda *a: True)
    assert svc.db.execute('SELECT count(*) FROM exports').fetchone()[0] == 0
    assert not list(svc.root.glob('exp_*'))


@pytest.mark.parametrize('flip_at', [1, 2, 3])
def test_profile_flip_inside_callback_aborts(service, flip_at):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    calls = []
    def extra(*args):
        calls.append(args)
        if len(calls) == flip_at:
            svc.store.profile = 'foreign'
        return True
    with pytest.raises(exports.ExportError, match='unavailable'):
        svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), extra)
    assert svc.db.execute('SELECT count(*) FROM exports').fetchone()[0] == 0
    assert not list(svc.root.glob('exp_*'))
    assert all(a[2] == 'default' for a in calls)


@pytest.mark.parametrize('quota_kind', ['files', 'bytes'])
@pytest.mark.parametrize('automatic', [False, True])
def test_crash_after_fsync_is_accounted_and_reconciled(service, quota_kind, automatic):
    import os
    import subprocess
    import sys
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    code = '''
import os, sys
from pathlib import Path
from hermes_mobile_bridge import exports
exports.PROJECT_ROOT = Path(sys.argv[1])
exports.SOURCE_ROOT = exports.PROJECT_ROOT / 'Exports'
class Devices:
    profile = 'default'
    def approved_device(self, *a): return True
svc = exports.PublishedExports(Devices(), exports.PROJECT_ROOT / 'copies', authorize=lambda *a: True)
original = os.fsync
def crash(fd):
    original(fd)
    os._exit(73)
os.fsync = crash
svc.publish('hello.txt', sys.argv[2], sys.argv[3], sys.argv[4])
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(exports.Path(exports.__file__).parents[1])
    result = subprocess.run([sys.executable, '-c', code, str(svc.root.parent), d, s, hashlib.sha256(b'hello').hexdigest()], env=env, capture_output=True)
    assert result.returncode == 73, result.stderr
    copies = list(svc.root.glob('exp_*'))
    assert len(copies) == 1
    blob = copies[0].read_bytes()
    assert blob.startswith(b'HME1') and blob[4:] != b'hello'
    if quota_kind == 'files':
        svc.quota_files = 1
    else:
        svc.quota_bytes = 5
    with pytest.raises(exports.ExportError, match='quota_exceeded'):
        publish(service, 'second.txt')
    svc.db.execute('UPDATE export_pending SET expires_at=0')
    svc.db.commit()
    if automatic:
        assert publish(service, 'second.txt')
    else:
        assert svc.cleanup() == 1
    assert not copies[0].exists()
    assert (svc.source_root / 'hello.txt').read_bytes() == b'hello'


@pytest.mark.parametrize('key,value', [('ttl_seconds', float('nan')), ('ttl_seconds', float('inf')), ('quota_files', 1.5), ('quota_bytes', True), ('ttl_seconds', '1')])
def test_invalid_limit_types(service, key, value):
    svc, _, _ = service
    with pytest.raises(exports.ExportError, match='invalid_limits'):
        exports.PublishedExports(svc.store, svc.root.parent / 'invalid', authorize=svc.authorize, **{key: value})


def test_automatic_expiry_cleanup_before_quota(service):
    svc, _, _ = service
    svc.quota_files = 1
    first = publish(service)
    svc.db.execute('UPDATE exports SET expires_at=0')
    svc.db.commit()
    assert publish(service, 'second.txt')['artifact_id'] != first['artifact_id']
    assert not (svc.root / first['artifact_id']).exists()


def test_closed_operations_fail_cleanly(service):
    svc, d, s = service
    ref = publish(service)
    svc.close()
    svc.close()
    for operation in (lambda: svc.list_for(d, s), lambda: svc.read(ref['artifact_id'], d), svc.cleanup, lambda: publish(service)):
        with pytest.raises(exports.ExportError, match='unavailable'):
            operation()


@pytest.mark.parametrize('answer', [1, 'yes', object(), None, False])
def test_device_requires_literal_true(service, answer, monkeypatch):
    svc, _, _ = service
    monkeypatch.setattr(svc.store, 'approved_device', lambda *a: answer)
    with pytest.raises(exports.ExportError, match='device_not_approved'):
        publish(service)


def test_optional_argument_only_narrows(service):
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    with pytest.raises(exports.ExportError, match='session_forbidden'):
        svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest(), lambda *a: 1)
    assert svc.publish('hello.txt', d, s, hashlib.sha256(b'hello').hexdigest())


def test_profile_flip_in_device_lookup(service, monkeypatch):
    svc, _, _ = service
    def approve(*a):
        svc.store.profile = 'foreign'
        return True
    monkeypatch.setattr(svc.store, 'approved_device', approve)
    with pytest.raises(exports.ExportError, match='unavailable'):
        publish(service)


def test_list_rechecks_authority_after_lock_wait(service):
    import threading
    svc, d, s = service
    publish(service)
    started = threading.Event()
    result = []
    def reader():
        started.set()
        try:
            result.append(svc.list_for(d, s))
        except exports.ExportError as error:
            result.append(error.status)
    with svc.lock:
        thread = threading.Thread(target=reader)
        thread.start()
        assert started.wait(2)
        svc.authorize = lambda *a: False
    thread.join(5)
    assert not thread.is_alive()
    assert result == ['session_forbidden']


def test_close_waits_for_operation_and_reentrant_close_refused(service):
    import threading
    svc, _, _ = service
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    owner = svc.authorize
    def authority(*args):
        with pytest.raises(exports.ExportError, match='unavailable'):
            svc.close()
        entered.set()
        assert release.wait(5)
        return owner(*args)
    svc.authorize = authority
    result = []
    def publisher():
        try:
            result.append(publish(service))
        except BaseException as error:
            result.append(error)
    def closer():
        svc.close()
        closed.set()
    worker = threading.Thread(target=publisher)
    worker.start()
    assert entered.wait(2)
    closer_thread = threading.Thread(target=closer)
    closer_thread.start()
    assert not closed.wait(.1)
    release.set()
    worker.join(5)
    closer_thread.join(5)
    assert not worker.is_alive() and not closer_thread.is_alive()
    assert len(result) == 1 and isinstance(result[0], dict), result
    assert closed.is_set()


def test_directory_pins_cover_sqlite_connect_and_lifetime(service, monkeypatch):
    svc, _, _ = service
    root = svc.root.parent / 'pinned'
    original = exports.sqlite3.connect
    attempts = []
    def connect(*a, **kw):
        with pytest.raises(OSError):
            root.rename(root.with_name('moved'))
        attempts.append(True)
        return original(*a, **kw)
    monkeypatch.setattr(exports.sqlite3, 'connect', connect)
    other = exports.PublishedExports(svc.store, root, authorize=svc.authorize)
    try:
        assert attempts == [True]
        with pytest.raises(OSError):
            root.rename(root.with_name('moved'))
    finally:
        other.close()
    root.rename(root.with_name('moved'))


def test_cleanup_only_owned_copies(service, tmp_path):
    svc, _, _ = service
    published = publish(service)
    source = svc.source_root / 'hello.txt'
    outside = tmp_path / 'outside.txt'
    outside.write_bytes(b'keep')
    ipc = svc.root / 'export-control.key'
    ipc.write_bytes(b'keep')
    unknown = svc.root / ('exp_' + 'a'*32)
    unknown.write_bytes(b'HME1' + exports.protect(b'unknown'))
    foreign = svc.root / ('exp_' + 'b'*32)
    foreign.write_bytes(b'HME1' + exports.protect(b'foreign'))
    svc.db.execute('INSERT INTO export_pending VALUES(?,?,?,?)', (foreign.name, 'other', 7, 0))
    # Even malicious database paths cannot escape the store or name metadata.
    for identity in ('../outside.txt', str(outside), 'exports.sqlite3', 'export-control.key'):
        svc.db.execute('INSERT INTO export_pending VALUES(?,?,?,?)', (identity, 'default', 1, 0))
    svc.db.commit()
    assert svc.cleanup() == 0
    assert all(p.exists() for p in (source, outside, ipc, unknown, foreign, svc.root / 'exports.sqlite3', svc.root / published['artifact_id']))
    # Unknown legacy crash-orphans count against quota but are not guessed own.
    svc.quota_files = 3
    with pytest.raises(exports.ExportError, match='quota_exceeded'):
        publish(service, 'second.txt')
    assert unknown.exists()


def test_cleanup_refuses_hardlink(service):
    import os
    svc, _, _ = service
    source = svc.source_root / 'source.txt'
    source.write_bytes(b'keep')
    hardlink = svc.root / ('exp_' + 'c'*32)
    os.link(source, hardlink)
    svc.db.execute('INSERT INTO export_pending VALUES(?,?,?,?)', (hardlink.name, 'default', 4, 0))
    svc.db.commit()
    assert svc.cleanup() == 0
    assert hardlink.exists() and source.read_bytes() == b'keep'


def test_profile_change_after_commit_aborts_and_removes_copy(service):
    svc, _, _ = service
    real = svc.db
    class FlipAfterCommit:
        commits = 0
        def __getattr__(self, name):
            return getattr(real, name)
        def __enter__(self):
            real.__enter__()
            return self
        def __exit__(self, *args):
            return real.__exit__(*args)
        def commit(self):
            real.commit()
            self.commits += 1
            if self.commits == 2:
                svc.store.profile = 'foreign'
    svc.db = FlipAfterCommit()
    with pytest.raises(exports.ExportError, match='unavailable'):
        publish(service)
    assert not list(svc.root.glob('exp_*'))
    assert real.execute('SELECT count(*) FROM exports').fetchone()[0] == 0
    assert real.execute('SELECT count(*) FROM export_pending').fetchone()[0] == 0



def test_cleanup_waits_for_live_publication_in_other_process(service):
    import os
    import queue
    import subprocess
    import sys
    import threading
    svc, d, s = service
    (svc.source_root / 'hello.txt').write_bytes(b'hello')
    code = r"""
import os, sys
from pathlib import Path
from hermes_mobile_bridge import exports
exports.PROJECT_ROOT = Path(sys.argv[1])
exports.SOURCE_ROOT = exports.PROJECT_ROOT / 'Exports'
class Devices:
    profile = 'default'
    def approved_device(self, *a): return True
svc = exports.PublishedExports(Devices(), exports.PROJECT_ROOT / 'copies', authorize=lambda *a: True)
original = os.fsync
def pause(fd):
    original(fd)
    print('READY', flush=True)
    assert sys.stdin.readline().strip() == 'continue'
os.fsync = pause
print(svc.publish('hello.txt', sys.argv[2], sys.argv[3], sys.argv[4])['artifact_id'], flush=True)
svc.close()
"""
    env = os.environ.copy()
    env['PYTHONPATH'] = str(exports.Path(exports.__file__).parents[1])
    child = subprocess.Popen([sys.executable, '-c', code, str(svc.root.parent), d, s, hashlib.sha256(b'hello').hexdigest()], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = queue.Queue()
    reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
    reader.start()
    completed = threading.Event()
    result = []
    def cleanup():
        try:
            result.append(svc.cleanup())
        except BaseException as error:
            result.append(error)
        finally:
            completed.set()
    cleaner = threading.Thread(target=cleanup)
    try:
        assert ready.get(timeout=5).strip() == 'READY'
        # Force pending expiry while its writer is alive: TTL alone is unsafe.
        svc.db.execute('UPDATE export_pending SET expires_at=0')
        svc.db.commit()
        cleaner.start()
        assert not completed.wait(.2)
        child.stdin.write('continue\n')
        child.stdin.flush()
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, stderr
        cleaner.join(5)
        assert result == [0]
        identity = stdout.strip()
        assert svc.read(identity, d)[1] == b'hello'
        assert (svc.root / identity).read_bytes().startswith(b'HME1')
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
        if cleaner.ident is not None:
            cleaner.join(5)
        reader.join(5)



def test_cleanup_refuses_junction_and_foreign_published_owner(service, tmp_path):
    import subprocess
    svc, _, _ = service
    ref = publish(service)
    target = tmp_path / 'outside-directory'
    target.mkdir()
    sentinel = target / 'keep.txt'
    sentinel.write_bytes(b'keep')
    junction = svc.root / ('exp_' + 'd'*32)
    result = subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(junction), str(target)], capture_output=True)
    assert result.returncode == 0, result.stderr
    foreign = svc.root / ('exp_' + 'e'*32)
    foreign.write_bytes((svc.root / ref['artifact_id']).read_bytes())
    svc.db.execute('INSERT INTO exports SELECT ?, ?, device, session_id, display_name, mime, size, sha256, 0 FROM exports WHERE artifact_id=?', (foreign.name, 'foreign', ref['artifact_id']))
    for identity in (junction.name, foreign.name):
        svc.db.execute('INSERT INTO export_pending VALUES(?,?,?,0)', (identity, 'default', 5))
    svc.db.commit()
    try:
        assert svc.cleanup() == 0
        assert sentinel.read_bytes() == b'keep'
        assert junction.exists() and foreign.exists()
        assert svc.db.execute('SELECT profile FROM exports WHERE artifact_id=?', (foreign.name,)).fetchone()[0] == 'foreign'
    finally:
        junction.rmdir()

