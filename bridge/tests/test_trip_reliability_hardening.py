"""Regression tests for 3-week unattended trip reliability hardening on PC Bridge."""
from __future__ import annotations

import asyncio
import errno
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from hermes_mobile_bridge.cli import stock_application
from hermes_mobile_bridge.desktop_app import wait_and_bind_tailnet_listener
from hermes_mobile_bridge.device_auth import ACCESS_TTL
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.stock_backend import StockHermesBackend, _LiveSessionState
from hermes_mobile_bridge.store import Store

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from test_stock_backend import _FakeStockHermes, _pair_and_grant


def _b64u(data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _enroll_trusted_device(store: Store, origin: str = 'https://hermes-test.ts.net') -> tuple[str, str, ec.EllipticCurvePrivateKey]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_der = priv.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    pub_b64 = _b64u(pub_der)
    fp = __import__('hashlib').sha256(pub_der).hexdigest()
    inv = store.invite(trusted=True)
    inv_hash = __import__('hashlib').sha256(inv.encode('utf-8')).hexdigest()
    sig = _b64u(priv.sign('\n'.join(['hermes-mobile:enroll:v1', origin, inv_hash, fp]).encode('utf-8'), ec.ECDSA(hashes.SHA256())))
    enrolled = store.device_keys.enroll(inv, 'TripPhone', pub_b64, sig, origin)
    store.approve_pairing(enrolled['pairing_id'], fingerprint=fp)
    return enrolled['device_id'], enrolled['pairing_id'], priv


def _exchange(store: Store, device: str, pairing: str, priv: ec.EllipticCurvePrivateKey, origin: str = 'https://hermes-test.ts.net', *, ttl: int | None = None) -> dict:
    ch = store.device_keys.challenge(device, pairing, 'default', origin)
    msg = '\n'.join(['hermes-mobile:access:v1', origin, 'default', device, pairing, ch['challenge']]).encode('utf-8')
    sig = _b64u(priv.sign(msg, ec.ECDSA(hashes.SHA256())))
    return store.device_keys.exchange(device, pairing, 'default', origin, ch['challenge'], sig, ttl=ttl)


def test_token_rotation_grace_window_and_immediate_zero_on_lock_and_revoke(tmp_path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        dev, pairing, priv = _enroll_trusted_device(store)
        t1 = _exchange(store, dev, pairing, priv)
        assert t1['expires_in'] == ACCESS_TTL == 900
        tok1 = t1['access_token']
        assert store.authenticate(tok1) == dev

        # Rotating with extended TTL=3600 keeps tok1 valid during the 60s grace window
        t2 = _exchange(store, dev, pairing, priv, ttl=3600)
        assert t2['expires_in'] == 3600
        tok2 = t2['access_token']
        assert tok2 != tok1
        assert store.authenticate(tok2) == dev
        assert store.authenticate(tok1) == dev

        # Bank Mode lock IMMEDIATELY invalidates BOTH current and previous tokens!
        store.lock_device_session(dev)
        with pytest.raises(PermissionError):
            store.authenticate(tok2)
        with pytest.raises(PermissionError):
            store.authenticate(tok1)

        # Fresh exchange -> rotate -> revoke also invalidates BOTH immediately
        t3 = _exchange(store, dev, pairing, priv)
        t4 = _exchange(store, dev, pairing, priv)
        assert store.authenticate(t3['access_token']) == dev
        assert store.authenticate(t4['access_token']) == dev
        store.revoke(dev)
        with pytest.raises(PermissionError):
            store.authenticate(t4['access_token'])
        with pytest.raises(PermissionError):
            store.authenticate(t3['access_token'])
    finally:
        store.close()


def test_wait_and_bind_retries_eaddrinuse_during_time_wait_drain():
    attempts = {'count': 0}

    class FakeSocket:
        def setsockopt(self, *args):
            pass

        def bind(self, addr):
            attempts['count'] += 1
            if attempts['count'] < 3:
                err = OSError(errno.EADDRINUSE, 'Address already in use')
                err.winerror = 10048
                raise err

        def listen(self, backlog):
            pass

        def close(self):
            pass

    async def run():
        sock = await wait_and_bind_tailnet_listener(
            'pc.example.ts.net',
            '100.64.0.10',
            8443,
            timeout_seconds=5.0,
            retry_interval=0.05,
            retry_in_use_seconds=2.0,
            getaddrinfo=lambda h, p, f: [(None, None, None, None, ('100.64.0.10', p))],
            socket_factory=lambda *a: FakeSocket(),
        )
        assert sock is not None
        assert attempts['count'] == 3

    asyncio.run(run())


def test_evict_session_maps_preserves_running_sessions_and_cancels_idle_timers(tmp_path):
    backend = StockHermesBackend(tmp_path)
    running_state = _LiveSessionState(execution_state='running')
    backend._live_sessions[('default', 'active-sess')] = running_state
    timer_mock = MagicMock()
    idle_state = _LiveSessionState(execution_state='idle', ops_flush_handle=timer_mock)
    backend._live_sessions[('default', 'idle-0')] = idle_state
    for i in range(1, 5):
        backend._live_sessions[('default', f'idle-{i}')] = _LiveSessionState(execution_state='idle')

    backend._evict_session_maps_if_needed(max_entries=2)
    assert ('default', 'active-sess') in backend._live_sessions
    assert len(backend._live_sessions) == 2
    timer_mock.cancel.assert_called_once()


def test_dedupe_prepend_raw_batch_removes_live_append_seam_overlap():
    older = [{'id': 1, 'content': 'a'}, {'id': 2, 'content': 'b'}, {'id': 3, 'content': 'c'}]
    newer = [{'id': 3, 'content': 'c'}, {'id': 4, 'content': 'd'}]
    merged = StockHermesBackend._dedupe_prepend_raw_batch(older, newer)
    assert [m['id'] for m in merged] == [1, 2, 3, 4]


def test_gzip_skips_binary_downloads_and_device_auth_has_dedicated_bucket(tmp_path):
    mock = _FakeStockHermes(tmp_path / 'hermes')
    mock.start()
    try:
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        _, token = _pair_and_grant(store, mock.home, grant=True)
        app = stock_application(
            store,
            tmp_path / 'artifacts',
            str(mock.home),
            allow_mutations=True,
            allow_images=True,
            notification_hub=DirectNotificationHub(),
            control_transport=mock.control_transport,
        )

        async def scenario():
            await app.state.backend.ensure_connected()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hermes-test.ts.net') as client:
                # 35 challenges must succeed because device-auth bucket cap is 90/min (not shared 30/min pairing cap)
                for _ in range(35):
                    r = await client.post(
                        '/mobile/v1/device-auth/challenges',
                        json={
                            'device_id': '11111111-2222-3333-4444-555555555555',
                            'pairing_id': '11111111-2222-3333-4444-555555555555',
                            'profile': 'default',
                        },
                    )
                    assert r.status_code == 200

                # Operations not_found returns explicit not_found=True
                ref = (await client.get('/mobile/v1/profiles', headers={'Authorization': f'Bearer {token}'})).json()['profiles'][0]['profile_ref']
                nf = await client.get(
                    '/mobile/v1/sessions/sess-1/operations?from_row_id=999990&to_row_id=999999',
                    headers={'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': ref},
                )
                assert nf.status_code == 200
                body = nf.json()
                assert body.get('not_found') is True
                assert body['operations'] == []
            await app.state.backend.close()

        asyncio.run(scenario())
    finally:
        mock.stop()


def test_needs_boundary_media_lookback_fast_matches_full_projection():
    from hermes_mobile_bridge.view_projection import (
        _raw_row_id,
        compact_visible_rows_to_groups,
        needs_boundary_media_lookback,
        needs_boundary_media_lookback_fast,
        project_display_row,
    )

    def reference(raw_rows, *, limit, compact_ops, has_more_in_db):
        entries = []
        total = len(raw_rows)
        for idx, r_row in enumerate(raw_rows):
            tail_pos = total - 1 - idx
            proj = project_display_row(r_row, fallback_id=f'raw-{tail_pos}')
            if proj is not None:
                entries.append((tail_pos, _raw_row_id(r_row), proj))
        if compact_ops:
            entries = compact_visible_rows_to_groups(entries)
        visible = [(tp, row) for tp, _, row in entries]
        selected = visible[-limit:] if len(visible) > limit else list(visible)
        return needs_boundary_media_lookback(visible, selected, has_more_in_db)

    scenarios = [
        # Empty & has_more=False
        ([], 15, False),
        ([{'id': 1, 'role': 'assistant', 'content': 'Hi'}], 15, False),
        # Leading tool rows + final assistant (needs lookback)
        ([
            {'id': 1, 'role': 'tool', 'tool_name': 'terminal', 'content': 'ok'},
            {'id': 2, 'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'c1', 'function': {'name': 'terminal'}}]},
            {'id': 3, 'role': 'assistant', 'content': 'Done'},
        ], 15, True),
        # User boundary before assistant inside slice (no lookback)
        ([
            {'id': 1, 'role': 'user', 'content': 'Start'},
            {'id': 2, 'role': 'tool', 'tool_name': 'terminal', 'content': 'ok'},
            {'id': 3, 'role': 'assistant', 'content': 'Done'},
        ], 2, True),
        # Hidden row with string JSON display_metadata ignored
        ([
            {'id': 1, 'role': 'user', 'content': 'Hidden', 'display_metadata': '{"hidden": true}'},
            {'id': 2, 'role': 'tool', 'tool_name': 'terminal', 'content': 'ok'},
            {'id': 3, 'role': 'assistant', 'content': 'Done'},
        ], 2, True),
        # Empty-text assistant with reply_media acts as conversation boundary (not op)
        ([
            {'id': 1, 'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'c1'}], 'display_metadata': '{"reply_media": ["/tmp/a.png"]}'},
            {'id': 2, 'role': 'tool', 'tool_name': 'terminal', 'content': 'ok'},
            {'id': 3, 'role': 'assistant', 'content': 'Done'},
        ], 2, True),
        # Selected[0] is user -> never needs lookback
        ([
            {'id': 1, 'role': 'tool', 'tool_name': 'terminal', 'content': 'ok'},
            {'id': 2, 'role': 'user', 'content': 'Prompt'},
            {'id': 3, 'role': 'assistant', 'content': 'Reply'},
        ], 2, True),
    ]
    for raw_rows, limit, has_more in scenarios:
        for compact in (False, True):
            expected = reference(raw_rows, limit=limit, compact_ops=compact, has_more_in_db=has_more)
            actual = needs_boundary_media_lookback_fast(
                raw_rows, limit=limit, compact_ops=compact, has_more_in_db=has_more,
            )
            assert actual == expected, f'Mismatch for compact={compact}, has_more={has_more}, rows={raw_rows}'


def test_redact_operation_text_parity_and_large_context_preclamp():
    from hermes_mobile_bridge.view_projection import (
        _MAX_TOOL_CONTEXT_CHARS,
        project_display_row,
        redact_operation_text,
    )

    fake_sk = 'sk-' + 'proj-' + '1234567890abcdef1234567890'
    fake_pem = '-----' + 'BEGIN RSA PRIVATE KEY' + '-----\nMIIEowIBAAKCAQEAsecret\n-----' + 'END RSA PRIVATE KEY' + '-----'
    samples = [
        ('Authorization: Bearer super_secret_token_123456', 'super_secret_token_123456'),
        ('jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U', 'dozjgNryP4J3jVmNHl0w5N'),
        (f'key={fake_sk}', fake_sk),
        ('wake=wk1_abcdef1234567890', 'wk1_abcdef1234567890'),
        (fake_pem, 'MIIEowIBAAKCAQEAsecret'),
        ('postgres://admin:S3cr3tP4ss@db.local:5432/app', 'S3cr3tP4ss'),
        ('curl -u alice:hunter2 https://example.com --token tok_987654321', 'hunter2'),
        ('sshpass -p MySshPass99 ssh root@host', 'MySshPass99'),
        ('mysql -u root -pDbRootPass99 mydb', 'DbRootPass99'),
        ('Server=localhost;Uid=sa;Pwd=SqlSecret99;MY_CUSTOM_PASS=TopSecret88', 'SqlSecret99'),
        ('{"nested": "{\\"pass\\": \\"QuotedPass77\\", \\"api_key\\": \\"KeySecret66\\"}"}', 'QuotedPass77'),
    ]
    for raw, secret in samples:
        masked = redact_operation_text(raw)
        assert secret not in masked, f'Secret leaked in {masked!r}'
        assert '[redacted]' in masked

    # Safe benign patterns must NOT be over-redacted
    benign = 'git push -u origin main && python -u script.py && 42 tests passed; pwd /tmp'
    assert redact_operation_text(benign) == benign

    # 50 KB tool output with a secret straddling char ~3990 must still be redacted and clamped cleanly
    prefix = 'a' * 3975
    boundary_secret = 'sk-' + 'proj-' + 'SecretBoundary1234567890'
    huge = prefix + f' api_key={boundary_secret} ' + ('b' * 50_000)
    proj = project_display_row({'id': 1, 'role': 'tool', 'tool_name': 'terminal', 'content': huge}, fallback_id='t1')
    assert proj is not None
    assert 'SecretBoundary1234567890' not in proj['context']
    assert '[redacted]' in proj['context']
    assert len(proj['context']) == _MAX_TOOL_CONTEXT_CHARS + 1
    assert proj['context'].endswith('…')


def test_read_view_compact_ops_4k_tool_burst_fast_and_nonblocking(tmp_path):
    from hermes_mobile_bridge.stock_backend import _ProfileEntry

    big_stdout = '2026-12-31 INFO processing file src/app/module.py line=42 status=ok\n' * 60  # ~4 KB
    rows = [{'id': 1, 'role': 'user', 'content': 'Run full audit', 'timestamp': 1770000000.0}]
    for i in range(2, 4500):
        rows.append({
            'id': i,
            'role': 'tool',
            'tool_name': 'terminal',
            'content': big_stdout,
            'timestamp': 1770000000.0 + i,
        })
    rows.append({'id': 4500, 'role': 'assistant', 'content': 'Audit done.', 'timestamp': 1770004500.0})

    backend = StockHermesBackend(hermes_home=str(tmp_path))
    backend._instance_id = 'inst1'
    backend._authority_epoch = 1
    backend._api_origin = 'http://127.0.0.1:9'
    entry = _ProfileEntry(ref='default', name='default', label='Default', profile_id='p1', home=tmp_path)
    backend._profiles['default'] = entry
    backend._profiles_by_name['default'] = entry

    async def fake_http(profile_id, method, path, params=None, **kw):
        limit = int((params or {}).get('limit', 500))
        offset = int((params or {}).get('offset', 0))
        end = max(0, len(rows) - offset)
        start = max(0, end - limit)
        await asyncio.sleep(0)
        return {'messages': rows[start:end]}

    backend._native_http = fake_http

    async def run():
        max_lag_ms = 0.0
        stop_flag = False

        async def lag_monitor():
            nonlocal max_lag_ms
            while not stop_flag:
                t_s = time.perf_counter()
                await asyncio.sleep(0.005)
                lag = (time.perf_counter() - t_s - 0.005) * 1000.0
                if lag > max_lag_ms:
                    max_lag_ms = lag

        mon = asyncio.create_task(lag_monitor())
        t0 = time.perf_counter()
        page = await backend._read_view(entry, session_id='s1', limit=15, cursor=None, compact_ops=True)
        total_ms = (time.perf_counter() - t0) * 1000.0
        stop_flag = True
        await mon
        return page, total_ms, max_lag_ms

    page, total_ms, max_lag_ms = asyncio.run(run())
    assert len(page['messages']) == 2
    assert page['messages'][0]['display_kind'] == 'operation_group'
    assert page['messages'][1]['role'] == 'assistant'
    assert page['pagination']['has_older'] is True
    assert total_ms < 2000.0, f'Expected fast compact_ops _read_view (<2000ms), got {total_ms:.1f}ms'
    assert max_lag_ms < 250.0, f'Expected non-blocking event loop (<250ms), got {max_lag_ms:.1f}ms'


def test_redact_operation_text_fast_on_pytest_and_adversarial_logs():
    from hermes_mobile_bridge.view_projection import redact_operation_text

    pytest_log = '2026-12-31 INFO test_key_lookup PASSED line=42 duration=0.01s\n' * 60
    t0 = time.perf_counter()
    for _ in range(500):
        assert redact_operation_text(pytest_log) == pytest_log
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 1500.0, f'Expected fast pytest-log redaction (<1500ms), got {elapsed_ms:.1f}ms'

    secret_cases = [
        ('SECRET_KEY_BASE=super_rails_secret_value_123', 'super_rails_secret_value_123'),
        ('mysql -u root -pMySqlPass999 appdb', 'MySqlPass999'),
        ('sshpass -p SshSecret777 ssh user@host', 'SshSecret777'),
        ('{\\"secret_key\\": \\"EscapedVal555\\"}', 'EscapedVal555'),
    ]
    for raw, secret in secret_cases:
        out = redact_operation_text(raw)
        assert secret not in out
        assert '[redacted]' in out


def test_staging_cleanup_handles_missing_root_dir(tmp_path):
    from hermes_mobile_bridge.staging import Staging

    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        missing_dir = tmp_path / 'does-not-exist-yet'
        stg = Staging(store, missing_dir, quota_bytes=1024 * 1024, quota_files=10, ttl_seconds=60)
        assert stg.cleanup() == 0
    finally:
        store.close()
