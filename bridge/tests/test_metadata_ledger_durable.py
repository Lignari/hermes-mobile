"""Deferred synthetic scenarios. SOURCE ONLY: not executed during code phase."""
import asyncio
import json

import pytest

from hermes_mobile_bridge.hermes_adapter import BackendUnavailable, HermesBackend
from hermes_mobile_bridge.store import Store

SCOPE = ('default', 'synthetic-phone')
BINDING = ('default', 'synthetic-instance-A', 'synthetic-profile', 7)


def synthetic_backend(store, *, binding=BINDING, failure=False):
    backend = HermesBackend()
    backend.bind_metadata_store(store)
    backend._description = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), binding[1:], strict=True))
    calls = []
    state = {'title': 'Chosen', 'revision': 4}

    async def ensure():
        pass

    async def rpc(method, params):
        calls.append((method, dict(params)))
        if method == 'session.create':
            return raw(None, 3)
        if method == 'session.mutate':
            # Reservation must already be committed and visible to another reader.
            with store.lock:
                assert store.db.execute('SELECT COUNT(*) FROM metadata_intents').fetchone()[0] == 1
            if failure:
                raise BackendUnavailable('transport unavailable; operation outcome unknown')
            return {'session_id': 'synthetic-session', 'operation': params['operation'],
                    'revision': 4, 'title': 'Chosen', 'deleted_ids': ['synthetic-session']}
        if method == 'session.resume':
            return raw(state['title'], state['revision'])
        if method == 'session.metadata.read':
            return {'session_id': 'synthetic-session', 'deleted': True}
        raise AssertionError(method)

    backend._ensure = ensure
    backend._rpc = rpc
    return backend, calls, state


def raw(title, revision):
    return {'session_id': 'synthetic-session', 'messages': [], 'display_messages': [],
            'prompts': [], 'pending': [], 'revision': revision, 'execution_generation': 0,
            'info': {'title': title}}


def attempt(backend, *, operation='rename', payload=None, scope=SCOPE, revision=3):
    if payload is None:
        payload = {'title': 'Chosen'} if operation == 'rename' else {}
    return asyncio.run(backend.metadata('synthetic-session', operation, payload, 'stable-intent',
                                       revision, intent_scope=scope))


def test_unknown_survives_store_reopen_without_any_rpc(tmp_path):
    path = tmp_path / 'synthetic-ledger.sqlite3'
    store = Store(path)
    first, _, _ = synthetic_backend(store, failure=True)
    assert attempt(first)['status'] == 'unknown'
    store.close()
    store = Store(path)
    try:
        second, calls, _ = synthetic_backend(store)
        assert attempt(second)['status'] == 'unknown'
        assert calls == []
    finally:
        store.close()


def test_applied_reopen_reads_exact_snapshot_but_never_replays_write(tmp_path):
    path = tmp_path / 'synthetic-ledger.sqlite3'
    store = Store(path)
    first, _, _ = synthetic_backend(store)
    assert attempt(first)['status'] == 'applied'
    store.close()
    store = Store(path)
    try:
        second, calls, _ = synthetic_backend(store)
        result = attempt(second)
        assert result['status'] == 'applied'
        assert result['snapshot']['session_id'] == 'synthetic-session'
        assert [method for method, _ in calls] == ['session.resume']
    finally:
        store.close()


def test_old_owner_intent_is_not_replayed_under_new_instance(tmp_path):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        first, _, _ = synthetic_backend(store)
        assert attempt(first)['status'] == 'applied'
        second, calls, _ = synthetic_backend(store, binding=('default', 'synthetic-B', 'synthetic-profile', 7))
        result = attempt(second)
        assert result['status'] == 'unknown'
        assert result['intent_binding'] == list(BINDING)
        assert result['authority_verified'] is False
        assert 'snapshot' not in result
        assert calls == []
    finally:
        store.close()


@pytest.mark.parametrize('payload,revision', [({'title': 'Other'}, 3), ({'title': 'Chosen'}, 4)])
def test_reused_request_with_changed_payload_or_revision_fails_closed(tmp_path, payload, revision):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, calls, _ = synthetic_backend(store, failure=True)
        attempt(backend)
        calls.clear()
        with pytest.raises(BackendUnavailable):
            attempt(backend, payload=payload, revision=revision)
        assert calls == []
    finally:
        store.close()


def test_reservation_failure_never_dispatches(tmp_path, monkeypatch):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, calls, _ = synthetic_backend(store)
        original = store.metadata_intent
        def fail_reserve(*args, **kwargs):
            if kwargs.get('binding') is not None:
                raise OSError('synthetic disk full')
            return original(*args, **kwargs)
        monkeypatch.setattr(store, 'metadata_intent', fail_reserve)
        with pytest.raises(BackendUnavailable):
            attempt(backend)
        assert calls == []
    finally:
        store.close()


def test_terminal_cache_failure_leaves_unknown_without_replay(tmp_path, monkeypatch):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, calls, _ = synthetic_backend(store)
        def fail_finish(*args, **kwargs):
            raise OSError('synthetic disk full after remote commit')
        monkeypatch.setattr(store, 'finish_metadata_intent', fail_finish)
        assert attempt(backend)['status'] == 'unknown'
        assert attempt(backend)['status'] == 'unknown'
        assert sum(method == 'session.mutate' for method, _ in calls) == 1
    finally:
        store.close()


def test_ledger_contains_no_transcript_snapshot_or_credentials(tmp_path):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, _, _ = synthetic_backend(store)
        attempt(backend)
        row = store.db.execute('SELECT * FROM metadata_intents').fetchone()
        persisted = json.loads(row['result'])
        assert persisted['status'] == 'applied'
        assert not {'snapshot', 'messages', 'legacy_messages', 'token'} & persisted.keys()
    finally:
        store.close()


def test_cached_delete_does_not_resume_retired_session(tmp_path):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, calls, state = synthetic_backend(store)
        state['revision'] = 3
        assert attempt(backend, operation='delete')['status'] == 'applied'
        calls.clear()
        assert attempt(backend, operation='delete')['status'] == 'applied'
        assert calls == []
    finally:
        store.close()


def test_known_created_id_is_kept_when_projection_is_invalid(tmp_path):
    store = Store(tmp_path / 'synthetic-ledger.sqlite3')
    try:
        backend, _, _ = synthetic_backend(store)
        async def invalid_projection(method, params):
            assert method == 'session.create'
            return {'session_id': 'synthetic-session'}
        backend._rpc = invalid_projection
        result = asyncio.run(backend.create_session('Chosen', intent_scope=SCOPE))
        assert result['known_created_session_id'] == 'synthetic-session'
        assert result['naming_status'] == 'unknown'
    finally:
        store.close()


def test_direct_metadata_without_durable_store_is_refused_before_rpc():
    backend = HermesBackend()
    with pytest.raises(BackendUnavailable):
        attempt(backend)
