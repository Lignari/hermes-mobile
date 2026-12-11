import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest


def test_doctor_and_serve_fail_closed(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, '-m', 'hermes_mobile_bridge.cli',
                               '--data-dir', str(tmp_path), *args], capture_output=True, text=True)
    r = run('doctor')
    assert r.returncode == 0, r.stderr
    report = json.loads(r.stdout)
    assert report['backend_configured'] is False
    assert report['push_configured'] is True and report['push_transport'] == 'direct_ws'
    r = run('serve', '--host', '0.0.0.0')
    assert r.returncode != 0
    assert 'TLS' in r.stderr or 'tailnet' in r.stderr


def test_tls_accepts_explicit_tailnet_dns_san_not_arbitrary_names(tmp_path):
    from cryptography import x509
    from test_sockets import certificate

    from hermes_mobile_bridge.cli import validate_server
    cert, key = certificate(tmp_path, [x509.DNSName('desktop.synthetic.ts.net')])
    config = {'cert': str(cert), 'key': str(key), 'hostname': 'desktop.synthetic.ts.net'}
    validate_server('100.64.0.10', config)
    for hostname in ('different.synthetic.ts.net', 'localhost', 'public.example.com',
                     'desktop.synthetic.ts.net.evil.example', '*.synthetic.ts.net'):
        with pytest.raises(ValueError):
            validate_server('100.64.0.10', {**config, 'hostname': hostname})


def test_pair_cli_reports_actual_invitation_lifetime(tmp_path):
    run = subprocess.run([sys.executable, '-m', 'hermes_mobile_bridge.cli',
                          '--data-dir', str(tmp_path), 'pair'], capture_output=True, text=True)
    assert run.returncode == 0
    assert json.loads(run.stdout)['expires_in'] == 120


def test_backup_restore_metadata_and_profile_isolation(tmp_path):
    from hermes_mobile_bridge.store import Store
    s = Store(tmp_path / 'source.db')
    invite = s.invite()
    pair = s.request_pairing(invite, 'phone')
    s.approve_pairing(pair)
    token = s.poll_pairing(pair, invite)['access_token']
    s.backup(tmp_path / 'backup.db')
    restored = Store(tmp_path / 'backup.db')
    assert restored.authenticate(token) == pair
    assert restored.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    other = Store(tmp_path / 'source.db', profile='other')
    with pytest.raises(PermissionError):
        other.authenticate(token)
    assert s.db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    other.close()
    restored.close()
    s.close()
    with closing(sqlite3.connect(tmp_path / 'backup.db')) as db:
        assert db.execute('SELECT COUNT(*) FROM devices').fetchone()[0] == 1


def test_notification_hub_is_always_ready_and_payload_is_generic():
    from hermes_mobile_bridge.notifications import DirectNotificationHub, make_wake_payload
    hub = DirectNotificationHub()
    assert hub.configured
    assert make_wake_payload('approval') == {'wake': '1'}
    with pytest.raises(ValueError):
        make_wake_payload('private conversation')


@pytest.mark.parametrize('event', ['approval', 'input', 'completed', 'failed', 'unknown'])
@pytest.mark.parametrize('request_ref', [None, 'a' * 64])
def test_wake_payload_is_content_free(event, request_ref):
    from hermes_mobile_bridge.notifications import make_wake_payload

    data = {'wake': '1'}
    if request_ref is not None:
        data['request_ref'] = request_ref
    assert make_wake_payload(event, request_ref=request_ref) == data
    assert make_wake_payload(event, request_ref, kind=event, seq=7) == {**data, 'kind': event, 'seq': 7}


def test_hub_buffers_a_bounded_backlog_and_expires_it(monkeypatch):
    import asyncio
    import time

    from hermes_mobile_bridge import notifications as module

    hub = module.DirectNotificationHub()
    first = hub.publish('dev', 'approval', 'b' * 64, kind='approval')
    assert first['accepted'] and first['delivered_live'] is False

    async def snapshot(since):
        backlog, _queue, unsubscribe = hub.subscribe('dev', since=since)
        unsubscribe()
        return backlog

    assert [p['request_ref'] for p in asyncio.run(snapshot(0))] == ['b' * 64]
    assert asyncio.run(snapshot(first['seq'])) == []
    for _ in range(module.MAX_BUFFER_PER_DEVICE + 8):
        hub.publish('dev', 'completed', kind='completed')
    assert len(asyncio.run(snapshot(0))) == module.MAX_BUFFER_PER_DEVICE
    real = time.monotonic
    monkeypatch.setattr(module.time, 'monotonic', lambda: real() + module.EVENT_TTL_SECONDS + 1)
    assert asyncio.run(snapshot(0)) == []


def test_dpapi_tamper_rejected():
    from hermes_mobile_bridge.secrets import protect
    encoded = protect(b'synthetic-secret')
    assert protect(encoded, decrypt=True) == b'synthetic-secret'
    with pytest.raises(OSError):
        protect(encoded[:-2] + b'xx', decrypt=True)
