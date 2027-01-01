"""Regression tests for delivery, notifications and history against a synthetic Stock owner."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.polish_tts import normalize_polish_tts
from hermes_mobile_bridge.stock_backend import (
    BackendUnavailable,
    StockHermesBackend,
    _LiveSessionState,
    _ProfileEntry,
)
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.view_projection import project_view_page


@pytest.fixture()
def stock(tmp_path):
    entry = _ProfileEntry('lp-11111111-2222-3333-4444-555555555555', 'default', 'Default',
                          str(tmp_path), str(tmp_path))
    backend = StockHermesBackend(tmp_path)
    backend._profiles[entry.ref] = entry
    backend._profiles_by_name[entry.name] = entry
    backend._instance_id = 'inst-1'
    backend._authority_epoch = 1
    backend.ensure_connected = AsyncMock()
    backend._ensure_session_attached = AsyncMock()
    return backend, entry


@pytest.mark.parametrize('send_started', [False, True])
def test_submit_dispatch_tracks_transport_boundary(stock, send_started):
    backend, entry = stock
    marker = {'dispatched': False}
    if send_started:
        backend._ws = AsyncMock()
        backend._ws.send.side_effect = OSError('lost after starting write')
    else:
        backend.ensure_connected.side_effect = [None, BackendUnavailable('no connection')]
    with pytest.raises(lp.LocalProfilesError) as error:
        asyncio.run(backend.submit_local_profile(
            entry.ref, 'sess-1', 'sub-retry', 'Hello', authorize=lambda: None, _dispatch_state=marker,
        ))
    assert error.value.code == 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'
    assert marker['dispatched'] is send_started
    if send_started:
        backend._ws.send.assert_awaited_once()


def test_tool_only_assistant_does_not_advance_visible_head():
    def head(*rows):
        page = project_view_page(
            list(rows), session_id='sess-1', secret_key=b'test',
            owner={'instance_id': 'inst-1', 'profile_id': 'p1', 'authority_epoch': 1},
        )
        return page['window']['visible_head']

    user = {'id': 1, 'role': 'user', 'content': 'Report'}
    call = {'id': 2, 'role': 'assistant', 'content': ' ', 'tool_calls': [{'name': 'report'}]}
    assert head(user, call) == head(user)
    assert head(call) == 'empty'
    assert head(user, {**call, 'content': 'Processing'}) != head(user)
    media = {'id': 3, 'role': 'assistant', 'content': '', 'display_metadata': {'reply_media': [{'kind': 'image'}]}}
    assert head(user, media) != head(user)


def test_project_tree_used_for_list_and_background_push(stock, tmp_path):
    backend, entry = stock
    backend._ws_rpc = AsyncMock(return_value={'sessions': [{'id': 'sess-1', 'status': 'working'}]})
    projects = [{'id': 'p1', 'name': 'Mobile', 'sessions': ['sess-1']}]

    async def read(_profile, _method, path, **kwargs):
        if path == '/api/profiles/projects/tree':
            return {'projects': projects}
        return {'sessions': [{'id': 'sess-1', 'title': 'Report'}]}

    backend._native_http = read
    from hermes_mobile_bridge.stock_backend import _opaque_project_id

    listing = asyncio.run(backend._read_inventory(entry, limit=10))
    assert listing['sessions'][0]['project_name'] == 'Mobile'
    assert backend.get_push_metadata(entry.ref, 'sess-1').get('project_id') == _opaque_project_id('p1')
    projects[0].update(id='p2', name='Moved')
    asyncio.run(backend.sync_active_sessions_for_notifications())
    meta = backend.get_push_metadata(entry.ref, 'sess-1')
    assert (meta['project_id'], meta['project_name']) == (_opaque_project_id('p2'), 'Moved')
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        device = store.request_pairing(store.invite(), 'Phone')
        store.approve_pairing(device)
        store.set_push_preferences(device, enabled=True, scope='all', allowed_profiles=None, allowed_projects=['Moved'])
        assert store.allows_push(device, meta)
        assert not store.allows_push(device, {**meta, 'project_name': 'Mobile'})
    finally:
        store.close()
    projects.clear()
    backend._bg_title_refresh_at.clear()
    asyncio.run(backend.sync_active_sessions_for_notifications())
    assert 'project_id' not in backend.get_push_metadata(entry.ref, 'sess-1')


@pytest.mark.parametrize('event', ['turn.cancelled', 'turn.failed', 'turn.complete', 'session.idle', 'poll'])
def test_finished_turn_retires_pending_questions(stock, event):
    backend, entry = stock
    backend._ws_rpc = AsyncMock(return_value={'sessions': []})
    backend._native_http = AsyncMock(return_value={'sessions': [{'id': 'sess-1'}]})
    common = {'session_id': 'sess-1', 'profile': entry.name, 'execution_generation': 7}
    backend._handle_ws_event({**common, 'event': 'turn.start'})
    backend._handle_ws_event({**common, 'event': 'clarify.request', 'prompt_id': 'p-1', 'question': 'Size?'})
    live = backend._live_sessions[(entry.name, 'sess-1')]
    assert 'p-1' in live.pending
    if event == 'poll':
        backend._bg_active_sessions.add((entry.ref, entry.name, 'sess-1'))
        asyncio.run(backend.sync_active_sessions_for_notifications())
    else:
        backend._handle_ws_event({**common, 'event': event})
    assert not live.pending
    listing = asyncio.run(backend._read_inventory(entry, limit=10))
    assert not listing['sessions'][0].get('needs_input')


def test_late_terminal_preserves_newer_question(stock):
    backend, entry = stock
    live = _LiveSessionState(execution_state='running', execution_generation=8,
                             pending={'p-2': {'kind': 'clarify', 'execution_generation': 8}})
    backend._live_sessions[(entry.name, 'sess-1')] = live
    backend._handle_ws_event({'session_id': 'sess-1', 'profile': entry.name,
                              'event': 'turn.failed', 'execution_generation': 7})
    assert live.execution_generation == 8
    assert live.execution_state == 'running'
    assert 'p-2' in live.pending


def test_active_list_cannot_retire_a_newer_turn_while_awaiting_response(stock):
    backend, entry = stock
    live = _LiveSessionState(execution_state='running', execution_generation=7)
    backend._live_sessions[(entry.name, 'sess-1')] = live
    backend._bg_active_sessions.add((entry.ref, entry.name, 'sess-1'))

    async def poll(*_args, **_kwargs):
        common = {'session_id': 'sess-1', 'profile': entry.name, 'execution_generation': 8}
        backend._handle_ws_event({**common, 'event': 'turn.start'})
        backend._handle_ws_event({**common, 'event': 'clarify.request', 'prompt_id': 'p-2', 'question': 'Size?'})
        return {'sessions': []}

    backend._ws_rpc = poll
    asyncio.run(backend.sync_active_sessions_for_notifications())
    assert 'p-2' in live.pending
    assert live.execution_state == 'running'


def test_older_page_rechecks_head_after_offset_read(stock):
    backend, entry = stock
    rows = [{'id': i, 'role': 'user', 'content': str(i)} for i in range(1, 31)]

    async def read(_profile, _method, _path, *, params):
        offset = params['offset']
        if offset:
            rows.append({'id': 31, 'role': 'user', 'content': 'new'})
        end = len(rows) - offset
        return {'messages': rows[max(0, end - params['limit']):end]}

    backend._native_http = read

    def page(cursor=None):
        return asyncio.run(backend._read_view(entry, session_id='sess-1', limit=15, cursor=cursor))

    cursor = page()['pagination']['older_cursor']
    assert cursor
    with pytest.raises(lp.LocalProfilesError) as error:
        page(cursor)
    assert error.value.code == 'refresh_required'


@pytest.mark.parametrize(('raw', 'spoken'), [
    ('1,5–2 kg', 'od półtora do dwóch kilogramów'),
    ('-10–12 °C', 'od minus dziesięciu do dwunastu stopni Celsjusza'),
    ('od -2,05–-1,5 kg', 'od minus dwa przecinek zero pięć do minus półtora kilograma'),
    ('2–3.05 kg', 'od dwóch do trzy przecinek zero pięć kilograma'),
    ('-3–-1 m', 'od minus trzech do minus jednego metra'),
])
def test_signed_fractional_unit_ranges(raw, spoken):
    assert normalize_polish_tts(raw) == spoken
