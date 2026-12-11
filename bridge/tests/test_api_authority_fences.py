"""Post-await authority regressions; synthetic HTTP fixtures only."""
import pytest
from test_published_http import publication as publication


def test_download_runtime_change_in_final_session_await(publication):
    client, pub, backend, _, _ = publication

    async def changed():
        backend._expected_runtime = ('foreign', 'profile', 2)
        return [{'session_id': 's1'}]

    backend.list_sessions = changed
    response = client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id'])
    assert response.status_code == 403
    assert pub.data not in response.content


def test_snapshot_absent_index_membership_lost_during_snapshot(publication):
    client, _, backend, _, _ = publication
    client.app.state.published_exports = None

    async def snapshot(identity):
        async def missing():
            return []
        backend.list_sessions = missing
        return {'session_id': identity, 'messages': [{'text': 'private'}], 'artifacts': []}

    backend.snapshot = snapshot
    response = client.get('/mobile/v1/sessions/s1/snapshot')
    assert response.status_code == 404
    assert 'private' not in response.text


@pytest.mark.parametrize('route', ['download', 'snapshot'])
@pytest.mark.parametrize('stage', ['sessions', 'capabilities'])
@pytest.mark.parametrize('change,expected', [('runtime', 403), ('profile', 403),
                                          ('revoke', 401), ('expiry', 401)])
def test_late_authority_await(publication, route, stage, change, expected):
    client, pub, backend, store, device = publication
    original = backend.list_sessions if stage == 'sessions' else backend.capabilities
    armed = False

    def mutate():
        if change == 'runtime':
            backend._expected_runtime = ('foreign', 'profile', 2)
        elif change == 'profile':
            store._profile = 'foreign'
        elif change == 'revoke':
            store.revoke(device)
        else:
            with store.transaction() as db:
                db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))

    async def late():
        result = await original()
        if armed:
            mutate()
        return result

    if stage == 'sessions':
        backend.list_sessions = late
    else:
        backend.capabilities = late
    if route == 'download':
        read = pub.read

        def payload(*args):
            nonlocal armed
            result = read(*args)
            armed = True
            return result
        pub.read = payload
        path = '/mobile/v1/artifacts/' + pub.ref['artifact_id']
    else:
        async def payload(identity):
            nonlocal armed
            armed = True
            return {'session_id': identity, 'messages': [{'text': 'private'}], 'artifacts': []}
        backend.snapshot = payload
        path = '/mobile/v1/sessions/s1/snapshot'
    response = client.get(path)
    assert response.status_code == expected
    assert pub.data not in response.content
    assert 'private' not in response.text


@pytest.mark.parametrize('route', ['download', 'snapshot'])
@pytest.mark.parametrize('index', ['absent', 'unavailable', 'present'])
@pytest.mark.parametrize('change,expected', [
    ('runtime', 403), ('profile', 403), ('expiry', 401), ('revoke', 401),
    ('membership', 404), ('connected', 503), ('session_authority', 503)])
def test_post_payload_authority_matrix(publication, route, index, change, expected):
    from hermes_mobile_bridge.exports import ExportError
    client, pub, backend, store, device = publication
    if route == 'download' and index != 'present':
        # No publisher means no authorized byte source, regardless of authority.
        if index == 'absent':
            client.app.state.published_exports = None
        else:
            def unavailable(*args):
                raise ExportError('authority_unavailable')
            pub.read = unavailable
        response = client.get('/mobile/v1/artifacts/' + pub.ref['artifact_id'])
        assert response.status_code in (404, 503)
        assert pub.data not in response.content
        return

    def mutate():
        if change == 'runtime':
            backend._expected_runtime = ('foreign', 'profile', 2)
        elif change == 'profile':
            store._profile = 'foreign'
        elif change == 'expiry':
            with store.transaction() as db:
                db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))
        elif change == 'revoke':
            store.revoke(device)
        elif change == 'membership':
            async def missing():
                return []
            backend.list_sessions = missing
        else:
            original = backend.capabilities

            async def truthy():
                return {**await original(), change: 1}
            backend.capabilities = truthy

    if route == 'download':
        original = pub.read

        def read(*args):
            result = original(*args)
            mutate()
            return result
        pub.read = read
        path = '/mobile/v1/artifacts/' + pub.ref['artifact_id']
    else:
        if index == 'absent':
            client.app.state.published_exports = None
        elif index == 'unavailable':
            def unavailable(*args):
                raise ExportError('authority_unavailable')
            pub.list_for = unavailable

        async def snapshot(identity):
            mutate()
            return {'session_id': identity, 'messages': [{'text': 'private'}], 'artifacts': []}
        backend.snapshot = snapshot
        path = '/mobile/v1/sessions/s1/snapshot'
    response = client.get(path)
    assert response.status_code == expected
    assert pub.data not in response.content
    assert 'private' not in response.text
