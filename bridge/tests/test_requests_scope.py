"""Requests scope regression tests with explicit synthetic authority only."""
import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


class SyntheticRequestsBackend:
    def _binding(self):
        return ('default', 'requests-instance', 'requests-profile', 7)

    def __init__(self):
        self.pending_calls = []
        self.list_calls = 0
        self.fail_pending = False

    async def list_sessions(self):
        self.list_calls += 1
        return [{'session_id': identity} for identity in ('synthetic-a', 'synthetic-b')]

    async def pending(self, identity):
        self.pending_calls.append(identity)
        if self.fail_pending:
            raise RuntimeError('synthetic runtime fence refusal')
        return [{'prompt_id': 'synthetic-prompt', 'execution_generation': 7,
                 'kind': 'approval', 'choices': ['once', 'deny']}]

    async def close(self):
        pass


@pytest.fixture
def scoped_client(tmp_path):
    store = Store(tmp_path / 'synthetic-mobile.db')
    invitation = store.invite()
    device = store.request_pairing(invitation, 'synthetic-phone')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invitation)['access_token']
    backend = SyntheticRequestsBackend()
    app = create_app(store, backend, tmp_path / 'synthetic-files', allow_loopback_http=True)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        client.headers['Authorization'] = 'Bearer ' + token
        yield client, backend
    store.close()


def test_selected_requests_call_pending_only_for_selected_session(scoped_client):
    client, backend = scoped_client
    response = client.get('/mobile/v1/requests', params={'session_id': 'synthetic-b'})
    assert response.status_code == 200
    assert backend.pending_calls == ['synthetic-b']
    assert backend.list_calls == 2  # Admission plus post-payload membership readback.
    requests = response.json()['requests']
    assert len(requests) == 1
    assert requests[0]['session_id'] == 'synthetic-b'
    assert requests[0]['execution_generation'] == 7
    assert requests[0]['notification_ref']


@pytest.mark.parametrize('identity', ['synthetic-unknown', ''])
def test_unknown_session_is_404_without_pending(scoped_client, identity):
    client, backend = scoped_client
    response = client.get('/mobile/v1/requests', params={'session_id': identity})
    assert response.status_code == 404
    assert backend.pending_calls == []
    assert backend.list_calls == 1


@pytest.mark.parametrize('authorization', [None, 'Bearer synthetic-invalid'])
def test_unauthorized_is_401_before_backend(scoped_client, authorization):
    client, backend = scoped_client
    client.headers.clear()
    if authorization:
        client.headers['Authorization'] = authorization
    response = client.get('/mobile/v1/requests', params={'session_id': 'synthetic-b'})
    assert response.status_code == 401
    assert backend.pending_calls == []
    assert backend.list_calls == 0


def test_global_mode_keeps_all_sessions_and_response_shape(scoped_client):
    client, backend = scoped_client
    response = client.get('/mobile/v1/requests')
    assert response.status_code == 200
    assert backend.pending_calls == ['synthetic-a', 'synthetic-b']
    assert backend.list_calls == 2  # One bounded readback, not an all-history resume.
    requests = response.json()['requests']
    assert [item['session_id'] for item in requests] == ['synthetic-a', 'synthetic-b']
    for item in requests:
        assert item['prompt_id'] == 'synthetic-prompt'
        assert item['execution_generation'] == 7
        assert item['choices'] == ['once', 'deny']
        assert item['notification_ref']


def test_selected_pending_runtime_refusal_remains_fail_closed(scoped_client):
    client, backend = scoped_client
    backend.fail_pending = True
    response = client.get('/mobile/v1/requests', params={'session_id': 'synthetic-b'})
    assert response.status_code == 503
    assert response.json() == {'detail': 'backend unavailable'}
    assert backend.pending_calls == ['synthetic-b']


def test_membership_loss_during_pending_never_releases_request(scoped_client):
    client, backend = scoped_client
    original = backend.pending

    async def pending(identity):
        result = await original(identity)

        async def missing():
            return []

        backend.list_sessions = missing
        return result

    backend.pending = pending
    response = client.get('/mobile/v1/requests', params={'session_id': 'synthetic-b'})
    assert response.status_code == 404
    assert 'synthetic-prompt' not in response.text
