"""Sprint G Bridge tests: per-device push preferences API and server-side wake filtering (FR-053, T-121)."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.desktop_app import install_full_scope_guard
from hermes_mobile_bridge.notifications import dispatch_events
from hermes_mobile_bridge.store import Store


def _paired(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', profile='default')
    invite = store.invite()
    dev = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(dev)
    bundle = store.poll_pairing(dev, invite)
    app = create_app(store, None, tmp_path / 'artifacts')
    client = TestClient(app, base_url='https://hermes.test')
    headers = {'Authorization': f"Bearer {bundle['access_token']}"}
    return store, dev, client, headers


class _CapturingHub:
    configured = True

    def __init__(self):
        self.calls = []

    def publish(self, device_id, event, request_ref=None, *, kind=None):
        self.calls.append((event, request_ref))
        return {'accepted': True, 'delivered_live': False, 'seq': len(self.calls)}


def _event(**extra):
    base = {'session_id': 'coder:s1', 'identity': 'g1:p1', 'event': 'approval'}
    base.update(extra)
    return base


def test_preferences_defaults_persist_and_validate(tmp_path: Path):
    store, dev, client, headers = _paired(tmp_path)
    got = client.get('/mobile/v1/push/preferences', headers=headers)
    assert got.status_code == 200
    assert got.json() == {'enabled': True, 'scope': 'all', 'allowed_profiles': None, 'allowed_projects': None}

    put = client.put('/mobile/v1/push/preferences', headers=headers, json={
        'enabled': True, 'scope': 'pinned', 'allowed_profiles': ['coder', 'coder', 'osobisty'],
        'allowed_projects': ['Hermes']})
    assert put.status_code == 200
    assert put.json() == {'enabled': True, 'scope': 'pinned',
                          'allowed_profiles': ['coder', 'osobisty'], 'allowed_projects': ['Hermes']}
    assert client.get('/mobile/v1/push/preferences', headers=headers).json() == put.json()
    reopened = Store(tmp_path / 'meta.sqlite3', profile='default')
    assert reopened.get_push_preferences(dev)['scope'] == 'pinned'
    reopened.close()

    bad = client.put('/mobile/v1/push/preferences', headers=headers, json={'scope': 'everything'})
    assert bad.status_code == 400
    assert bad.json()['detail'] == {'code': 'INVALID_PUSH_PREFERENCES'}
    assert client.put('/mobile/v1/push/preferences', headers=headers,
                      json={'scope': 'all', 'unexpected': 1}).status_code == 422
    assert client.get('/mobile/v1/push/preferences').status_code == 401
    assert client.put('/mobile/v1/push/preferences', json={'scope': 'all'}).status_code == 401


def test_dispatch_respects_enabled_scope_profiles_and_projects(tmp_path: Path):
    store, dev, client, headers = _paired(tmp_path)
    assert client.put('/mobile/v1/push-token', headers=headers, json={'token': 'synthetic-push-token'}).status_code == 200
    fcm = _CapturingHub()
    now = time.time()

    def prefs(**kw):
        body = {'enabled': True, 'scope': 'all', 'allowed_profiles': None, 'allowed_projects': None}
        body.update(kw)
        store.set_push_preferences(dev, **body)

    prefs(enabled=False)
    assert dispatch_events(store, fcm, [_event(identity='a1')]) == 0

    prefs(scope='pinned')
    assert dispatch_events(store, fcm, [_event(identity='a2', pinned=False)]) == 0
    assert dispatch_events(store, fcm, [_event(identity='a3', pinned=True)]) == 1

    prefs(scope='recent_24h')
    assert dispatch_events(store, fcm, [_event(identity='a4', last_active=now - 3 * 86400)]) == 0
    assert dispatch_events(store, fcm, [_event(identity='a5', last_active=now - 60)]) == 1

    prefs(allowed_profiles=['osobisty'])
    assert dispatch_events(store, fcm, [_event(identity='a6')]) == 0  # derived from session_id prefix "coder"
    assert dispatch_events(store, fcm, [_event(identity='a7', profile_ref='osobisty')]) == 1

    prefs(allowed_profiles=None, allowed_projects=[])
    assert dispatch_events(store, fcm, [_event(identity='a8', project_name='Hermes')]) == 0
    prefs(allowed_projects=['Hermes'])
    assert dispatch_events(store, fcm, [_event(identity='a9', project_name='Inny')]) == 0
    assert dispatch_events(store, fcm, [_event(identity='a10', project_name='Hermes')]) == 1
    assert dispatch_events(store, fcm, [_event(identity='a11')]) == 0  # missing project metadata fails closed


def test_allows_push_parses_iso_last_active(tmp_path: Path):
    store, dev, _client, _headers = _paired(tmp_path)
    store.set_push_preferences(dev, enabled=True, scope='recent_24h', allowed_profiles=None, allowed_projects=None)
    assert store.allows_push(dev, _event(last_active='2020-01-01T00:00:00Z')) is False
    assert store.allows_push(dev, _event(last_active='2020-01-01T00:00:00Z'), now=1577836800 + 60) is True


def test_scope_guard_allows_push_preferences_in_multi_profile_mode(tmp_path: Path):
    store, _dev, _client, headers = _paired(tmp_path)
    app = FastAPI()

    @app.get('/mobile/v1/push/preferences')
    async def _get():
        return {'ok': True}

    @app.put('/mobile/v1/push/preferences')
    async def _put():
        return {'ok': True}

    @app.get('/mobile/v1/sessions')
    async def _sessions():
        return {'ok': True}

    link = SimpleNamespace(generation=1, local_profiles_available=True, local_profiles_write_available=False,
                           local_profiles_pc='e' * 64)
    state = {'mobile_ready': False, 'generation': 0, 'missing': []}
    install_full_scope_guard(app, store, link, state)
    client = TestClient(app, base_url='https://hermes.test')
    assert client.get('/mobile/v1/push/preferences', headers=headers).status_code == 200
    assert client.put('/mobile/v1/push/preferences', headers=headers).status_code == 200
    assert client.get('/mobile/v1/sessions', headers=headers).status_code == 503


@pytest.mark.parametrize('scope', ['', 'ALL', 'pinned ', 'recent'])
def test_store_rejects_unknown_scopes(tmp_path: Path, scope):
    store, dev, _client, _headers = _paired(tmp_path)
    with pytest.raises(ValueError):
        store.set_push_preferences(dev, enabled=True, scope=scope, allowed_profiles=None, allowed_projects=None)
