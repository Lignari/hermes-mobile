"""Explicit synthetic canonical fixtures; no live gateway, SDK or private state."""
import asyncio
import copy

import pytest

from hermes_mobile_bridge.hermes_adapter import BackendUnavailable, HermesBackend


def raw(title=None, revision=3, **extra):
    return {"session_id": "synthetic-fresh", "messages": [], "display_messages": [],
            "prompts": [], "pending": [], "revision": revision,
            "execution_generation": 0, "info": {"title": title}, **extra}


def fixture_backend(monkeypatch, *, failure=None, readback=None):
    from hermes_mobile_bridge.store import Store

    class SyntheticScopedBackend(HermesBackend):
        async def metadata(self, *args, intent_scope=('default', 'synthetic-phone'), **kwargs):
            return await super().metadata(*args, intent_scope=intent_scope, **kwargs)

        async def create_session(self, *args, intent_scope=('default', 'synthetic-phone'), **kwargs):
            return await super().create_session(*args, intent_scope=intent_scope, **kwargs)

    backend = SyntheticScopedBackend()
    backend.bind_metadata_store(Store(':memory:'))
    backend._description = {'instance_id': 'synthetic-A', 'profile_id': 'p', 'authority_epoch': 23}
    calls = []
    state = {"title": None, "revision": 3, "pinned": False, "unread": False, "archived": False}

    async def ensure():
        pass

    async def rpc(method, params):
        calls.append((method, copy.deepcopy(params)))
        if method == "session.create":
            return raw()
        if method == "session.mutate":
            if failure:
                raise BackendUnavailable(failure)
            state.update(params["payload"])
            state["revision"] += 1
            return {"session_id": params["session_id"], "operation": params["operation"],
                    "revision": state["revision"], **params["payload"]}
        if method == "session.resume":
            return readback if readback is not None else raw(**state)
        if method == "session.metadata.read":
            return {"session_id": "synthetic-fresh", "verdict": "present", **state,
                    "pinned_available": True, "unread_available": True, "archived_available": True}
        raise AssertionError(method)

    monkeypatch.setattr(backend, "_ensure", ensure)
    monkeypatch.setattr(backend, "_rpc", rpc)
    return backend, calls


def test_named_fresh_creation_applies_exact_name_and_reads_same_id(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    result = asyncio.run(backend.create_session("  Mój własny tytuł 🙂  "))
    assert result["naming_status"] == "applied"
    assert result["session_id"] == "synthetic-fresh"
    assert result["title"] == "  Mój własny tytuł 🙂  "
    assert [method for method, _ in calls] == ["session.create", "session.mutate", "session.resume"]
    assert "title" not in calls[0][1]
    assert calls[1][1] == {"session_id": "synthetic-fresh", "operation": "rename",
                           "payload": {"title": "  Mój własny tytuł 🙂  "},
                           "expected_revision": 3, "request_id": calls[1][1]["request_id"]}
    assert calls[2][1] == {"session_id": "synthetic-fresh", "display_projection": True}
    assert result["raw_message_count"] == result["raw_pending_admission_count"] == 0


@pytest.mark.parametrize("failure,status", [("invalid_params", "rejected"),
    ("revision_conflict", "rejected"), ("transport unavailable; operation outcome unknown", "unknown"),
    ("canonical owner changed; operation outcome unknown", "unknown")])
def test_known_creation_survives_naming_failure(monkeypatch, failure, status):
    backend, calls = fixture_backend(monkeypatch, failure=failure)
    result = asyncio.run(backend.create_session("Chosen"))
    assert result["session_id"] == "synthetic-fresh"
    assert result["title"] is None
    assert result["naming_status"] == status
    assert sum(method == "session.create" for method, _ in calls) == 1


def test_bad_exact_readback_never_confirms_name(monkeypatch):
    backend, _ = fixture_backend(monkeypatch, readback=raw(title="Wrong", revision=4))
    result = asyncio.run(backend.create_session("Chosen"))
    assert result["naming_status"] == "unknown"
    assert result["title"] is None


def test_missing_revision_keeps_created_id_without_rename(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    original = backend._rpc
    async def rpc(method, params):
        result = await original(method, params)
        if method == "session.create":
            result.pop("revision")
        return result
    monkeypatch.setattr(backend, "_rpc", rpc)
    result = asyncio.run(backend.create_session("Chosen"))
    assert result["naming_status"] == "unknown"
    assert [method for method, _ in calls] == ["session.create"]


@pytest.mark.parametrize("operation,payload", [("rename", {"title": "New"}),
    ("sidebar", {"pinned": True, "unread": False}), ("archive", {"archived": True})])
def test_metadata_receipt_and_exact_readback(monkeypatch, operation, payload):
    backend, calls = fixture_backend(monkeypatch)
    result = asyncio.run(backend.metadata("synthetic-fresh", operation, payload, "intent-1", 3))
    assert result["status"] == "applied"
    assert result["request_id"] == "intent-1"
    assert result["session_id"] == result["snapshot"]["session_id"] == "synthetic-fresh"
    mutation = next(call for call in calls if call[0] == "session.mutate")
    assert mutation[1]["expected_revision"] == 3
    if operation in {"sidebar", "archive"}:
        assert calls[0][0] == "session.metadata.read"
    assert any(method == "session.resume" for method, _ in calls)
    again = asyncio.run(backend.metadata("synthetic-fresh", operation, payload, "intent-1", 3))
    assert again == result
    assert sum(method == "session.mutate" for method, _ in calls) == 1


def test_metadata_unknown_is_not_implicitly_replayed(monkeypatch):
    backend, calls = fixture_backend(monkeypatch, failure="transport unavailable; operation outcome unknown")
    async def attempt():
        return await backend.metadata("synthetic-fresh", "rename", {"title": "Chosen"}, "intent-1", 3)
    assert asyncio.run(attempt())["status"] == "unknown"
    assert asyncio.run(attempt())["status"] == "unknown"
    assert len(calls) == 1
    with pytest.raises(BackendUnavailable):
        asyncio.run(backend.metadata("synthetic-fresh", "rename", {"title": "Other"}, "intent-1", 3))


@pytest.mark.parametrize("operation,payload,revision", [("branch", {"unsupported": True}, 3),
    ("sidebar", {"title": "No"}, 3), ("sidebar", {"pinned": 1}, 3),
    ("sidebar", {}, 3), ("rename", {"title": 1}, 3), ("delete", {"x": 1}, 3),
    ("archive", {"archived": "true"}, 3), ("rename", {"title": "X"}, True),
    ("rename", {"title": "X"}, "3"), ("rename", {"title": "X"}, -1)])
def test_metadata_failclosed_before_rpc(monkeypatch, operation, payload, revision):
    backend, calls = fixture_backend(monkeypatch)
    with pytest.raises(BackendUnavailable):
        asyncio.run(backend.metadata("synthetic-fresh", operation, payload, "intent-1", revision))
    assert calls == []


@pytest.fixture
def http_setup(tmp_path):
    from fastapi.testclient import TestClient

    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.store import Store
    store = Store(tmp_path / 'synthetic.db')
    invite = store.invite()
    device = store.request_pairing(invite, 'synthetic-phone')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invite)['access_token']
    class SyntheticBackend:
        def __init__(self):
            self.calls = []
            self.after = lambda: None
        async def close(self):
            pass
        async def list_sessions(self):
            return [{'session_id': 'synthetic-fresh'}]
        async def capabilities(self):
            return {'configured': True, 'connected': True}
        async def create_session(self, title):
            self.calls.append(('create', title))
            self.after()
            return {'session_id': 'synthetic-fresh', 'title': title, 'messages': [],
                    'naming_status': 'applied', 'legacy_messages': []}
        async def snapshot(self, identity):
            return {'session_id': identity, 'messages': [{'text': 'display'}],
                    'legacy_messages': [{'text': 'raw'}]}
        async def metadata(self, *args):
            self.calls.append(args)
            self.after()
            return {'session_id': args[0], 'operation': args[1], 'request_id': args[3],
                    'status': 'applied', 'revision': 4,
                    'snapshot': {'session_id': args[0], 'messages': [{'text': 'display'}],
                                 'legacy_messages': [{'text': 'raw'}]}}
    backend = SyntheticBackend()
    app = create_app(store, backend, tmp_path / 'files', allow_loopback_http=True)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        client.headers['Authorization'] = 'Bearer ' + token
        yield client, backend, store, device
    store.close()


def test_http_metadata_narrow_contract(http_setup):
    client, backend, _, _ = http_setup
    result = client.post('/mobile/v1/sessions/synthetic-fresh/metadata', json={
        'operation': 'rename', 'payload': {'title': 'Title'},
        'request_id': 'intent-http', 'expected_revision': 3})
    assert result.status_code == 200
    assert result.json()['status'] == 'applied'
    assert backend.calls == [('synthetic-fresh', 'rename', {'title': 'Title'}, 'intent-http', 3)]
    assert 'legacy_messages' not in result.text


@pytest.mark.parametrize('revision', [True, '3', -1, 1.5, None])
def test_http_metadata_strict_revision(http_setup, revision):
    client, backend, _, _ = http_setup
    response = client.post('/mobile/v1/sessions/synthetic-fresh/metadata', json={
        'operation': 'rename', 'payload': {'title': 'Title'},
        'request_id': 'intent-http', 'expected_revision': revision})
    assert response.status_code == 422
    assert backend.calls == []


@pytest.mark.parametrize('header,expected', [(None, 'raw'), ('1', 'raw'), ('2', 'display')])
def test_http_legacy_projection_consumed_at_boundary(http_setup, header, expected):
    client, _, _, _ = http_setup
    headers = {} if header is None else {'X-Hermes-Mobile-Protocol': header}
    response = client.get('/mobile/v1/sessions/synthetic-fresh/snapshot', headers=headers)
    assert response.status_code == 200
    assert response.json()['messages'] == [{'text': expected}]
    assert 'legacy_messages' not in response.text


@pytest.mark.parametrize('route', ['create', 'metadata'])
def test_http_revalidates_authorization_after_backend_await(http_setup, route):
    client, backend, store, device = http_setup
    backend.after = lambda: store.revoke(device)
    path = '/mobile/v1/sessions'
    body = {'title': 'Chosen'}
    if route == 'metadata':
        path += '/synthetic-fresh/metadata'
        body = {'operation': 'rename', 'payload': {'title': 'Title'},
                'request_id': 'intent-http', 'expected_revision': 3}
    response = client.post(path, json=body)
    assert response.status_code == 401
    assert 'Chosen' not in response.text


def test_committed_receipt_then_readback_not_found_is_unknown(monkeypatch):
    backend, _ = fixture_backend(monkeypatch)
    original = backend._rpc
    async def rpc(method, params):
        if method == 'session.resume':
            raise BackendUnavailable('not_found')
        return await original(method, params)
    monkeypatch.setattr(backend, '_rpc', rpc)
    result = asyncio.run(backend.metadata('synthetic-fresh', 'rename', {'title': 'Title'}, 'r', 3))
    assert result['status'] == 'unknown'
    assert result['revision'] == 4


def test_authority_change_after_create_preserves_original_id_no_rename(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    backend._description = {'instance_id': 'synthetic-A', 'profile_id': 'p', 'authority_epoch': 23}
    original = backend._rpc
    async def rpc(method, params):
        result = await original(method, params)
        if method == 'session.create':
            backend._description = {'instance_id': 'synthetic-B', 'profile_id': 'p', 'authority_epoch': 23}
        return result
    monkeypatch.setattr(backend, '_rpc', rpc)
    result = asyncio.run(backend.create_session('Title'))
    assert result['naming_status'] == 'unknown'
    assert result['session_id'] == 'synthetic-fresh'
    assert result['creation_binding'][1] == 'synthetic-A'
    assert result['authority_verified'] is False
    assert [method for method, _ in calls] == ['session.create']


def test_caller_revoked_during_ensure_prevents_creation(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    def authorize():
        raise PermissionError('synthetic revoked caller')
    with pytest.raises(PermissionError):
        asyncio.run(backend.create_session('Title', authorize=authorize))
    assert calls == []


def test_caller_revoked_after_create_prevents_rename(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    def authorize():
        if calls:
            raise PermissionError('synthetic revoked caller')
    with pytest.raises(PermissionError):
        asyncio.run(backend.create_session('Title', authorize=authorize))
    assert [method for method, _ in calls] == ['session.create']


def test_delete_confirms_retirement_without_postdelete_resume(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    original = backend._rpc
    async def rpc(method, params):
        if method == 'session.mutate':
            calls.append((method, params))
            assert params['expected_generation'] == 0
            return {'session_id': 'synthetic-fresh', 'operation': 'delete', 'revision': 4,
                    'deleted_ids': ['synthetic-fresh']}
        if method == 'session.metadata.read':
            calls.append((method, params))
            return {'session_id': 'synthetic-fresh', 'deleted': True}
        return await original(method, params)
    monkeypatch.setattr(backend, '_rpc', rpc)
    result = asyncio.run(backend.metadata('synthetic-fresh', 'delete', {}, 'delete-1', 3))
    assert result['status'] == 'applied'
    assert 'snapshot' not in result
    assert [method for method, _ in calls] == ['session.resume', 'session.mutate', 'session.metadata.read']


def test_http_profile_change_preserves_creation_provenance_only(http_setup):
    client, backend, store, _ = http_setup
    backend.after = lambda: setattr(backend, '_expected_runtime', ('synthetic-changed', 'p', 23))
    response = client.post('/mobile/v1/sessions', json={'title': 'Chosen'})
    assert response.status_code == 409
    assert response.json()['detail']['known_created_session_id'] == 'synthetic-fresh'
    assert response.json()['detail']['authority_verified'] is False
    assert 'messages' not in response.text


@pytest.mark.parametrize('title', [' ' * 3, 'x' * 101])
def test_invalid_name_keeps_known_creation_without_mutation(monkeypatch, title):
    backend, calls = fixture_backend(monkeypatch)
    result = asyncio.run(backend.create_session(title))
    assert result['naming_status'] == 'rejected'
    assert result['session_id'] == 'synthetic-fresh'
    assert result['title'] is None
    assert [method for method, _ in calls] == ['session.create']


def test_create_registers_scoped_callback_and_clears_it(monkeypatch):
    backend, _ = fixture_backend(monkeypatch)
    original = backend._rpc
    observed = []
    async def rpc(method, params):
        observed.append(callable(getattr(backend, '_caller_authorize', None)))
        return await original(method, params)
    monkeypatch.setattr(backend, '_rpc', rpc)
    asyncio.run(backend.create_session('Title', authorize=lambda: None))
    assert observed and all(observed)
    assert getattr(backend, '_caller_authorize', None) is None


def test_http_applied_without_exact_snapshot_is_unconfirmed(http_setup):
    client, backend, _, _ = http_setup
    async def invalid(*args):
        return {'session_id': args[0], 'operation': args[1], 'request_id': args[3],
                'status': 'applied', 'revision': 4}
    backend.metadata = invalid
    response = client.post('/mobile/v1/sessions/synthetic-fresh/metadata', json={
        'operation': 'rename', 'payload': {'title': 'Title'},
        'request_id': 'intent-http', 'expected_revision': 3})
    assert response.status_code == 503


def test_metadata_timeout_stays_explicit_unknown_no_replay(monkeypatch):
    backend, calls = fixture_backend(monkeypatch)
    backend._timeout = 0.01
    original = backend._rpc
    async def rpc(method, params):
        if method == 'session.mutate':
            calls.append((method, params))
            await asyncio.sleep(1)
        return await original(method, params)
    monkeypatch.setattr(backend, '_rpc', rpc)
    async def attempt():
        return await backend.metadata('synthetic-fresh', 'rename', {'title': 'Title'}, 'r', 3)
    assert asyncio.run(attempt())['status'] == 'unknown'
    assert asyncio.run(attempt())['status'] == 'unknown'
    assert len(calls) == 1
