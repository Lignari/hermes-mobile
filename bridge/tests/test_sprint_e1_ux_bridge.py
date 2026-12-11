"""Sprint E1 Bridge tests: clarify wake, push deep-link ref resolver, correlation ID, live tool/stage, inventory pending fields."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.notifications import make_wake_payload
from hermes_mobile_bridge.store import Store

PC_ID = 'e' * 64


def test_wake_payload_accepts_clarify_without_chat_text():
    ref = 'a' * 64
    assert make_wake_payload('clarify', request_ref=ref) == {'wake': '1', 'request_ref': ref}
    assert make_wake_payload('clarify', request_ref=ref, kind='clarify') == {
        'wake': '1', 'request_ref': ref, 'kind': 'clarify'}


def test_inventory_passes_pending_and_active_tool_fields_safely():
    projected = lp.inventory({
        'scope': 'stored',
        'has_more': False,
        'sessions': [
            {
                'session_id': 's1',
                'title': 'Robocza',
                'state': 'running',
                'unread': True,
                'needs_input': True,
                'pending_approvals': 1,
                'pending_clarifies': 2,
                'active_tool': 'read_file',
                'reasoning': 'SECRET_CHAIN_OF_THOUGHT',
            },
            {
                'session_id': 's2',
                'title': 'BadControl',
                'state': 'idle',
                'pending_approvals': -5,
                'active_tool': 'bad\x00tool',
            },
        ],
    })
    rows = {r['session_id']: r for r in projected['sessions']}
    assert rows['s1']['pending_approvals'] == 1
    assert rows['s1']['pending_clarifies'] == 2
    assert rows['s1']['needs_input'] is True
    assert rows['s1']['active_tool'] == 'read_file'
    assert 'reasoning' not in rows['s1']
    assert 'pending_approvals' not in rows['s2']
    assert 'active_tool' not in rows['s2']


class _StubSprintE1Backend:
    def __init__(self):
        self._expected_runtime = 'rt-e1'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID

    async def state_local_profile(self, ref, session_id, *, authorize=None):
        if authorize:
            authorize()
        return {
            'session_id': session_id,
            'execution_generation': 5,
            'execution_state': 'running',
            'active_tool': 'terminal',
            'stage': 'tool',
            'pending': [
                {
                    'kind': 'clarify',
                    'prompt_id': 'cl-77',
                    'execution_generation': 5,
                    'question': 'Które środowisko?',
                    'options': ['staging', 'prod'],
                },
            ],
        }

    async def close(self):
        return None


def _setup_client(tmp_path: Path, *, grant: bool = True):
    store = Store(tmp_path / 'meta.sqlite3', profile='default')
    invite = store.invite()
    dev = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(dev)
    bundle = store.poll_pairing(dev, invite)
    if grant:
        store.set_local_profiles(dev, pc=PC_ID)
    backend = _StubSprintE1Backend()
    app = create_app(store, backend, tmp_path / 'artifacts')
    client = TestClient(app, base_url='https://hermes.test')
    headers = {'Authorization': f"Bearer {bundle['access_token']}"}
    return client, app, headers


def test_profile_push_ref_resolution_and_correlation_id(tmp_path: Path):
    client, app, headers = _setup_client(tmp_path, grant=True)
    # Trigger /requests to register a multi-profile clarify notification_ref and return active_tool/stage
    resp = client.get(
        '/mobile/v1/requests',
        params={'session_id': 'sess-9'},
        headers={**headers, lp.HEADER: 'prof-coder', 'X-Correlation-Id': 'hm-custom_1234'},
    )
    assert resp.status_code == 200
    assert resp.headers.get('X-Correlation-Id') == 'hm-custom_1234'
    body = resp.json()
    assert body['active_tool'] == 'terminal'
    assert body['stage'] == 'tool'
    nref = body['requests'][0]['notification_ref']
    assert len(nref) == 64

    # Resolve registered push ref
    resolved = client.get(f'/mobile/v1/profile-push-ref/{nref}', headers=headers)
    assert resolved.status_code == 200
    assert resolved.headers.get('X-Correlation-Id', '').startswith('hm-')
    assert resolved.json() == {
        'profile_ref': 'prof-coder',
        'session_id': 'sess-9',
        'kind': 'clarify',
        'prompt_id': 'cl-77',
    }

    # Invalid hex -> 422 with generated correlation ID when invalid incoming header is sent
    bad = client.get(
        '/mobile/v1/profile-push-ref/not-a-hex',
        headers={**headers, 'X-Correlation-Id': 'bad header\r\n'},
    )
    assert bad.status_code == 422
    assert bad.headers.get('X-Correlation-Id', '').startswith('hm-')

    # Missing -> 404
    missing = client.get(f'/mobile/v1/profile-push-ref/{"0" * 64}', headers=headers)
    assert missing.status_code == 404

    # Expired (> 3600 s) -> 410
    for key, rec in app.state.profile_push_refs.items():
        if key == nref or (isinstance(key, tuple) and key[0] == nref):
            rec['created_at'] = time.time() - 3605
    expired = client.get(f'/mobile/v1/profile-push-ref/{nref}', headers=headers)
    assert expired.status_code == 410


def test_profile_push_ref_requires_local_profiles_grant(tmp_path: Path):
    client, app, headers = _setup_client(tmp_path, grant=False)
    nref = 'b' * 64
    app.state.remember_profile_push_ref(nref, 'prof-coder', 'sess-9', 'approval', prompt_id='p1')
    denied = client.get(f'/mobile/v1/profile-push-ref/{nref}', headers=headers)
    assert denied.status_code == 403
