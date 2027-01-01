"""Disposable application configuration/stdio tests, not native startup proof."""
import asyncio
import errno
import io
import json
import socket
import threading
from types import SimpleNamespace

import pytest

from hermes_mobile_bridge import desktop_app


def configuration(tmp_path):
    for name in ('bridge/.venv/Scripts/python.exe', 'tools/desktop_port_server.py',
                 '.private/bridge/tls/server.crt', '.private/bridge/tls/server.key',
                 'desktop/gates.json'):
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'fixture, never executed or decoded')
    value = dict(version=1, profile='default', project_root=str(tmp_path),
        python_executable=str(tmp_path/'bridge/.venv/Scripts/python.exe'),
        server_script=str(tmp_path/'tools/desktop_port_server.py'),
        expected_profile_id='Canonical/Fixture-Home', hostname='fixture.example.ts.net',
        bind='100.64.0.10', port=8443, data_dir=str(tmp_path/'.private/bridge'),
        tls_cert=str(tmp_path/'.private/bridge/tls/server.crt'),
        tls_key=str(tmp_path/'.private/bridge/tls/server.key'),
        channel_gates_file=str(tmp_path/'desktop/gates.json'),
        voice_enabled=False, allow_mutations=True, allow_images=True, allow_local_exports=False)
    path = tmp_path/'desktop-app.json'
    path.write_text(json.dumps(value),encoding='utf-8')
    return path, value


def test_retired_push_fields_are_accepted_and_ignored_without_opening_files(tmp_path):
    path, value = configuration(tmp_path)
    value.update(fcm_project='old-project-1', fcm_credentials=str(tmp_path / 'missing' / 'key.json'))
    path.write_text(json.dumps(value), encoding='utf-8')
    config = desktop_app.load_config(path, project_root=tmp_path)
    assert config['hostname'] == value['hostname']
    value['fcm_project'] = 5
    path.write_text(json.dumps(value), encoding='utf-8')
    with pytest.raises(ValueError):
        desktop_app.load_config(path, project_root=tmp_path)


def test_configuration_is_literal_immutable_and_has_no_manual_incarnation(tmp_path):
    path, value = configuration(tmp_path)
    config = desktop_app.load_config(path, project_root=tmp_path)
    assert config['expected_profile_id'] == value['expected_profile_id']
    assert 'authority_epoch' not in config and 'expected_runtime' not in config
    with pytest.raises(TypeError):
        config['expected_profile_id'] = 'foreign'


@pytest.mark.parametrize('key,value', [('version',True),('profile','foreign'),
    ('expected_profile_id','bad\nhome'),('port',True),('voice_enabled','yes'),
    ('expected_runtime',{'authority_epoch':40}),('token','forbidden-fixture'),
    ('python_executable','relative.exe')])
def test_invalid_or_unrecognized_configuration_is_refused(tmp_path,key,value):
    path, config = configuration(tmp_path)
    config[key] = value
    path.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(ValueError):
        desktop_app.load_config(path, project_root=tmp_path)


def test_duplicate_fields_and_oversized_public_configuration_are_refused(tmp_path):
    path, _ = configuration(tmp_path)
    for raw in ('{"version":1,"version":1}', ' '*16385):
        path.write_text(raw,encoding='utf-8')
        with pytest.raises(ValueError):
            desktop_app.load_config(path, project_root=tmp_path)


def test_redirected_or_arbitrary_server_is_not_executed(tmp_path):
    path, config = configuration(tmp_path)
    config['server_script'] = str(tmp_path/'other.py')
    (tmp_path/'other.py').write_text('raise RuntimeError("never execute")',encoding='utf-8')
    path.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(ValueError):
        desktop_app.load_config(path, project_root=tmp_path)


def test_stdio_eof_and_exact_stop_only_request_this_server_shutdown():
    async def run(raw):
        server = SimpleNamespace(should_exit=False)
        thread = desktop_app.install_stdio_shutdown(server, asyncio.get_running_loop(),io.BytesIO(raw))
        for _ in range(100):
            if server.should_exit:
                break
            await asyncio.sleep(.001)
        assert server.should_exit is True
        assert thread.daemon is True  # cannot stall process exit if another stop path wins
    asyncio.run(run(b''))
    asyncio.run(run(b'stop\n'))


class _FakeSocket:
    def __init__(self, bind_results):
        self._bind_results = bind_results
        self.bound = None
        self.listening = False
        self.closed = False

    def setsockopt(self, *_args):
        return None

    def bind(self, addr):
        outcome = self._bind_results.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        self.bound = addr

    def listen(self, _backlog):
        self.listening = True

    def close(self):
        self.closed = True


def test_wait_and_bind_recovers_after_transient_dns_and_addrnotavail():
    dns_calls = []
    waiting_events = []
    bind_outcomes = [OSError(errno.EADDRNOTAVAIL, 'tailnet adapter not ready'), None]

    def fake_getaddrinfo(hostname, port, family):
        dns_calls.append((hostname, port, family))
        if len(dns_calls) == 1:
            raise socket.gaierror(11001, 'MagicDNS not ready')
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('100.64.0.10', port))]

    created = []

    def fake_socket(*_args):
        sock = _FakeSocket(bind_outcomes)
        created.append(sock)
        return sock

    sock = asyncio.run(
        desktop_app.wait_and_bind_tailnet_listener(
            'fixture.example.ts.net',
            '100.64.0.10',
            8443,
            timeout_seconds=2.0,
            retry_interval=0.01,
            on_waiting=waiting_events.append,
            getaddrinfo=fake_getaddrinfo,
            socket_factory=fake_socket,
        )
    )
    assert sock.bound == ('100.64.0.10', 8443)
    assert sock.listening is True
    assert len(dns_calls) == 3
    assert len(waiting_events) == 1
    assert created[0].closed is True


def test_wait_and_bind_fails_immediately_on_addrinuse():
    attempts = []

    def fake_getaddrinfo(_hostname, port, _family):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('100.64.0.10', port))]

    def fake_socket(*_args):
        attempts.append(1)
        return _FakeSocket([OSError(errno.EADDRINUSE, 'port already in use')])

    with pytest.raises(OSError) as exc_info:
        asyncio.run(
            desktop_app.wait_and_bind_tailnet_listener(
                'fixture.example.ts.net',
                '100.64.0.10',
                8443,
                timeout_seconds=2.0,
                retry_interval=0.01,
                getaddrinfo=fake_getaddrinfo,
                socket_factory=fake_socket,
            )
        )
    assert exc_info.value.errno == errno.EADDRINUSE
    assert len(attempts) == 1


def test_wait_and_bind_aborts_promptly_on_stop_event():
    stop_event = threading.Event()

    def fake_getaddrinfo(_hostname, _port, _family):
        stop_event.set()
        raise socket.gaierror(11001, 'not ready')

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            desktop_app.wait_and_bind_tailnet_listener(
                'fixture.example.ts.net',
                '100.64.0.10',
                8443,
                stop_event=stop_event,
                timeout_seconds=5.0,
                retry_interval=1.0,
                getaddrinfo=fake_getaddrinfo,
            )
        )


def test_wait_and_bind_fails_closed_on_persistent_dns_mismatch():
    def fake_getaddrinfo(_hostname, port, _family):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.50', port))]

    with pytest.raises(ValueError, match='tailnet name and explicit bind disagree'):
        asyncio.run(
            desktop_app.wait_and_bind_tailnet_listener(
                'fixture.example.ts.net',
                '100.64.0.10',
                8443,
                timeout_seconds=0.05,
                retry_interval=0.01,
                getaddrinfo=fake_getaddrinfo,
            )
        )


def test_stock_backend_mode_config_allows_omitting_channel_gates(tmp_path):
    path, value = configuration(tmp_path)
    value['backend_mode'] = 'stock'
    value.pop('channel_gates_file')
    path.write_text(json.dumps(value), encoding='utf-8')
    config = desktop_app.load_config(path, project_root=tmp_path)
    assert config['backend_mode'] == 'stock'
    assert 'channel_gates_file' not in config

    value['backend_mode'] = 'desktop_link'
    path.write_text(json.dumps(value), encoding='utf-8')
    with pytest.raises(ValueError):
        desktop_app.load_config(path, project_root=tmp_path)

    value['backend_mode'] = 'unknown_mode'
    path.write_text(json.dumps(value), encoding='utf-8')
    with pytest.raises(ValueError):
        desktop_app.load_config(path, project_root=tmp_path)


def test_windows_proactor_noise_filter_suppresses_10054_and_forwards_others():
    forwarded = []

    class FakeLoop:
        def __init__(self):
            self._handler = lambda _loop, ctx: forwarded.append(ctx)

        def get_exception_handler(self):
            return self._handler

        def set_exception_handler(self, fn):
            self._handler = fn

        def default_exception_handler(self, ctx):
            forwarded.append(('default', ctx))

    loop = FakeLoop()
    desktop_app._install_windows_proactor_noise_filter(loop)

    err_10054 = ConnectionResetError('peer reset')
    err_10054.winerror = 10054
    loop._handler(loop, {'exception': err_10054})
    assert forwarded == []

    other_err = RuntimeError('real bug')
    loop._handler(loop, {'exception': other_err})
    assert len(forwarded) == 1
    assert forwarded[0]['exception'] is other_err


def test_r9_cli_safe_app_config_rejects_oversized_and_accepts_valid(tmp_path):
    """Verify R9-15: _read_safe_app_config_json bounds file size and parses valid JSON."""
    from hermes_mobile_bridge.cli import _read_safe_app_config_json

    valid = tmp_path / 'desktop-app.json'
    valid.write_text(json.dumps({'expected_profile_id': 'Canonical/Fixture-Home'}), encoding='utf-8')
    parsed = _read_safe_app_config_json(valid)
    assert parsed is not None
    assert parsed['expected_profile_id'] == 'Canonical/Fixture-Home'

    oversized = tmp_path / 'huge.json'
    oversized.write_bytes(b' ' * 70000)
    assert _read_safe_app_config_json(oversized) is None


def test_r11_stdio_on_stop_callback_and_cli_no_auto_app_config(tmp_path):
    """Verify R11-03 (install_stdio_shutdown invokes on_stop) and R11-06 (--no-auto-app-config skips discovery)."""
    import io
    import threading
    from hermes_mobile_bridge.cli import _resolve_local_profiles_pc
    from hermes_mobile_bridge.desktop_app import install_stdio_shutdown

    async def run_stop():
        loop = asyncio.get_running_loop()
        called = asyncio.Event()
        stop_ev = threading.Event()
        t = install_stdio_shutdown(
            None,
            loop,
            io.BytesIO(b'stop\n'),
            stop_event=stop_ev,
            on_stop=called.set,
        )
        await asyncio.wait_for(called.wait(), timeout=2.0)
        t.join(timeout=2.0)
        assert stop_ev.is_set()

    asyncio.run(run_stop())

    pc_id = _resolve_local_profiles_pc(tmp_path / 'no_auto', 'default', allow_auto_app_config=False)
    assert len(pc_id) == 64
