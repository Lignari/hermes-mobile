"""L1: actual Windows pipe, DPAPI and authenticated ASGI binary flow.

The backend authority is explicitly synthetic; this is not a native-owner or
physical-device acceptance test. The PNG and WAV bytes are real fixture files.
"""
import hashlib
import io
import json
import struct
import wave
import zlib

from fastapi.testclient import TestClient

from hermes_mobile_bridge import export_cli, exports
from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.export_control import install_local_exports
from hermes_mobile_bridge.store import Store


def real_png():
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 1, 1, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b'\0\x20\x80\xc0\xff')) + chunk(b'IEND', b''))


def real_wav():
    target = io.BytesIO()
    with wave.open(target, 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b'\0\0' * 1600)
    return target.getvalue()


class FixtureBackend:
    _expected_runtime = ('fixture-owner', 'fixture-profile', 1)

    async def capabilities(self):
        return {'configured': True, 'connected': True, 'session_authority': True,
                'profile': 'default', 'instance_id': 'fixture-owner',
                'profile_id': 'fixture-profile', 'authority_epoch': 1}

    async def list_sessions(self):
        return [{'session_id': 's1', 'state': 'idle'}]

    async def snapshot(self, session_id):
        return {'session_id': session_id, 'messages': [], 'artifacts': []}

    async def close(self):
        pass


def test_real_local_cli_to_snapshot_and_binary_download(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(exports, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(exports, 'SOURCE_ROOT', tmp_path / 'Exports')
    exports.SOURCE_ROOT.mkdir()
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    invitation = store.invite()
    device = store.request_pairing(invitation, 'synthetic-device')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invitation)['access_token']
    backend = FixtureBackend()
    app = create_app(store, backend, tmp_path / 'staging', allow_loopback_http=True)
    service = install_local_exports(app, backend, store, tmp_path / 'ExportService')
    expected = {'picture.png': ('image/png', real_png()), 'sample.wav': ('audio/wav', real_wav())}
    try:
        with TestClient(app, base_url='http://127.0.0.1') as client:
            client.headers['Authorization'] = 'Bearer ' + token
            ids = set()
            for filename, (mime, data) in expected.items():
                (exports.SOURCE_ROOT / filename).write_bytes(data)
                args = ['--data-dir', str(service.root), '--profile', 'default',
                        '--device', device, '--session', 's1', '--file', filename,
                        '--sha256', hashlib.sha256(data).hexdigest(), '--confirm-owner-export']
                assert export_cli.main(args) == 0
                ref = json.loads(capsys.readouterr().out)
                ids.add(ref['artifact_id'])
                assert ref['hermes_accepted'] is False
                response = client.get('/mobile/v1/artifacts/' + ref['artifact_id'])
                assert response.status_code == 200
                assert response.content == data
                assert response.headers['content-type'].startswith(mime)
                assert response.headers['x-content-sha256'] == ref['sha256']
                assert response.headers['cache-control'] == 'no-store'
            snapshot = client.get('/mobile/v1/sessions/s1/snapshot').json()
            assert snapshot['messages'] == []
            assert {r['artifact_id'] for r in snapshot['artifacts']} == ids
            assert client.get('/mobile/v1/capabilities').json()['published_outputs'] is True
            store.revoke(device)
            assert client.get('/mobile/v1/artifacts/' + ref['artifact_id']).status_code == 401
            assert export_cli.main(args) == 2
    finally:
        store.close()
    assert service.thread is not None and not service.thread.is_alive()
