import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge.store import Store


class SyntheticBackend:
    """Test-only authority, never imported by release code."""
    def __init__(self):
        self.calls = []

    async def capabilities(self):
        return {'configured': True, 'connected': True, 'submissions': True}

    async def list_sessions(self):
        return [{'session_id': 's1', 'state': 'idle'}]

    async def snapshot(self, session_id):
        return {'session_id': session_id, 'execution_generation': 7, 'messages': []}

    async def submit(self, session_id, submission_id, text, attachments=None):
        self.calls.append(submission_id)
        return {'submission_id': submission_id, 'admission_id': 'a1', 'status': 'accepted'}

    async def pending(self, session_id):
        return [{'prompt_id': 'p1', 'execution_generation': 7, 'kind': 'approval',
                 'choices': ['once', 'deny']}]

    async def decide(self, *args):
        self.calls.append(args)
        return {'status': 'resolved'}

    async def close(self):
        pass


@pytest.fixture
def setup(tmp_path):
    from hermes_mobile_bridge.api import create_app
    store = Store(tmp_path / 'mobile.db')
    invite = store.invite()
    identity = store.request_pairing(invite, 'phone')
    store.approve_pairing(identity)
    token = store.poll_pairing(identity, invite)['access_token']
    backend = SyntheticBackend()
    app = create_app(store, backend, tmp_path / 'files', allow_loopback_http=True)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        client.headers['Authorization'] = 'Bearer ' + token
        yield client, store, backend, identity
    store.close()


def test_receipts_dedupe_conflict_and_no_history(setup):
    client, store, backend, _ = setup
    url = '/mobile/v1/sessions/s1/submissions'
    body = {'submission_id': 'm1', 'text': 'hello', 'attachments': []}
    r = client.post(url, json=body)
    assert r.status_code == 200
    assert r.json()['admission_id'] == 'a1'
    assert client.post(url, json=body).json() == r.json()
    assert backend.calls == ['m1']
    assert client.post(url, json={**body, 'text': 'changed'}).status_code == 409
    assert client.get('/mobile/v1/submissions/m1').json() == r.json()
    row = dict(store.db.execute('SELECT * FROM receipts').fetchone())
    assert 'hello' not in str(row)


def test_auth_revocation_all_routes(setup):
    client, store, _, identity = setup
    assert client.get('/mobile/v1/sessions').status_code == 200
    store.revoke(identity)
    assert client.get('/mobile/v1/sessions').status_code == 401


@pytest.mark.parametrize('route,method', [('/sessions', 'list_sessions'),
    ('/capabilities', 'capabilities')])
@pytest.mark.parametrize('lost_reply', [False, True])
def test_legacy_read_authentication_is_rechecked_after_await(setup, route, method, lost_reply):
    client, store, backend, device = setup
    original = getattr(backend, method)

    async def revoked():
        result = await original()
        store.revoke(device)
        if lost_reply:
            raise RuntimeError('synthetic read lost ACK')
        return result

    setattr(backend, method, revoked)
    response = client.get('/mobile/v1' + route)
    assert response.status_code == 401


def test_public_health_contains_no_owner_or_session_metadata(setup):
    client, _, _, _ = setup
    client.headers.clear()
    response = client.get('/mobile/v1/health')
    assert response.status_code == 200
    assert response.json() == {'bridge': 'running', 'configured': True, 'connected': True}


def test_refresh_endpoint_works_after_access_expires_and_rotates(setup):
    client, store, backend, identity = setup
    invitation = store.invite()
    phone = store.request_pairing(invitation, 'replacement')
    store.approve_pairing(phone)
    bundle = store.poll_pairing(phone, invitation)
    with store.transaction() as db:
        db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (phone,))
    client.headers.clear()
    response = client.post('/mobile/v1/tokens/refresh',
                           json={'refresh_token': bundle['refresh_token']})
    assert response.status_code == 200
    fresh = response.json()
    assert fresh['expires_in'] == 900
    client.headers['Authorization'] = 'Bearer ' + fresh['access_token']
    assert client.get('/mobile/v1/sessions').status_code == 200
    assert client.post('/mobile/v1/tokens/refresh',
                       json={'refresh_token': bundle['refresh_token']}).status_code == 401
    store.revoke(phone)
    assert client.post('/mobile/v1/tokens/refresh',
                       json={'refresh_token': fresh['refresh_token']}).status_code == 401
    assert backend.calls == []


def test_decisions_are_current_single_use_and_no_always(setup):
    client, _, backend, _ = setup
    url = '/mobile/v1/requests/p1/decisions'
    body = {'session_id': 's1', 'execution_generation': 6, 'choice': 'once'}
    assert client.post(url, json=body).status_code == 409
    body['execution_generation'] = 7
    assert client.post(url, json={**body, 'choice': 'always'}).status_code == 422
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).status_code == 409
    assert len(backend.calls) == 1
