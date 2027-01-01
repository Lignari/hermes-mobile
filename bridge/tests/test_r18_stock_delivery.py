"""Behavioural tests for stock sessions and delivery, using only synthetic owners."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from test_e2e_full_matrix import _make_png, _pair_device, _setup_full_app

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge import stock_backend as stock
from hermes_mobile_bridge.stock_backend import (
    BackendUnavailable,
    StockHermesBackend,
    _LiveSessionState,
    _ProfileEntry,
)


@pytest.fixture
def owner(tmp_path):
    bridge = StockHermesBackend(tmp_path)
    entry = _ProfileEntry("prof_a", "default", "Default", str(tmp_path), str(tmp_path))
    bridge._profiles[entry.ref] = entry
    bridge._profiles_by_name[entry.name] = entry
    bridge._instance_id = "synthetic"
    bridge._authority_epoch = 1
    bridge.ensure_connected = AsyncMock()
    bridge._native_http = AsyncMock(return_value={"projects": [], "sessions": []})
    bridge._read_desktop_visible_models = Mock(return_value=(False, [], []))
    return bridge, entry


@pytest.fixture
def mobile(tmp_path):
    store, bridge, app, _, ref, _, _, inbox = _setup_full_app(tmp_path, ota_dir=tmp_path / "ota")
    device, token, _ = _pair_device(store, bridge.local_profiles_pc, "Test")
    headers = {"Authorization": f"Bearer {token}"}
    try:
        yield store, bridge, app, ref, device, headers
    finally:
        inbox.close()
        store.close()


def _client(app, headers):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://bridge.example.ts.net",
        headers=headers,
    )


@pytest.mark.parametrize("after_send", [False, True])
def test_image_reply_releases_only_undispatched_submission(mobile, after_send):
    _, bridge, app, ref, _, headers = mobile
    real_rpc = bridge._ws_rpc
    submits = []

    async def bad_reply(method, params, **kwargs):
        if method == "image.attach_bytes" and not after_send:
            return {"attached": False}
        if method == "prompt.submit":
            submits.append(params["submission_id"])
            kwargs["dispatch_state"]["dispatched"] = True
            return {}
        return await real_rpc(method, params, **kwargs)

    async def run():
        bridge._ws_reader = asyncio.current_task()
        async with _client(app, {**headers, lp.HEADER: ref}) as client:
            upload = await client.post(
                "/mobile/v1/uploads", data={"session_id": "sess-1"},
                files={"file": ("image.png", _make_png(), "image/png")},
            )
            assert upload.status_code == 200
            body = {"submission_id": "image-retry", "text": "Test",
                    "attachments": [upload.json()["artifact_id"]]}
            url = "/mobile/v1/sessions/sess-1/submissions"
            bridge._ws_rpc = bad_reply
            first = await client.post(url, json=body)
            if after_send:
                assert first.status_code == 200 and first.json()["status"] == "unknown"
                assert submits == ["image-retry"]
            else:
                assert first.status_code == 503 and "LOCAL_PROFILES_INVALID_REPLY" in first.text
                assert not submits
            bridge._ws_rpc = real_rpc
            retry = await client.post(url, json=body)
            assert retry.status_code == 200
            assert retry.json()["status"] == ("unknown" if after_send else "running")

    asyncio.run(run())


def _emit(bridge, event, generation=7, epoch="one", **details):
    bridge._handle_ws_event(dict(
        event=event, profile="default", session_id="s", execution_generation=generation,
        replay_epoch=epoch, **details,
    ))


def test_stream_replay_is_idempotent_and_resets_on_new_turn_or_epoch(owner):
    bridge, _ = owner
    _emit(bridge, "message.delta", sequence=12, text="A")
    _emit(bridge, "message.delta", sequence=12, text="A")
    live = bridge._live_sessions["default", "s"]
    assert live.streaming_text == "A"
    _emit(bridge, "turn.complete", sequence=13)
    _emit(bridge, "message.delta", sequence=12, text="old")
    assert (live.execution_state, live.last_sequence, live.streaming_text) == ("idle", 13, "")
    _emit(bridge, "message.delta", 8, sequence=1, text="B")
    assert live.streaming_text == "B"
    _emit(bridge, "turn.start", 1, epoch="next")
    _emit(bridge, "message.delta", 1, epoch="next", sequence=1, text="C")
    assert (live.streaming_text, live.execution_generation) == ("C", 1)


@pytest.mark.parametrize("generation,seq", [(7, 20), (8, 11)])
def test_resume_does_not_rewind_newer_stream_or_questions(owner, generation, seq):
    bridge, entry = owner

    async def resume(*args, **kwargs):
        _emit(bridge, "message.delta", 8, sequence=12, text="new")
        _emit(bridge, "clarify.request", 8, sequence=13, prompt_id="ask", question="Size?")
        return {"running": False, "execution_generation": generation,
                "last_sequence": seq, "replay_epoch": "one", "prompts": []}

    bridge._ws_rpc = resume
    response = asyncio.run(bridge.state_local_profile(entry.ref, "s", authorize=lambda: None))
    assert response["execution_generation"] == 8
    assert response["execution_state"] == "running" and response["streaming_text"] == "new"
    assert [item["prompt_id"] for item in response["pending"]] == ["ask"]
    assert bridge._live_sessions[entry.name, "s"].last_sequence == 13


def test_unversioned_resume_rechecks_after_concurrent_change(owner):
    bridge, entry = owner
    attempts = []

    async def resume(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            _emit(bridge, "message.delta", 8, text="new")
            return {"running": False, "prompts": []}
        return {"execution_generation": 8, "running": True, "prompts": []}

    bridge._ws_rpc = resume
    result = asyncio.run(bridge.state_local_profile(entry.ref, "s", authorize=lambda: None))
    assert len(attempts) == 2
    assert result["execution_generation"] == 8 and result["streaming_text"] == "new"


@pytest.mark.parametrize("source", ["event", "resume"])
def test_active_list_cannot_restart_a_finished_session(owner, source):
    bridge, entry = owner
    live = _LiveSessionState(attached=True, execution_generation=7, execution_state="running")
    bridge._live_sessions[entry.name, "s"] = live

    async def poll(method, params, **kwargs):
        if method == "session.resume":
            return {"execution_generation": 7, "running": False, "prompts": []}
        if source == "event":
            _emit(bridge, "turn.complete")
        status = "working" if source == "event" else "waiting"
        return {"sessions": [{"id": "s", "status": status}]}

    bridge._ws_rpc = poll
    asyncio.run(bridge.sync_active_sessions_for_notifications())
    assert live.execution_state == "idle"


def test_waiting_poll_rotates_even_when_first_sessions_fail(owner):
    bridge, entry = owner
    attempted = []
    notified = []
    bridge.on_live_event = lambda event: notified.append(event["session_id"])

    async def poll(method, params, **kwargs):
        if method == "session.active_list":
            return {"sessions": [{"id": str(i), "status": "waiting"} for i in range(25)]}
        sid = params["session_id"]
        attempted.append(sid)
        if sid in {"0", "1"}:
            raise BackendUnavailable("busy")
        return {"running": True, "execution_generation": 1,
                "prompts": [{"prompt_id": sid, "kind": "clarify", "question": "Size?"}]}

    bridge._ws_rpc = poll
    for _ in range(2):
        assert asyncio.run(bridge.sync_active_sessions_for_notifications()) == 25
    assert len(attempted) <= 48
    assert set(attempted) == {str(i) for i in range(25)}
    assert "24" in notified and (entry.name, "24") in bridge._live_sessions


def test_other_profiles_tree_is_not_on_history_or_connection_path(owner, tmp_path, monkeypatch):
    bridge, entry = owner
    del bridge.ensure_connected
    other = str(tmp_path / "other")
    bridge._api_origin = "https://bridge.example.ts.net"
    ident = {"hermes_home": entry.home, "instance_id": "synthetic", "authority_epoch": 1,
             "api_origin": bridge._api_origin, "served_profiles": [
                 {"home": entry.home, "profile_id": entry.home, "name": "default"},
                 {"home": other, "profile_id": other, "name": "other"},
             ]}
    monkeypatch.setattr(stock, "identify_gateway", AsyncMock(return_value=ident))
    calls = []

    async def read(pid, method, path, **kwargs):
        if path.endswith("/tree"):
            calls.append(pid)
            if pid == other:
                await asyncio.Event().wait()
            return {"projects": []}
        if path.endswith("/messages"):
            return {"messages": [{"id": 1, "role": "assistant", "content": "ok"}]}
        return {"profiles": []}

    async def run():
        bridge._ws = object()
        bridge._ws_reader = asyncio.current_task()
        bridge._native_http = read
        async with asyncio.timeout(2):
            page = await bridge.read_local_profiles(
                lp.VIEW, {"session_id": "s", "limit": 15},
                profile_ref=stock.profile_ref_for_home(entry.home), authorize=lambda: None,
            )
        assert page["messages"][0]["text"] == "ok" and other not in calls

    asyncio.run(run())


def test_concurrent_project_reads_share_one_fetch(owner):
    bridge, entry = owner

    async def tree(*args, **kwargs):
        await asyncio.sleep(0)
        return {"projects": [{"id": "p", "name": "Project", "sessions": ["s"]}]}

    async def run():
        from hermes_mobile_bridge.stock_backend import _opaque_project_id

        bridge._native_http = AsyncMock(side_effect=tree)
        results = await asyncio.gather(*(bridge._read_session_projects(entry) for _ in range(4)))
        assert all(result == {"s": (_opaque_project_id("p"), "Project")} for result in results)
        bridge._native_http.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("reply", [
    {"execution_state": "stopped"}, {"execution_state": "cancelled"},
    {"execution_state": "interrupted"}, {"interrupted": True}, {"stopped": True}, {"ok": True},
])
@pytest.mark.parametrize("stale", [False, True])
def test_interrupt_normalizes_all_terminal_forms_without_stopping_next_turn(owner, reply, stale):
    bridge, entry = owner
    generation = 8 if stale else 7
    live = _LiveSessionState(
        attached=True, execution_generation=generation, execution_state="running",
        stage="tool", active_tool="test", streaming_text="new",
        pending={"ask": {"execution_generation": generation}},
    )
    bridge._live_sessions[entry.name, "s"] = live
    bridge._ws_rpc = AsyncMock(return_value={**reply, "execution_generation": 7})
    response = asyncio.run(bridge.interrupt_local_profile(entry.ref, "s", 7, authorize=lambda: None))
    assert response["stopped"] is not stale
    if stale:
        assert live.execution_generation == 8 and live.execution_state == "running"
        assert "ask" in live.pending and live.streaming_text == "new"
    else:
        assert live.execution_state == "idle" and not live.pending and not live.streaming_text
        assert live.stage is None and live.active_tool is None


def test_unversioned_interrupt_reconciles_newer_turn(owner):
    bridge, entry = owner
    bridge._ws_rpc = AsyncMock(side_effect=[
        {"interrupted": True}, {"running": True, "execution_generation": 8, "prompts": []},
    ])
    response = asyncio.run(bridge.interrupt_local_profile(entry.ref, "s", 7, authorize=lambda: None))
    assert not response["stopped"] and bridge._live_sessions[entry.name, "s"].execution_generation == 8
    assert bridge._ws_rpc.await_args.args[0] == "session.resume"


def test_unavailable_skills_do_not_poison_cache(owner):
    bridge, entry = owner
    bridge._ws_rpc = AsyncMock(side_effect=BackendUnavailable("busy"))
    bridge._native_http_any = AsyncMock(side_effect=[BackendUnavailable("busy"), {"skills": []}])

    def read():
        return asyncio.run(bridge.skills_local_profile(entry.ref, authorize=lambda: None))

    with pytest.raises(lp.LocalProfilesError) as exc:
        read()
    assert exc.value.code == "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE"
    assert not bridge._skills_cache
    assert read()["skills"] == []
    assert read()["count"] == 0
    assert bridge._native_http_any.await_count == 2


@pytest.mark.parametrize("length", [None, 2000])
@pytest.mark.parametrize("measured", [False, True])
def test_missing_context_is_distinct_from_zero(owner, length, measured):
    bridge, entry = owner

    async def rpc(method, *args, **kwargs):
        if method == "session.info":
            return {"model": "test", "context_length": length}
        if method == "session.stats" and measured:
            return {"context_tokens": 0}
        raise BackendUnavailable("no measurement")

    bridge._ws_rpc = rpc
    result = asyncio.run(bridge.controls_local_profile(entry.ref, "s", authorize=lambda: None))
    assert result["context_available"] is measured
    assert result["context_tokens"] == (0 if measured else None)
    assert result["context_percent"] == (0 if measured and length else None)
    assert result["context_length"] == length


@pytest.mark.parametrize("count", [255, 256, 257])
def test_push_preference_capacity_enforces_uniform_256_limit(mobile, count):
    _, bridge, app, _, _, headers = mobile

    async def run():
        bridge._ws_reader = asyncio.current_task()
        async with _client(app, headers) as client:
            url = "/mobile/v1/push/preferences"
            selection = [f"lp-{i:036d}" for i in range(count)]
            prefs = {"allowed_profiles": selection, "allowed_projects": [f"Project {i}" for i in range(count)]}
            response = await client.put(url, json=prefs)
            if count > 256:
                assert response.status_code == 422
                return
            assert response.status_code == 200
            saved = (await client.get(url)).json()
            assert all(saved[key] == value for key, value in prefs.items())

    asyncio.run(run())


@pytest.mark.parametrize("outcome", [None, "", "failed", "completed"])
def test_compaction_does_not_manufacture_a_success(mobile, outcome):
    store, bridge, app, ref, device, headers = mobile

    async def run():
        bridge._ws_reader = asyncio.current_task()
        async with _client(app, {**headers, lp.HEADER: ref}) as client:
            sent = await client.post(
                "/mobile/v1/sessions/sess-1/submissions",
                json={"submission_id": "retained", "text": "Test"},
            )
            assert sent.status_code == 200
            receipt = {**sent.json(), "status": "terminal", "outcome": outcome}
            assert app.state.persist_terminal_addressed_intent(device, "retained", ref, "sess-1", receipt)
            with store.transaction() as db:
                db.execute("UPDATE addressed_text_intents_v1 SET updated_at=1 WHERE submission_id='retained'")
            assert app.state.prune_addressed_intents(force=True) == 1
            result = await client.get("/mobile/v1/submissions/retained")
            assert result.status_code == 200
            assert result.json()["pruned"] and result.json()["outcome"] == outcome

    asyncio.run(run())


def test_inventory_prefers_resume_over_older_waiting_list(owner):
    bridge, entry = owner

    async def read(_pid, _verb, path, **kwargs):
        if path.endswith("/tree"):
            return {"projects": []}
        return {"sessions": [{"id": "s"}]}

    bridge._native_http = read
    bridge._ws_rpc = AsyncMock(side_effect=[
        {"sessions": [{"id": "s", "status": "waiting"}]},
        {"running": False, "execution_generation": 7, "prompts": []},
    ])
    page = asyncio.run(bridge._read_inventory(entry, limit=10))
    assert page["sessions"][0]["state"] == "idle"
    assert not page["sessions"][0].get("needs_input")


def test_usage_estimate_recomputes_percentage_of_the_same_measurement(owner):
    bridge, entry = owner

    async def rpc(method, *args, **kwargs):
        if method == "session.context_breakdown":
            return {"context_used": 0, "context_max": 200, "context_percent": 0}
        if method == "slash.exec":
            return {"output": "Context: ~100 / 200"}
        return {}

    bridge._ws_rpc = rpc
    result = asyncio.run(bridge.controls_local_profile(entry.ref, "s", authorize=lambda: None))
    assert result["context_tokens"] == 100
    assert result["context_estimated"] and result["context_percent"] == 50


def test_stream_gap_requests_resync_instead_of_joining_discontinuous_text(owner):
    bridge, entry = owner
    _emit(bridge, "message.delta", sequence=10, text="first")
    live = bridge._live_sessions[entry.name, "s"]
    live.attached = True
    _emit(bridge, "message.delta", sequence=12, text="third")
    assert live.streaming_text == "third" and not live.attached
    bridge._ws_rpc = AsyncMock(return_value={
        "running": True, "execution_generation": 7, "last_sequence": 12, "replay_epoch": "one",
    })
    asyncio.run(bridge._ensure_session_attached(entry, "s"))
    bridge._ws_rpc.assert_awaited_once()
    assert live.attached


def test_cancelled_project_waiter_does_not_cancel_shared_fetch(owner):
    bridge, entry = owner

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def tree(*args, **kwargs):
            started.set()
            await finish.wait()
            return {"projects": [{"id": "p", "name": "Project", "sessions": ["s"]}]}

        bridge._native_http = AsyncMock(side_effect=tree)
        one = asyncio.create_task(bridge._read_session_projects(entry))
        two = asyncio.create_task(bridge._read_session_projects(entry))
        await started.wait()
        one.cancel()
        with pytest.raises(asyncio.CancelledError):
            await one
        from hermes_mobile_bridge.stock_backend import _opaque_project_id

        finish.set()
        assert await two == {"s": (_opaque_project_id("p"), "Project")}
        bridge._native_http.assert_awaited_once()
        assert not bridge._project_reads

    asyncio.run(run())


def test_interrupt_without_version_does_not_reopen_a_known_newer_turn(owner):
    bridge, entry = owner
    live = _LiveSessionState(
        attached=True, execution_generation=8, execution_state="running", streaming_text="next",
    )
    bridge._live_sessions[entry.name, "s"] = live
    bridge._ws_rpc = AsyncMock(return_value={"interrupted": True})
    response = asyncio.run(bridge.interrupt_local_profile(entry.ref, "s", 7, authorize=lambda: None))
    assert not response["stopped"] and live.execution_generation == 8
    assert live.streaming_text == "next"
