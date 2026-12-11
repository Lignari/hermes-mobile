"""Sprint D tests: multi-profile clarify (+ FCM push), safe Pin/Rename (blocking archive/delete), project metadata."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store

PC_ID = 'c' * 64


def test_local_profiles_write_params_allow_clarify_pin_rename_and_block_destructive():
    assert lp.valid_addressed_write_params(lp.CLARIFY, {
        'session_id': 's1', 'execution_generation': 2, 'prompt_id': 'p1', 'answer': 'Wybieram opcję A',
    })
    assert not lp.valid_addressed_write_params(lp.CLARIFY, {
        'session_id': 's1', 'execution_generation': 2, 'prompt_id': 'p1', 'answer': '   ',
    })
    assert lp.valid_addressed_write_params(lp.MUTATE, {
        'session_id': 's1', 'operation': 'rename', 'title': 'Nowa nazwa',
    })
    assert lp.valid_addressed_write_params(lp.MUTATE, {
        'session_id': 's1', 'operation': 'sidebar', 'pinned': True,
    })
    # Destructive operations MUST be refused on mobile (FR-004, T-008)
    assert not lp.valid_addressed_write_params(lp.MUTATE, {
        'session_id': 's1', 'operation': 'archive', 'archived': True,
    })
    assert not lp.valid_addressed_write_params(lp.MUTATE, {
        'session_id': 's1', 'operation': 'delete',
    })


def test_inventory_preserves_explicit_project_metadata_without_inventing():
    projected = lp.inventory({
        'scope': 'stored',
        'has_more': False,
        'sessions': [
            {'session_id': 's1', 'title': 'Moda', 'state': 'idle', 'project_id': 'p-shop', 'project_name': 'Shop', 'pinned': True},
            {'session_id': 's2', 'title': 'Luźna', 'state': 'idle'},
        ],
    })
    rows = {r['session_id']: r for r in projected['sessions']}
    assert rows['s1']['project_id'] == 'p-shop'
    assert rows['s1']['project_name'] == 'Shop'
    assert rows['s1']['pinned'] is True
    assert 'project_name' not in rows['s2']


class _StubSprintDBackend:
    def __init__(self):
        self._expected_runtime = 'rt-d'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID
        self.clarifies: list[dict] = []
        self.mutations: list[dict] = []

    async def state_local_profile(self, ref, session_id, *, authorize=None):
        if authorize:
            authorize()
        return {
            'execution_state': 'waiting',
            'execution_generation': 3,
            'pending': [{
                'kind': 'clarify',
                'prompt_id': 'clarify-1',
                'execution_generation': 3,
                'question': 'Który wariant kolorystyczny wybrać?',
                'options': ['Czarny', 'Bordowy'],
            }],
        }

    async def clarify_local_profile(self, ref, session_id, execution_generation, prompt_id, answer, *, authorize=None):
        if authorize:
            authorize()
        self.clarifies.append({'ref': ref, 'session_id': session_id, 'gen': execution_generation, 'pid': prompt_id, 'answer': answer})
        return {'accepted': True, 'session_id': session_id, 'prompt_id': prompt_id, 'profile_ref': ref}

    async def mutate_local_profile(self, ref, session_id, operation, *, title=None, pinned=None, authorize=None):
        if authorize:
            authorize()
        self.mutations.append({'ref': ref, 'session_id': session_id, 'op': operation, 'title': title, 'pinned': pinned})
        return {'applied': True, 'session_id': session_id, 'profile_ref': ref, 'operation': operation, 'title': title, 'pinned': pinned}


def test_http_clarify_and_safe_pin_rename_and_block_archive_delete(tmp_path: Path):
    store = Store(tmp_path / 'bridge.sqlite3', profile='default')
    invite = store.invite()
    dev = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, invite)
    store.set_local_profiles(dev, pc=PC_ID)
    token = issued['access_token']

    sent_pushes: list[dict] = []

    class _FakeHub:
        configured = True

        def publish(self, device_id, event_kind, request_ref=None, *, kind=None):
            sent_pushes.append({'device': device_id, 'ref': request_ref, 'kind': event_kind})
            return {'accepted': True}

    backend = _StubSprintDBackend()
    app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=_FakeHub())
    client = TestClient(app, base_url='https://hermes-pc.example.ts.net')
    headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'prof_shop'}
    assert client.put('/mobile/v1/push-token', headers={'Authorization': f'Bearer {token}'}, json={'token': 'fcm-token-test-123456'}).status_code == 200

    # 1. GET /requests returns clarify item and dispatches privacy-safe direct wake with kind='clarify'
    reqs = client.get('/mobile/v1/requests?session_id=s1', headers=headers)
    assert reqs.status_code == 200
    items = reqs.json()['requests']
    assert len(items) == 1
    assert items[0]['kind'] == 'clarify'
    assert items[0]['question'] == 'Który wariant kolorystyczny wybrać?'
    assert items[0]['options'] == ['Czarny', 'Bordowy']
    assert any(p['kind'] == 'clarify' for p in sent_pushes)
    # Privacy check: question text never sent in the wake payload
    assert all('kolorystyczny' not in str(p) for p in sent_pushes)

    # 2. POST /requests/{id}/clarify succeeds once and blocks duplicate with 409
    ans = client.post(
        '/mobile/v1/requests/clarify-1/clarify',
        headers=headers,
        json={'session_id': 's1', 'execution_generation': 3, 'answer': 'Bordowy'},
    )
    assert ans.status_code == 200
    assert backend.clarifies == [{'ref': 'prof_shop', 'session_id': 's1', 'gen': 3, 'pid': 'clarify-1', 'answer': 'Bordowy'}]
    dup = client.post(
        '/mobile/v1/requests/clarify-1/clarify',
        headers=headers,
        json={'session_id': 's1', 'execution_generation': 3, 'answer': 'Bordowy'},
    )
    assert dup.status_code == 409

    # 3. Safe Pin & Rename succeed; Archive & Delete return 403
    pin = client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'sidebar', 'pinned': True})
    assert pin.status_code == 200
    ren = client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'rename', 'title': 'Projekt Jesień'})
    assert ren.status_code == 200
    assert len(backend.mutations) == 2

    arch = client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'archive', 'archived': True})
    assert arch.status_code == 403
    dele = client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'delete'})
    assert dele.status_code == 403
    store.close()


def test_addressed_pin_persists_across_refresh_and_restart_and_respects_authoritative_override(tmp_path: Path):
    db_path = tmp_path / 'bridge-pins.sqlite3'
    store = Store(db_path, profile='default')
    invite = store.invite()
    dev = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, invite)
    store.set_local_profiles(dev, pc=PC_ID)
    token = issued['access_token']

    class _PinBackend(_StubSprintDBackend):
        def __init__(self):
            super().__init__()
            self.rows = [
                {'session_id': 's1', 'title': 'Czat 1', 'state': 'idle'},
                {'session_id': 's2', 'title': 'Czat 2', 'state': 'idle'},
            ]

        async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
            if authorize:
                authorize()
            assert method == lp.INVENTORY
            return {
                'sessions': [dict(row) for row in self.rows],
                'coverage': 'owner-bounded-local-profile-inventory',
                'has_more': False,
                'complete': True,
                'next_cursor': None,
                'pagination_available': False,
                'atomic': False,
                'presentation_available': False,
                'order_available': False,
                'order': None,
            }

    backend = _PinBackend()
    app = create_app(store, backend, tmp_path / 'artifacts')
    client = TestClient(app, base_url='https://hermes-pc.example.ts.net')
    headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'lp-12345678-1234-1234-1234-123456789abc'}

    # Before pinning: backend omits `pinned`
    initial = client.get('/mobile/v1/sessions', headers=headers)
    assert initial.status_code == 200
    by_id = {r['session_id']: r for r in initial.json()['sessions']}
    assert 'pinned' not in by_id['s1']

    # Pin s1 -> subsequent GET /sessions returns pinned=True even though Core's session.list omitted it
    pin_resp = client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'sidebar', 'pinned': True})
    assert pin_resp.status_code == 200
    after_pin = client.get('/mobile/v1/sessions', headers=headers)
    assert after_pin.status_code == 200
    by_id = {r['session_id']: r for r in after_pin.json()['sessions']}
    assert by_id['s1']['pinned'] is True
    assert 'pinned' not in by_id['s2']

    # Simulate Bridge / app restart by opening a fresh Store + app on the same SQLite DB
    store.close()
    reopened_store = Store(db_path, profile='default')
    reopened_app = create_app(reopened_store, backend, tmp_path / 'artifacts')
    reopened_client = TestClient(reopened_app, base_url='https://hermes-pc.example.ts.net')
    after_restart = reopened_client.get('/mobile/v1/sessions', headers=headers)
    assert after_restart.status_code == 200
    by_id = {r['session_id']: r for r in after_restart.json()['sessions']}
    assert by_id['s1']['pinned'] is True

    # Authoritative Desktop/Core boolean (e.g. unpinned on Desktop) MUST win over stale Bridge pin
    backend.rows[0]['pinned'] = False
    authoritative = reopened_client.get('/mobile/v1/sessions', headers=headers)
    assert authoritative.status_code == 200
    by_id = {r['session_id']: r for r in authoritative.json()['sessions']}
    assert by_id['s1']['pinned'] is False

    # Unpinning on mobile flips stored Bridge pin to False
    backend.rows[0].pop('pinned')
    unpin_resp = reopened_client.post('/mobile/v1/sessions/s1/mutate', headers=headers, json={'operation': 'sidebar', 'pinned': False})
    assert unpin_resp.status_code == 200
    after_unpin = reopened_client.get('/mobile/v1/sessions', headers=headers)
    assert after_unpin.status_code == 200
    by_id = {r['session_id']: r for r in after_unpin.json()['sessions']}
    assert by_id['s1']['pinned'] is False
    reopened_store.close()
