"""Resource/retention regressions for review M1; never touch production data."""
import uuid

import pytest
from fastapi.testclient import TestClient
from test_api import SyntheticBackend

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


def test_staging_quota_ttl_delete_and_orphan_cleanup(tmp_path):
    store = Store(tmp_path / 'metadata.db')
    invite = store.invite()
    device = store.request_pairing(invite, 'test-phone')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invite)['access_token']
    root = tmp_path / 'files'
    payload = b'%PDF-1.7\n' + b'x' * 1000
    app = create_app(store, SyntheticBackend(), root, allow_loopback_http=True,
                     staging_quota_bytes=len(payload)*2, staging_quota_files=2,
                     staging_ttl_seconds=60)
    try:
        with TestClient(app, base_url='http://127.0.0.1',
                         headers={'Authorization': 'Bearer ' + token}) as client:
            def upload():
                return client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                    files={'file': ('test.pdf', payload, 'application/pdf')})
            first, second = upload(), upload()
            assert first.status_code == second.status_code == 200
            assert upload().status_code == 507
            assert len(list(root.iterdir())) == 2
            first_id = first.json()['artifact_id']
            assert client.delete('/mobile/v1/artifacts/' + first_id).status_code == 200
            assert client.get('/mobile/v1/artifacts/' + first_id).status_code == 404
            assert upload().status_code == 200
            with store.transaction() as db:
                db.execute('UPDATE artifacts SET created_at=0')
            assert client.get('/mobile/v1/artifacts/' + second.json()['artifact_id']).status_code == 404
            # Simulate an orphaned encrypted write after a process crash, not user material.
            orphan = root / str(uuid.uuid4())
            orphan.write_bytes(b'HMB1synthetic-orphan')
            import os
            os.utime(orphan, (0, 0))
            app.state.cleanup_staging()
            assert not orphan.exists()
            assert store.db.execute('SELECT COUNT(*) FROM artifacts').fetchone()[0] == 0
            assert not list(root.iterdir())
    finally:
        store.close()


@pytest.mark.parametrize('outcome', ['accepted', 'unknown'])
def test_retention_never_deletes_submitted_or_unknown_material(tmp_path, outcome):
    store = Store(tmp_path / 'metadata.db')
    invitation = store.invite()
    device = store.request_pairing(invitation, 'phone')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invitation)['access_token']
    backend = SyntheticBackend()
    async def capabilities():
        return {'configured': True, 'connected': True, 'attachments': True}
    backend.capabilities = capabilities
    if outcome == 'unknown':
        async def interrupted(*args):
            raise RuntimeError('Synthetic lost reply; no assertion about canonical execution')
        backend.submit = interrupted
    root = tmp_path / 'files'
    app = create_app(store, backend, root, allow_loopback_http=True,
                     staging_ttl_seconds=60)
    try:
        with TestClient(app, base_url='http://127.0.0.1',
                         headers={'Authorization': 'Bearer ' + token}) as client:
            png_data = (
                b'\x89PNG\r\n\x1a\n'
                + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
                + b'synthetic'
            )
            result = client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                files={'file': ('test.png', png_data, 'image/png')})
            identity = result.json()['artifact_id']
            accepted = client.post('/mobile/v1/sessions/s1/submissions', json={
                'submission_id': 'with-file', 'text': 'synthetic', 'attachments': [identity]})
            assert accepted.status_code == 200
            if outcome == 'accepted':
                assert accepted.json()['admission_id']
            else:
                assert accepted.json()['status'] == 'unknown'
            with store.transaction() as db:
                db.execute('UPDATE artifacts SET created_at=0')
            app.state.cleanup_staging()
            assert (root / identity).is_file()
            assert client.delete('/mobile/v1/artifacts/' + identity).status_code == 409
            store.revoke(device)
            app.state.cleanup_staging()
            assert (root / identity).is_file()
            assert store.db.execute('SELECT lifecycle FROM artifacts').fetchone()[0] == 'submitted'
    finally:
        store.close()
