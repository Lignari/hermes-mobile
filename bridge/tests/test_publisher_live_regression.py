"""L1 isolated real AF_PIPE; delayed synthetic authority, not Phone-1 acceptance."""
import asyncio
import hashlib
import threading
import time

import pytest
from test_export_control_security import service_fixture

from hermes_mobile_bridge import export_control as control
from hermes_mobile_bridge import exports


def test_real_pipe_delayed_valid_authority_commits_once(tmp_path, monkeypatch):
    service, device, db = service_fixture(tmp_path, monkeypatch)
    caps = service.backend.capabilities
    sessions = service.backend.list_sessions

    async def delayed_caps():
        await asyncio.sleep(1.4)
        return await caps()

    async def delayed_sessions():
        await asyncio.sleep(2.4)
        return await sessions()

    service.backend.capabilities = delayed_caps
    service.backend.list_sessions = delayed_sessions
    data = b'isolated delayed publisher fixture'
    (exports.SOURCE_ROOT / 'result.txt').write_bytes(data)
    payload = dict(op='publish', basename='result.txt', device=device, session='s1',
                   expected_sha256=hashlib.sha256(data).hexdigest(), explicitconfirmation=True)

    async def scenario():
        await service.start()
        try:
            start = time.monotonic()
            ref = await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            elapsed = time.monotonic() - start
            assert 15 <= elapsed < control.OPERATION_TIMEOUT
            assert ref['session_id'] == 's1'
            assert service.published.db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == 1
        finally:
            await service.stop()
        assert not service.thread.is_alive()

    try:
        asyncio.run(scenario())
    finally:
        db.close()


@pytest.mark.parametrize('failure', ['authority_timeout', 'operation_timeout', 'lost_ack'])
def test_real_pipe_failure_is_bounded_and_never_replayed(tmp_path, monkeypatch, failure):
    service, device, db = service_fixture(tmp_path, monkeypatch)
    data = b'bounded fixture'
    (exports.SOURCE_ROOT / 'result.txt').write_bytes(data)
    payload = dict(op='publish', basename='result.txt', device=device, session='s1',
                   expected_sha256=hashlib.sha256(data).hexdigest(), explicitconfirmation=True)
    monkeypatch.setattr(control, 'AUTHORITY_TIMEOUT', .2)
    monkeypatch.setattr(control, 'OPERATION_TIMEOUT', .4)
    calls = []

    async def slow_caps():
        await asyncio.sleep(5)
        return {}

    async def scenario():
        await service.start()
        original_publish = service.published.publish
        original_send = control._send

        def publish(*args):
            calls.append(True)
            if failure == 'operation_timeout':
                time.sleep(.5)
            return original_publish(*args)

        def send(conn, raw):
            if (failure == 'lost_ack' and
                    threading.get_ident() == service.thread.ident and len(raw) > 32):
                raise OSError('synthetic lost acknowledgement')
            return original_send(conn, raw)

        service.published.publish = publish
        monkeypatch.setattr(control, '_send', send)
        if failure == 'authority_timeout':
            service.backend.capabilities = slow_caps
        try:
            start = time.monotonic()
            with pytest.raises(control.ControlError, match='authority_unavailable'):
                await asyncio.to_thread(control.publish_local, service.root, 'default', payload)
            assert time.monotonic() - start < 2
            assert len(calls) == 1
            expected = 1 if failure == 'lost_ack' else 0
            assert service.published.db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == expected
        finally:
            await service.stop()
        assert not service.thread.is_alive()

    try:
        asyncio.run(scenario())
    finally:
        db.close()


def test_authority_timeout_is_unavailable_and_cancels(tmp_path, monkeypatch):
    service, device, db = service_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(control, 'AUTHORITY_TIMEOUT', .15)
    cancelled = threading.Event()

    async def stuck():
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()

    service.backend.capabilities = stuck

    async def scenario():
        service.loop = asyncio.get_running_loop()
        service.loop_thread = threading.get_ident()
        service.state = 'running'
        start = time.monotonic()
        with pytest.raises(exports.ExportError, match='authority_unavailable'):
            await asyncio.to_thread(service.authorize, device, 's1', 'default')
        assert time.monotonic() - start < 1
        assert await asyncio.to_thread(cancelled.wait, 1)

    try:
        asyncio.run(scenario())
    finally:
        db.close()
