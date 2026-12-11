"""HTTP seam tests: explicit PC publications, not native-output or phone evidence."""
import hashlib
import threading

import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


class Backend:
    event_thread = None
    _expected_runtime = ('fixture', 'profile', 1)

    async def capabilities(self):
        return {'configured': True, 'connected': True, 'submissions': True,
                'session_authority': True, 'profile': 'default',
                'instance_id': 'fixture', 'profile_id': 'profile', 'authority_epoch': 1}

    async def list_sessions(self):
        return [{'session_id': 's1', 'state': 'idle'}]

    async def snapshot(self, session_id):
        self.event_thread = threading.get_ident()
        return {'session_id': session_id, 'messages': [], 'artifacts': []}

    async def close(self):
        pass


class PublishedFixture:
    def __init__(self, device):
        self.device = device
        self.data = b'published document fixture'
        self.ref = {'artifact_id': 'exp_' + 'a' * 32, 'session_id': 's1',
                    'display_name': 'wynik.txt', 'mime': 'text/plain',
                    'size': len(self.data), 'sha256': hashlib.sha256(self.data).hexdigest(),
                    'status': 'published_local', 'hermes_accepted': False}
        self.worker_threads = []

    def list_for(self, device, session):
        assert device == self.device and session == 's1'
        self.worker_threads.append(threading.get_ident())
        return [dict(self.ref)]

    def read(self, identity, device):
        assert identity == self.ref['artifact_id'] and device == self.device
        self.worker_threads.append(threading.get_ident())
        return dict(self.ref), self.data


@pytest.fixture
def publication(tmp_path):
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    invitation = store.invite()
    device = store.request_pairing(invitation, 'fixture')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invitation)['access_token']
    backend = Backend()
    published = PublishedFixture(device)
    app = create_app(store, backend, tmp_path / 'staging', allow_loopback_http=True)
    app.state.published_exports = published
    with TestClient(app, base_url='http://127.0.0.1') as client:
        client.headers['Authorization'] = 'Bearer ' + token
        yield client, published, backend, store, device
    store.close()


@pytest.mark.parametrize('status', ['authority_unavailable', 'session_forbidden', 'unavailable'])
def test_canonical_chat_survives_optional_publisher_failure(publication, status):
    from hermes_mobile_bridge.exports import ExportError
    client, pub, backend, _, _ = publication

    async def canonical_snapshot(identity):
        return {'session_id': identity, 'messages': [{'role': 'assistant',
                'text': 'canonical fixture response'}], 'artifacts': []}

    backend.snapshot = canonical_snapshot

    def unavailable(*args):
        raise ExportError(status)

    pub.list_for = unavailable
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == 200
    assert response.json()['messages'] == [{'role': 'assistant',
                                           'text': 'canonical fixture response'}]
    assert response.json()['artifacts'] == []
    assert response.json()['published_index_status'] == 'unavailable'
    assert status.encode() not in response.content or status == 'unavailable'


@pytest.mark.parametrize('change,expected', [
    ('revoke', 401), ('expiry', 401), ('profile', 403), ('runtime', 403),
    ('membership', 404), ('offline', 503), ('truthy', 503)])
@pytest.mark.parametrize('index_ok', [False, True])
def test_snapshot_never_swallows_whole_session_authority_loss(publication, change, expected,
                                                           index_ok):
    from hermes_mobile_bridge.exports import ExportError
    client, pub, backend, store, device = publication

    def index(*args):
        if change == 'revoke':
            store.revoke(device)
        elif change == 'expiry':
            with store.transaction() as db:
                db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))
        elif change == 'profile':
            store._profile = 'foreign'
        elif change == 'runtime':
            backend._expected_runtime = ('changed', 'profile', 2)
        elif change == 'membership':
            async def missing():
                return []
            backend.list_sessions = missing
        else:
            async def bad_caps():
                return {'connected': False if change == 'offline' else 1,
                        'session_authority': True, 'profile': 'default',
                        'instance_id': 'fixture', 'profile_id': 'profile', 'authority_epoch': 1}
            backend.capabilities = bad_caps
        if not index_ok:
            raise ExportError('authority_unavailable')
        return [pub.ref]

    pub.list_for = index
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == expected
    assert 'messages' not in response.json() and pub.ref['artifact_id'] not in response.text


@pytest.mark.parametrize('stage', ['first', 'sessions', 'last'])
def test_snapshot_runtime_race_after_each_recheck_await(publication, stage):
    client, pub, backend, _, _ = publication
    caps, sessions = backend.capabilities, backend.list_sessions
    calls = []

    async def cap():
        calls.append('cap')
        value = await caps()
        if stage == ('first' if len(calls) == 1 else 'last'):
            backend._expected_runtime = ('changed', 'profile', 2)
        return value

    async def listing():
        value = await sessions()
        if stage == 'sessions':
            backend._expected_runtime = ('changed', 'profile', 2)
        return value

    def index(*args):
        backend.capabilities = cap
        backend.list_sessions = listing
        return []

    pub.list_for = index
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == 403
    assert 'messages' not in response.json()


def test_publisher_failure_does_not_leak_exception_details(publication):
    client, pub, _, _, _ = publication

    def failed(*args):
        raise OSError('C:/private/secret token=synthetic-secret')

    pub.list_for = failed
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == 200
    assert response.json() == {'session_id': 's1', 'messages': [], 'artifacts': [],
                               'published_index_status': 'unavailable'}


def test_snapshot_lists_published_refs_on_worker_without_fake_messages(publication):
    client, pub, backend, _, _ = publication
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == 200
    assert response.json()['artifacts'] == [pub.ref]
    assert response.json()['messages'] == []
    assert pub.worker_threads and all(t != backend.event_thread for t in pub.worker_threads)


def test_published_download_returns_exact_hash_and_mime(publication):
    client, pub, _, _, _ = publication
    response = client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id'])
    assert response.status_code == 200
    assert response.content == pub.data
    assert response.headers['x-content-sha256'] == pub.ref['sha256']
    assert response.headers['content-type'].startswith('text/plain')
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['cache-control'] == 'no-store'


def test_published_read_requires_current_session_membership(publication):
    client, pub, _, _, _ = publication
    pub.ref['session_id'] = 'not-visible'
    response = client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id'])
    assert response.status_code == 404
    assert pub.data not in response.content


def test_published_routes_do_not_bypass_auth_or_revoke(publication):
    client, pub, _, store, device = publication
    client.headers.clear()
    assert client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id']).status_code == 401
    store.revoke(device)
    assert client.get('/mobile/v1/sessions/s1/snapshot').status_code == 401
    assert client.post('/mobile/v1/exports/publish', json={'path': 'C:/private'}).status_code == 401


def test_publishing_is_never_an_http_operation(publication):
    client, _, _, _, _ = publication
    assert client.post('/mobile/v1/exports/publish', json={'path': 'C:/private'}).status_code == 404


def test_output_html_is_not_an_allowed_renderer_type(publication):
    client, pub, _, _, _ = publication
    pub.ref['mime'] = 'text/html'
    response = client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id'])
    assert response.status_code == 415
