import asyncio
import hashlib
import sqlite3
import threading
import uuid
from types import SimpleNamespace

import pytest

from hermes_mobile_bridge import exports


def test_real_pipe_roundtrip(tmp_path, monkeypatch, capsys):
    from hermes_mobile_bridge import export_control as control
    monkeypatch.setattr(exports, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(exports, 'SOURCE_ROOT', tmp_path / 'Exports')
    exports.SOURCE_ROOT.mkdir()
    data = b'\x89PNG\r\n\x1a\nfixture'
    (exports.SOURCE_ROOT / 'one.png').write_bytes(data)
    device = str(uuid.uuid4())
    db = sqlite3.connect(':memory:', check_same_thread=False)
    db.execute('CREATE TABLE devices(id TEXT, profile TEXT, status TEXT)')
    db.execute('INSERT INTO devices VALUES(?,?,?)', (device, 'default', 'approved'))
    store = SimpleNamespace(profile='default', db=db, lock=threading.RLock())

    class Backend:
        _expected_runtime = ('instance', 'profile', 1)
        async def capabilities(self):
            return dict(connected=True, session_authority=True, profile='default',
                        instance_id='instance', profile_id='profile', authority_epoch=1)
        async def list_sessions(self):
            return [{'session_id': 'session-1'}]

    async def run():
        service = control.LocalExportService(Backend(), store, tmp_path / 'ExportService')
        await service.start()
        try:
            payload = dict(op='publish', basename='one.png', device=device,
                           session='session-1', expected_sha256=hashlib.sha256(data).hexdigest(),
                           explicitconfirmation=True)
            ref = await asyncio.wait_for(asyncio.to_thread(control.publish_local, service.root, 'default', payload), 8)
            assert service.published.db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == 1
            _, result = await asyncio.to_thread(service.published.read, ref['artifact_id'], device)
            assert result == data
            # Repeat proves listener survives a completed connection.
            second = await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            assert second['artifact_id'] != ref['artifact_id']
            assert service.authorize(device, 'session-1', 'default') is False
            for changes in ({'extra': True}, {'explicitconfirmation': False},
                            {'session': 'missing'}, {'device': str(uuid.uuid4())},
                            {'basename': '../one.png'}):
                with pytest.raises(control.ControlError):
                    await asyncio.to_thread(control.publish_local, service.root, 'default', payload | changes)
            original_key = control._key
            monkeypatch.setattr(control, '_key', lambda *a, **kw: b'x' * 32)
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            monkeypatch.setattr(control, '_key', original_key)
            assert service.published.db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == 2
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'foreign', payload)
            from hermes_mobile_bridge import export_cli
            code = await asyncio.to_thread(export_cli.main, [
                '--data-dir', str(service.root), '--profile', 'default',
                '--device', device, '--session', 'session-1', '--file', 'one.png',
                '--sha256', payload['expected_sha256'], '--confirm-owner-export'])
            assert code == 0
            assert 'published_local' in capsys.readouterr().out
            original_publish = service.published.publish
            entered, release = threading.Event(), threading.Event()
            def delayed(*args):
                entered.set()
                assert release.wait(2)
                return original_publish(*args)
            monkeypatch.setattr(service.published, 'publish', delayed)
            pending = asyncio.create_task(asyncio.to_thread(control.publish_local, service.root, 'default', payload))
            assert await asyncio.to_thread(entered.wait, 2)
            assert not pending.done()
            release.set()
            await pending
            monkeypatch.setattr(service.published, 'publish', original_publish)
            original_list = service.backend.list_sessions
            async def late_revoke():
                db.execute("UPDATE devices SET status='revoked'")
                return await original_list()
            monkeypatch.setattr(service.backend, 'list_sessions', late_revoke)
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            monkeypatch.setattr(service.backend, 'list_sessions', original_list)
            db.execute("UPDATE devices SET status='approved'")
            original_pin = service.backend._expected_runtime
            service.backend._expected_runtime = ('foreign', 'profile', 1)
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            service.backend._expected_runtime = original_pin
            # Raw byte-only adversarial clients: valid MAC, invalid JSON/keys/size,
            # plus an idle unauthenticated handshake bounded by the server.
            import _winapi
            from multiprocessing.connection import PipeConnection
            def raw_request(raw, idle=False):
                address = control.pipe_name(service.root, 'default')
                _winapi.WaitNamedPipe(address, 3000)
                h = _winapi.CreateFile(address, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                    0, 0, _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, 0)
                _winapi.SetNamedPipeHandleState(h, _winapi.PIPE_READMODE_MESSAGE, None, None)
                with PipeConnection(h) as c:
                    challenge = control._receive(c)
                    if not idle:
                        c.send_bytes(control._mac(service.key, challenge, raw, b'request') + raw)
                    with pytest.raises((OSError, EOFError)):
                        assert c.poll(5)
                        c.recv_bytes(control.MAX_JSON)
            for raw in (b'{', b'\xff', b'{}', b'x' * (control.MAX_JSON + 1)):
                await asyncio.to_thread(raw_request, raw)
            await asyncio.to_thread(raw_request, b'', True)
            original_capabilities = service.backend.capabilities
            async def offline():
                return {'connected': False}
            monkeypatch.setattr(service.backend, 'capabilities', offline)
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            monkeypatch.setattr(service.backend, 'capabilities', original_capabilities)
            db.execute('UPDATE devices SET status=?', ('revoked',))
            with pytest.raises(control.ControlError):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
        finally:
            await service.stop()
        assert not service.thread.is_alive()
        with pytest.raises(control.ControlError):
            await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
    asyncio.run(run())
    db.close()
