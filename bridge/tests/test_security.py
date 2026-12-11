# ruff: noqa: F811  -- pytest fixture imported explicitly for this test module
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

from test_api import setup  # noqa: F401


def test_unknown_receipt_is_not_hermes_acceptance_and_never_replayed(setup):
    client, _, backend, _ = setup
    async def unavailable(*args):
        backend.calls.append('attempt')
        raise RuntimeError('SECRET synthetic error must not leak')
    backend.submit = unavailable
    body = {'submission_id': 'unknown1', 'text': 'private'}
    path = '/mobile/v1/sessions/s1/submissions'
    response = client.post(path, json=body)
    assert response.json() == {'submission_id': 'unknown1', 'admission_id': None,
                               'status': 'unknown', 'source': 'bridge'}
    assert client.post(path, json=body).json() == response.json()
    assert backend.calls == ['attempt']
    assert 'SECRET' not in response.text


def test_concurrent_duplicate_submits_dispatch_once(setup):
    client, _, backend, _ = setup
    original = backend.submit
    async def delayed(*args):
        await asyncio.sleep(0.05)
        return await original(*args)
    backend.submit = delayed
    def send(_):
        return client.post('/mobile/v1/sessions/s1/submissions',
                           json={'submission_id': 'parallel', 'text': 'same'}).json()
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(send, range(8)))
    assert all(r == responses[0] for r in responses)
    assert backend.calls == ['parallel']


def test_profile_invitation_isolation(tmp_path):
    from hermes_mobile_bridge.store import Store
    s = Store(tmp_path/'metadata.db', 'one')
    other = Store(tmp_path/'metadata.db', 'two')
    invitation = s.invite()
    try:
        import pytest
        with pytest.raises(PermissionError):
            other.request_pairing(invitation, 'wrong profile')
    finally:
        s.close()
        other.close()


def test_approval_push_has_opaque_exact_request_reference(setup):
    client, store, backend, _ = setup
    binding = ('default', 'push-instance', 'push-profile', 7)
    backend._binding = lambda: binding
    import re

    from hermes_mobile_bridge.notifications import make_wake_payload, request_reference
    requests = client.get('/mobile/v1/requests').json()['requests']
    assert len(requests) == 1
    ref = requests[0]['notification_ref']
    assert re.fullmatch('[0-9a-f]{64}', ref)
    assert ref == request_reference(store.profile, 's1', 'p1', 7, binding=binding)
    assert request_reference(store.profile, 's1', 'p1', 8, binding=binding) != ref
    data = make_wake_payload('approval', request_ref=ref)
    assert data == {'wake': '1', 'request_ref': ref}
    assert all(value not in str(data) for value in ('s1', 'p1', 'execution_generation'))


def test_receipt_storage_never_contains_upstream_transcript(setup):
    client, store, backend, _ = setup
    async def respond(*args):
        return {'submission_id': 'private-metadata', 'admission_id': 'admission',
                'status': 'accepted', 'raw': {'transcript': 'UPSTREAM_PRIVATE_TRANSCRIPT'}}
    backend.submit = respond
    result = client.post('/mobile/v1/sessions/s1/submissions', json={
        'submission_id': 'private-metadata', 'text': 'hidden'})
    assert result.status_code == 200
    row = store.db.execute('SELECT result FROM receipts').fetchone()[0]
    assert 'UPSTREAM_PRIVATE_TRANSCRIPT' not in row
    assert result.json()['admission_id'] == 'admission'


def test_push_dispatch_has_no_content_and_needs_no_third_party_token(setup):
    client, store, _, _ = setup
    from hermes_mobile_bridge.notifications import DirectNotificationHub, dispatch_events

    class RecordingHub(DirectNotificationHub):
        def __init__(self):
            super().__init__()
            self.calls = []

        def publish(self, device_id, event, request_ref=None, *, kind=None):
            self.calls.append((event, request_ref, kind))
            return super().publish(device_id, event, request_ref, kind=kind)

    hub = RecordingHub()
    # Legacy clients may still PUT a token: accepted as a no-op, never stored.
    put = client.put('/mobile/v1/push-token', json={'token': 'synthetic-push-token'})
    assert put.status_code == 200 and put.json()['transport'] == 'direct_ws'
    events = [{'session_id': 's1', 'event': 'approval', 'identity': 'p1:g7'}]
    assert dispatch_events(store, hub, events) == 1
    assert dispatch_events(store, hub, events) == 0
    assert hub.calls == [('approval', None, 'approval')]
    rows = [dict(r) for r in store.db.execute('SELECT * FROM push_events').fetchall()]
    assert 'synthetic-push-token' not in json.dumps(rows)
    device_rows = [dict(r) for r in store.db.execute('SELECT * FROM devices').fetchall()]
    assert 'synthetic-push-token' not in json.dumps(device_rows, default=str)
