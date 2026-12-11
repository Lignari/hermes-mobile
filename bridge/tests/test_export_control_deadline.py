"""One receive deadline covers both readiness and frame transfer."""
from types import SimpleNamespace

import pytest

from hermes_mobile_bridge import export_control as control


@pytest.mark.parametrize('budget,poll_delay', [(1.0, 0.75), (63.0, 60.5)])
def test_receive_shares_deadline_between_poll_and_frame(monkeypatch, budget, poll_delay):
    clock = SimpleNamespace(now=100.0)
    io_budgets = []
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    class Connection:
        def poll(self, timeout):
            assert timeout == budget
            clock.now += poll_delay
            return True

        def recv_bytes(self, limit):
            assert limit == control.MAX_JSON
            return b'frame'

    def io(connection, operation, timeout=control.TIMEOUT):
        io_budgets.append(timeout)
        return operation()

    monkeypatch.setattr(control, '_io', io)
    assert control._receive(Connection(), budget) == b'frame'
    assert io_budgets == [pytest.approx(min(control.TIMEOUT, budget - poll_delay))]


def test_receive_rejects_frame_completed_after_deadline(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    class Connection:
        def poll(self, timeout):
            return True

        def recv_bytes(self, limit):
            clock.now += 2.0
            return b'late frame'

    monkeypatch.setattr(control, '_io', lambda connection, operation, timeout: operation())
    with pytest.raises(control.ControlError):
        control._receive(Connection(), 1.0)


def test_authenticated_ack_rejects_completion_after_short_frame_limit(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    class Connection:
        def poll(self, timeout):
            assert timeout == control.OPERATION_TIMEOUT + control.TIMEOUT
            return True

        def recv_bytes(self, limit):
            assert limit == control.MAX_JSON
            clock.now += control.TIMEOUT + 0.25
            return b'late authenticated frame'

    def cancellation_races_with_completion(connection, operation, timeout):
        assert timeout == control.TIMEOUT
        return operation()

    monkeypatch.setattr(control, '_io', cancellation_races_with_completion)
    with pytest.raises(control.ControlError):
        control._receive(Connection(), control.OPERATION_TIMEOUT + control.TIMEOUT)


@pytest.mark.parametrize('budget,poll_delay,frame_budget', [
    (63.0, 10.0, 3.0),  # Long valid ACK poll; short frame cap wins.
    (63.0, 61.0, 2.0),  # Remaining overall budget wins.
])
@pytest.mark.parametrize('offset', [-0.001, 0.0, 0.001])
def test_receive_enforces_effective_frame_deadline_boundary(
        monkeypatch, budget, poll_delay, frame_budget, offset):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    class Connection:
        def poll(self, timeout):
            assert timeout == budget
            clock.now += poll_delay
            return True

        def recv_bytes(self, limit):
            assert limit == control.MAX_JSON
            clock.now += frame_budget + offset
            return b'frame'

    def cancellation_races_with_completion(connection, operation, timeout):
        assert timeout == pytest.approx(frame_budget)
        return operation()

    monkeypatch.setattr(control, '_io', cancellation_races_with_completion)
    if offset < 0:
        assert control._receive(Connection(), budget) == b'frame'
    else:
        with pytest.raises(control.ControlError):
            control._receive(Connection(), budget)


@pytest.mark.parametrize('ready', [False, True])
def test_receive_never_reads_when_poll_exhausts_budget(monkeypatch, ready):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    class Connection:
        def poll(self, timeout):
            clock.now += timeout
            return ready

    def forbidden_io(*args, **kwargs):
        pytest.fail('frame I/O cannot start after the receive deadline')

    monkeypatch.setattr(control, '_io', forbidden_io)
    with pytest.raises(control.ControlError):
        control._receive(Connection(), 1.0)
