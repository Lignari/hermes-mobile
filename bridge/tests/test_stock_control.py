"""Unit tests for Phase H2 stock Hermes control channel client (stock_control.py)."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from pathlib import Path

import pytest

from hermes_mobile_bridge.stock_control import (
    StockControlError,
    home_hash,
    identify_gateway,
    mint_ticket,
    stock_pc_identity,
    validate_loopback_origin,
    windows_pipe_name,
)


def test_windows_pipe_name_matches_stock_hermes_hash(tmp_path):
    home = tmp_path / 'MyHermesHome'
    expected_hash = hashlib.sha256(
        os.path.normcase(str(home.expanduser().resolve(strict=False))).encode('utf-8')
    ).hexdigest()[:16]
    assert home_hash(home) == expected_hash
    assert windows_pipe_name(home) == rf'\\.\pipe\hermes-gateway-{expected_hash}'


def test_stock_pc_identity_is_deterministic_64_hex(tmp_path):
    pc1 = stock_pc_identity(tmp_path / 'hermes')
    pc2 = stock_pc_identity(str(tmp_path / 'hermes'))
    assert pc1 == pc2
    assert re.fullmatch(r'[0-9a-f]{64}', pc1) is not None


@pytest.mark.parametrize(
    'origin,expected',
    [
        ('http://127.0.0.1:8642', 'http://127.0.0.1:8642'),
        ('http://127.0.0.1:8642/', 'http://127.0.0.1:8642'),
        ('http://localhost:9000', 'http://localhost:9000'),
        ('http://[::1]:8642', 'http://[::1]:8642'),
    ],
)
def test_validate_loopback_origin_accepts_loopback_http(origin, expected):
    assert validate_loopback_origin(origin) == expected


@pytest.mark.parametrize(
    'bad_origin',
    [
        '',
        'https://127.0.0.1:8642',
        'http://0.0.0.0:8642',
        'http://100.64.0.10:8642',
        'http://example.com:8642',
        'http://127.0.0.1:8642/api',
        'http://127.0.0.1:8642?x=1',
        'http://user:pass@127.0.0.1:8642',
        'http://127.0.0.1',
    ],
)
def test_validate_loopback_origin_refuses_non_loopback_or_malformed(bad_origin):
    with pytest.raises(StockControlError):
        validate_loopback_origin(bad_origin)


def test_identify_and_mint_ticket_via_synthetic_transport(tmp_path):
    home = tmp_path / 'hermes'
    seen = []

    def fake_transport(_home: Path, req: dict, _timeout: float) -> dict:
        seen.append(req)
        if req['verb'] == 'identify':
            return {
                'ok': True,
                'protocol': 1,
                'id': 1,
                'result': {
                    'instance_id': 'gw-inst-1',
                    'runtime_protocol': 1,
                    'authority_epoch': 3,
                    'state': 'ready',
                    'api_origin': 'http://127.0.0.1:8642',
                    'served_profiles': [{'profile_id': str(home), 'home': str(home)}],
                    'capabilities': ['durable-admission-v1'],
                },
            }
        if req['verb'] == 'session-ticket':
            assert req['params']['instance_id'] == 'gw-inst-1'
            return {'ok': True, 'protocol': 1, 'id': 1, 'result': {'ticket': 'tk-abc123', 'expires_in_seconds': 30}}
        raise AssertionError(f'unexpected verb: {req}')

    ident = asyncio.run(identify_gateway(home, transport=fake_transport))
    assert ident['instance_id'] == 'gw-inst-1'
    assert ident['authority_epoch'] == 3
    assert ident['api_origin'] == 'http://127.0.0.1:8642'
    assert len(ident['served_profiles']) == 1

    tk = asyncio.run(
        mint_ticket(
            home,
            profile_id=str(home),
            instance_id='gw-inst-1',
            purpose='interactive',
            scope='host',
            transport=fake_transport,
        )
    )
    assert tk == {'ticket': 'tk-abc123', 'expires_in_seconds': 30}
    assert seen[1]['params']['scope'] == 'host'


@pytest.mark.parametrize(
    'bad_reply',
    [
        {'ok': False, 'protocol': 1},
        {'ok': True, 'protocol': 2, 'result': {}},
        {'ok': True, 'protocol': 1, 'result': {'runtime_protocol': 2, 'state': 'ready', 'instance_id': 'x', 'authority_epoch': 0, 'api_origin': 'http://127.0.0.1:8642'}},
        {'ok': True, 'protocol': 1, 'result': {'runtime_protocol': 1, 'state': 'starting', 'instance_id': 'x', 'authority_epoch': 0, 'api_origin': 'http://127.0.0.1:8642'}},
        {'ok': True, 'protocol': 1, 'result': {'runtime_protocol': 1, 'state': 'ready', 'instance_id': 'x', 'authority_epoch': 0, 'api_origin': 'http://192.168.1.5:8642'}},
    ],
)
def test_identify_gateway_rejects_invalid_or_unready_replies(tmp_path, bad_reply):
    with pytest.raises(StockControlError):
        asyncio.run(identify_gateway(tmp_path / 'h', transport=lambda _h, _r, _t: bad_reply))


def test_discover_live_hermes_homes_validates_hash_and_rejects_spoofed_or_unc(tmp_path, monkeypatch):
    import json
    import os
    from hermes_mobile_bridge import stock_control as sc

    real_home = tmp_path / 'HermesHome10'
    real_home.mkdir()
    good_hex = sc.home_hash(real_home)
    bad_hex = '0' * 16
    unc_hex = '1' * 16

    monkeypatch.setattr(sc.os, 'name', 'nt', raising=False)
    monkeypatch.setattr(
        os,
        'listdir',
        lambda _p: [
            f'hermes-gateway-{good_hex}',
            f'hermes-gateway-{bad_hex}',
            f'hermes-gateway-{unc_hex}',
            'unrelated-pipe',
        ],
    )

    def fake_pipe_req(pipe_path, _payload, timeout=1.5):
        if pipe_path.endswith(good_hex):
            return json.dumps({
                'ok': True,
                'protocol': 1,
                'result': {
                    'runtime_protocol': 1,
                    'state': 'ready',
                    'authority_epoch': 1,
                    'hermes_home': str(real_home),
                    'instance_id': 'inst-10',
                    'api_origin': 'http://127.0.0.1:18443',
                },
            }).encode('utf-8')
        if pipe_path.endswith(bad_hex):
            # Spoofed hermes_home whose hash does NOT match pipe suffix
            return json.dumps({
                'ok': True,
                'protocol': 1,
                'result': {
                    'runtime_protocol': 1,
                    'state': 'ready',
                    'authority_epoch': 1,
                    'hermes_home': str(real_home),
                    'instance_id': 'spoof',
                    'api_origin': 'http://127.0.0.1:18444',
                },
            }).encode('utf-8')
        return json.dumps({
            'ok': True,
            'protocol': 1,
            'result': {
                'runtime_protocol': 1,
                'state': 'ready',
                'authority_epoch': 1,
                'hermes_home': r'\\evil-server\share\hermes',
                'instance_id': 'unc',
                'api_origin': 'http://127.0.0.1:18445',
            },
        }).encode('utf-8')

    monkeypatch.setattr(sc, '_windows_pipe_request', fake_pipe_req)
    discovered = sc.discover_live_hermes_homes()
    assert len(discovered) == 1
    assert discovered[0]['hermes_home'] == sc.canonical_hermes_home(real_home)
    assert discovered[0]['api_origin'] == 'http://127.0.0.1:18443'


def test_setup_detect_default_hermes_dir_prefers_live_hermes_1_0(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    setup_path = Path(__file__).resolve().parents[2] / 'tools' / 'hermes_mobile_setup.py'
    spec = importlib.util.spec_from_file_location('hermes_mobile_setup_testmod', setup_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    live_home = tmp_path / 'LiveHermes10'
    live_home.mkdir()
    env_home = tmp_path / 'EnvHermes'
    env_home.mkdir()

    # Explicit HERMES_HOME takes precedence over auto-discovery
    monkeypatch.setenv('HERMES_HOME', str(env_home))
    monkeypatch.setattr(mod, '_discover_live_windows_hermes_home', lambda timeout=1.0: live_home)
    assert mod.detect_default_hermes_dir() == env_home

    # When HERMES_HOME is unset, single verified live Hermes 1.0 is discovered
    monkeypatch.delenv('HERMES_HOME', raising=False)
    assert mod.detect_default_hermes_dir() == live_home

    # Ambiguous multiple live installations raise AmbiguousHermesHomeError in strict mode (run_init)
    def _raise_ambig(timeout=1.0):
        raise mod.AmbiguousHermesHomeError('multiple')

    monkeypatch.setattr(mod, '_discover_live_windows_hermes_home', _raise_ambig)
    with pytest.raises(mod.AmbiguousHermesHomeError):
        mod.detect_default_hermes_dir(strict=True)
    # Unsafe explicit HERMES_HOME (mixed-slash UNC or traversal) rejected in strict mode
    monkeypatch.setenv('HERMES_HOME', '/\\evil\\share\\hermes')
    with pytest.raises(ValueError):
        mod.detect_default_hermes_dir(strict=True)


def test_discover_live_hermes_homes_r3_hardening(tmp_path, monkeypatch):
    """Foreign unavailable pipes must not starve probed<16; strict int protocol & mixed-slash UNC rejected."""
    import json
    import os

    from hermes_mobile_bridge import stock_control as sc

    if os.name != 'nt':
        pytest.skip('Windows named pipe discovery test')
    real_home = tmp_path / 'HermesR3'
    real_home.mkdir()
    good_hex = sc.home_hash(real_home)
    bad_proto_hex = '0' * 15 + '1'
    bad_origin_hex = '0' * 15 + '2'
    mixed_unc_hex = '0' * 15 + '3'
    foreign_pipes = [f'hermes-gateway-{i:016x}' for i in range(100, 120)]  # 20 inaccessible foreign pipes

    monkeypatch.setattr(
        os,
        'listdir',
        lambda _p: [
            *foreign_pipes,
            f'hermes-gateway-{bad_proto_hex}',
            f'hermes-gateway-{bad_origin_hex}',
            f'hermes-gateway-{mixed_unc_hex}',
            f'hermes-gateway-{good_hex}',
        ],
    )

    def fake_pipe_req(pipe_path, _payload, timeout=1.5):
        if any(pipe_path.endswith(fp) for fp in foreign_pipes):
            raise sc._PipeUnavailableError('access denied')
        if pipe_path.endswith(bad_proto_hex):
            # JSON true == 1 in Python, must be rejected by strict type(x) is int
            return json.dumps({
                'ok': True,
                'protocol': True,
                'result': {
                    'runtime_protocol': True,
                    'state': 'ready',
                    'authority_epoch': 1,
                    'hermes_home': str(real_home),
                    'instance_id': 'inst-bool',
                    'api_origin': 'http://127.0.0.1:18443',
                },
            }).encode('utf-8')
        if pipe_path.endswith(bad_origin_hex):
            # Malformed IPv6 URL that raises ValueError in urlsplit must NOT abort discovery
            return json.dumps({
                'ok': True,
                'protocol': 1,
                'result': {
                    'runtime_protocol': 1,
                    'state': 'ready',
                    'authority_epoch': 1,
                    'hermes_home': str(real_home),
                    'instance_id': 'inst-bad-url',
                    'api_origin': 'http://[::1',
                },
            }).encode('utf-8')
        if pipe_path.endswith(mixed_unc_hex):
            return json.dumps({
                'ok': True,
                'protocol': 1,
                'result': {
                    'runtime_protocol': 1,
                    'state': 'ready',
                    'authority_epoch': 1,
                    'hermes_home': '/\\evil-host\\share\\hermes',
                    'instance_id': 'inst-unc',
                    'api_origin': 'http://127.0.0.1:18444',
                },
            }).encode('utf-8')
        return json.dumps({
            'ok': True,
            'protocol': 1,
            'result': {
                'runtime_protocol': 1,
                'state': 'ready',
                'authority_epoch': 1,
                'hermes_home': str(real_home),
                'instance_id': 'inst-ok',
                'api_origin': 'http://127.0.0.1:18445',
            },
        }).encode('utf-8')

    monkeypatch.setattr(sc, '_windows_pipe_request', fake_pipe_req)
    discovered = sc.discover_live_hermes_homes()
    assert len(discovered) == 1
    assert discovered[0]['instance_id'] == 'inst-ok'
    assert discovered[0]['hermes_home'] == sc.canonical_hermes_home(real_home)


def test_r9_posix_stale_pointer_returns_absent(tmp_path, monkeypatch):
    """Verify R9-13: on POSIX, a stale gateway.sock.path pointing to a deleted socket returns 'absent'."""
    import hermes_mobile_bridge.stock_control as sc

    home = tmp_path / 'hermes_posix'
    home.mkdir()
    missing_sock = tmp_path / 'gone.sock'
    pointer = home / 'gateway.sock.path'
    pointer.write_text(str(missing_sock) + '\n', encoding='utf-8')

    orig_lstat = Path.lstat
    orig_fstat = os.fstat

    class FakeStat:
        def __init__(self, real_st, mode):
            self.st_mode = mode
            self.st_uid = 1000
            self.st_size = real_st.st_size
            self.st_dev = real_st.st_dev
            self.st_ino = real_st.st_ino

    def fake_lstat(self):
        st = orig_lstat(self)
        if self.name == 'gateway.sock.path':
            return FakeStat(st, 0o100600)
        return st

    def fake_fstat(fd):
        st = orig_fstat(fd)
        return FakeStat(st, 0o100600)

    monkeypatch.setattr(sc.os, 'geteuid', lambda: 1000, raising=False)
    monkeypatch.setattr(Path, 'lstat', fake_lstat)
    monkeypatch.setattr(sc.os, 'fstat', fake_fstat)

    assert sc._inspect_posix_socket_target(home) == ('absent', None)

    # R10-10: Invalid direct gateway.sock falls through to a valid private gateway.sock.path target
    direct_bad = home / 'gateway.sock'
    direct_bad.write_text('not-a-socket', encoding='utf-8')
    valid_sock = tmp_path / 'live.sock'
    valid_sock.write_text('', encoding='utf-8')
    pointer.write_text(str(valid_sock) + '\n', encoding='utf-8')

    def fake_lstat_fallback(self):
        st = orig_lstat(self)
        if self.name == 'gateway.sock':
            return FakeStat(st, 0o100644)  # regular file, wrong type/mode
        if self.name == 'gateway.sock.path':
            return FakeStat(st, 0o100600)
        if self.name == 'live.sock':
            return FakeStat(st, 0o140600)  # S_IFSOCK, private 0600
        return st

    monkeypatch.setattr(Path, 'lstat', fake_lstat_fallback)
    status, resolved = sc._inspect_posix_socket_target(home)
    assert status == 'socket'
    assert resolved == valid_sock
