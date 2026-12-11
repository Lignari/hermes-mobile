"""Pinned authority and one-shot lifecycle regressions for local publication."""
import asyncio
import sqlite3
import threading
import uuid
from types import SimpleNamespace

import pytest

from hermes_mobile_bridge import export_control as control
from hermes_mobile_bridge import exports


def service_fixture(tmp_path, monkeypatch, change=None):
    monkeypatch.setattr(exports, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(exports, 'SOURCE_ROOT', tmp_path / 'Exports')
    exports.SOURCE_ROOT.mkdir()
    device = str(uuid.uuid4())
    db = sqlite3.connect(':memory:', check_same_thread=False)
    db.execute('CREATE TABLE devices(id TEXT,profile TEXT,status TEXT)')
    db.execute('INSERT INTO devices VALUES(?,?,?)', (device, 'default', 'approved'))
    store = SimpleNamespace(profile='default', db=db, lock=threading.RLock())

    class Backend:
        _expected_runtime = ('owner', 'profile', 1)
        cap_calls = 0

        async def capabilities(self):
            self.cap_calls += 1
            if change == ('first' if self.cap_calls == 1 else 'last'):
                self._expected_runtime = ('changed', 'profile', 2)
            return dict(connected=True, session_authority=True, profile='default',
                        instance_id='owner', profile_id='profile', authority_epoch=1)

        async def list_sessions(self):
            if change == 'sessions':
                self._expected_runtime = ('changed', 'profile', 2)
            if change == 'stopping':
                service.stopping.set()
            return [{'session_id': 's1'}]

    service = control.LocalExportService(Backend(), store, tmp_path / 'ExportService')
    return service, device, db


def test_delayed_valid_authority_is_not_a_three_second_denial(tmp_path, monkeypatch):
    service, device, db = service_fixture(tmp_path, monkeypatch)
    capabilities = service.backend.capabilities
    sessions = service.backend.list_sessions

    async def delayed_caps():
        await asyncio.sleep(1.4)
        return await capabilities()

    async def delayed_sessions():
        await asyncio.sleep(2.4)
        return await sessions()

    service.backend.capabilities = delayed_caps
    service.backend.list_sessions = delayed_sessions

    async def scenario():
        service.loop = asyncio.get_running_loop()
        service.loop_thread = threading.get_ident()
        service.state = 'running'
        assert await asyncio.to_thread(service.authorize, device, 's1', 'default') is True

    try:
        asyncio.run(scenario())
    finally:
        db.close()


@pytest.mark.parametrize('change', ['first', 'sessions', 'last', 'stopping'])
def test_authority_change_during_any_await_is_rejected(tmp_path, monkeypatch, change):
    service, device, db = service_fixture(tmp_path, monkeypatch, change)
    try:
        assert asyncio.run(service._authorize(device, 's1', 'default')) is False
    finally:
        db.close()


def test_stop_before_start_is_terminal_not_a_dead_server_success(tmp_path, monkeypatch):
    service, _, db = service_fixture(tmp_path, monkeypatch)

    async def scenario():
        await service.stop()
        await service.stop()
        with pytest.raises(control.ControlError):
            await service.start()
        assert service.published is None
        assert service.thread is None

    try:
        asyncio.run(scenario())
    finally:
        db.close()


def test_failed_start_is_terminal_and_does_not_retry_privileged_setup(tmp_path, monkeypatch):
    service, _, db = service_fixture(tmp_path, monkeypatch)
    calls = []

    def denied(_):
        calls.append(True)
        raise OSError('synthetic startup failure')

    monkeypatch.setattr(control, '_private', denied)

    async def scenario():
        with pytest.raises((control.ControlError, OSError)):
            await service.start()
        with pytest.raises(control.ControlError):
            await service.start()
        await service.stop()
        await service.stop()
        assert len(calls) == 1
        assert service.published is None

    try:
        asyncio.run(scenario())
    finally:
        db.close()


@pytest.mark.parametrize('cancel_count', [1, 2])
def test_cancelled_constructor_worker_owns_and_closes_late_resources(
        tmp_path, monkeypatch, cancel_count):
    service, _, db = service_fixture(tmp_path, monkeypatch)
    constructor = exports.PublishedExports
    entered, release = threading.Event(), threading.Event()
    finished, closed = threading.Event(), threading.Event()
    objects = []

    def delayed_constructor(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        value = constructor(*args, **kwargs)
        real_close = value.close

        def tracked_close():
            real_close()
            closed.set()

        value.close = tracked_close
        objects.append(value)
        finished.set()
        return value

    monkeypatch.setattr(exports, 'PublishedExports', delayed_constructor)

    async def scenario():
        task = asyncio.create_task(service.start())
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            for _ in range(cancel_count):
                task.cancel()
            # Cancelling startup must not wait for an unreleased constructor.
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
            assert service.state == 'failed' and service.stopping.is_set()
            release.set()
            assert await asyncio.to_thread(finished.wait, 5)
            await service.stop()
            assert await asyncio.to_thread(closed.wait, 2), 'late constructor leaked its real resources'
            value = objects[0]
            assert value.closed and not value._pins._exit_callbacks
            with pytest.raises(sqlite3.ProgrammingError):
                value.db.execute('SELECT 1')
            assert service.published is None and service.handle is None and service.thread is None
            renamed = service.root.with_name('ExportService-released')
            service.root.rename(renamed)
            renamed.rename(service.root)
            with pytest.raises(control.ControlError):
                await service.start()
        finally:
            release.set()
            await asyncio.to_thread(finished.wait, 5)
            for value in objects:
                value.close()
            if not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            await service.stop()

    try:
        asyncio.run(scenario())
    finally:
        db.close()

