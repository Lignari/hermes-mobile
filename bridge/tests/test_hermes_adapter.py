"""L1: real loopback sockets, SYNTHETIC canonical owner, never production auth."""

import asyncio
import json
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.asyncio.server import serve

from hermes_mobile_bridge.hermes_adapter import BackendUnavailable, HermesBackend


def run(coro):
    return asyncio.run(coro)


@asynccontextmanager
async def owner(
    *,
    authority=True,
    error=None,
    silent=False,
    overrides=None,
    error_method="session.interrupt",
    tls=None,
):
    calls = []
    prompts = [
        {
            "kind": "clarify",
            "prompt_id": "question",
            "execution_generation": 7,
            "choices": ["yes"],
            "question": "Which?",
        },
        {
            "kind": "approval",
            "prompt_id": "exact",
            "execution_generation": 7,
            "choices": ["once", "deny", "always"],
            "command": "synthetic",
        },
    ]
    snapshot = {
        "session_id": "s:original",
        "stored_session_id": "s:original",
        "messages": [{"row_id": 41, "role": "assistant", "text": "hello"}],
        "display_messages": [{"row_id": 41, "role": "assistant", "text": "hello"}],
        "prompts": prompts,
        "pending": [{"admission_id": "queued"}],
        "execution_generation": 7,
        "running": False,
        "info": {"title": "Test"},
    }

    async def handle(ws):
        assert parse_qs(urlsplit(ws.request.path).query)["token"] == ["synthetic-token"]
        await ws.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "event",
                    "params": {
                        "type": "gateway.ready",
                        "payload": {"session_authority": authority},
                    },
                }
            )
            + "\n"
        )
        async for raw in ws:
            req = json.loads(raw)
            calls.append(req)
            method, params = req["method"], req["params"]
            if silent:
                continue
            results = {
                "runtime.describe": {
                    "instance_id": "synthetic-owner",
                    "profile_id": "native-profile-id",
                    "authority_epoch": 9,
                    "capabilities": ["durable-admission-v1"],
                },
                "session.list": {"sessions": [{"session_id": "s:original", "title": "Test"}]},
                "session.resume": snapshot,
                "session.create": snapshot,
                "prompt.submit": {
                    "admission_id": "a:exact",
                    "status": "queued",
                    "ref": {"profile_id": "native-profile-id", "session_id": "s:original"},
                    "execution_generation": None,
                    "outcome": None,
                },
                "approval.respond": {
                    "status": "already_resolved",
                    "prompt_id": params.get("prompt_id"),
                },
                "session.interrupt": {"execution_generation": 7, "execution_state": "idle"},
            }
            # Notifications and unrelated response IDs must not become this call's result.
            noise = {
                "jsonrpc": "2.0",
                "method": "event",
                "params": {"type": "message.delta", "payload": {"text": "not a result"}},
            }
            results.update(overrides or {})
            reply = {"jsonrpc": "2.0", "id": req["id"], "result": results.get(method, {})}
            if error and method == error_method:
                reply = {
                    "jsonrpc": "2.0",
                    "id": req["id"],
                    "error": {
                        "code": 4001,
                        "message": "do not expose server detail",
                        "data": {"reason": error},
                    },
                }
            await ws.send(
                json.dumps(noise)
                + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": "other", "result": {}})
                + "\n"
                + json.dumps(reply)
                + "\n"
            )

    async with serve(handle, "127.0.0.1", 0, ssl=tls) as server:
        port = server.sockets[0].getsockname()[1]
        scheme = "wss" if tls else "ws"
        backend = HermesBackend(
            f"{scheme}://127.0.0.1:{port}/api/ws", "synthetic-token", "my-profile"
        )
        try:
            yield backend, calls
        finally:
            await backend.close()


def test_inventory_keeps_new_live_only_session_and_stored_history(monkeypatch):
    # Explicit one-shot test fixtures: no owner connection or production data.
    inventories = {
        "live": [{"session_id": "new-empty", "title": "New", "execution_state": "idle"}],
        "stored": [{"session_id": "old-history", "title": "History"}],
    }
    calls = []
    b = HermesBackend(profile="my-profile")

    async def ensure():
        pass

    async def rpc(method, params):
        calls.append((method, params))
        return {"sessions": inventories[params["scope"]]}

    monkeypatch.setattr(b, "_ensure", ensure)
    monkeypatch.setattr(b, "_rpc", rpc)
    assert run(b.list_sessions()) == [
        {"session_id": "new-empty", "title": "New", "state": "idle", "desktop_presentation": {"schema_version": 1, "available": False}, "desktop_presentation_source": {"schema_version": 1, "available": False, "coverage": "unavailable", "has_more": True}},
        {"session_id": "old-history", "title": "History", "state": "unknown", "desktop_presentation": {"schema_version": 1, "available": False}, "desktop_presentation_source": {"schema_version": 1, "available": False, "coverage": "unavailable", "has_more": True}},
    ]
    assert calls == [
        ("session.list", {"scope": "live", "limit": 200}),
        ("session.list", {"scope": "stored", "limit": 200}),
    ]


def test_inventory_exact_dedup_live_metadata_and_result_bound(monkeypatch):
    # Deliberately oversized synthetic replies also exercise defensive local bounds.
    live = [
        {"session_id": "Exact", "title": "Live", "execution_state": "idle"},
        {"session_id": "Exact", "title": "Duplicate"},
        {"session_id": "exact", "title": "Distinct case"},
    ]
    stored = [
        {"session_id": "Exact", "title": "Stale", "execution_state": "running"},
        *[{"session_id": f"history-{i}"} for i in range(205)],
    ]
    b = HermesBackend(profile="my-profile")
    calls = []

    async def ensure():
        pass

    async def rpc(method, params):
        calls.append((method, params))
        return {"sessions": live if params["scope"] == "live" else stored}

    monkeypatch.setattr(b, "_ensure", ensure)
    monkeypatch.setattr(b, "_rpc", rpc)
    rows = run(b.list_sessions())
    assert len(rows) == 200
    assert len({r["session_id"] for r in rows}) == 200
    assert rows[:2] == [
        {"session_id": "Exact", "title": "Live", "state": "idle", "desktop_presentation": {"schema_version": 1, "available": False}, "desktop_presentation_source": {"schema_version": 1, "available": False, "coverage": "unavailable", "has_more": True}},
        {"session_id": "exact", "title": "Distinct case", "state": "unknown", "desktop_presentation": {"schema_version": 1, "available": False}, "desktop_presentation_source": {"schema_version": 1, "available": False, "coverage": "unavailable", "has_more": True}},
    ]
    assert rows[-1]["session_id"] == "history-197"
    assert calls == [
        ("session.list", {"scope": "live", "limit": 200}),
        ("session.list", {"scope": "stored", "limit": 200}),
    ]


@pytest.fixture
def native_message_snapshot():
    # Explicit synthetic fixture matching observed native keys, not production text.
    return {
        "session_id": "native-fixture",
        "messages": [
            {"role": "user", "content": "  Pytanie\nzażółć  ", "row_id": 101},
            {"role": "assistant", "content": "Odpowiedź\n🙂", "row_id": 102,
             "reasoning": "PRIVATE", "reasoning_content": "PRIVATE"},
        ],
        "prompts": [],
        "execution_generation": 7,
        "authority_epoch": 9,
        "revision": 11,
        "pending": [{"admission_id": "queued"}],
        "execution_state": "idle",
    }


def test_snapshot_projects_native_content_without_changing_contract(native_message_snapshot):
    b = HermesBackend()
    raw = native_message_snapshot
    snap = b._snapshot(raw, "native-fixture")
    assert snap == {
        "session_id": "native-fixture", "title": None,
        "messages": [
            {"id": 101, "role": "user", "text": "  Pytanie\nzażółć  "},
            {"id": 102, "role": "assistant", "text": "Odpowiedź\n🙂"},
        ],
        "pending": [], "state": "idle", "execution_generation": 7,
        "pending_admissions": [{"admission_id": "queued"}],
        "raw_message_count": 2, "raw_pending_admission_count": 1,
        "authority_epoch": 9, "revision": 11, "cwd": None,
        "history_coverage": {"coverage": "canonical-resume-snapshot", "atomic": False, "complete": None},
        "history_complete": None, "history_has_more": None, "history_archive_truncated": False,
    }
    with pytest.raises(BackendUnavailable, match="snapshot session mismatch"):
        b._snapshot(raw, "other")


def test_snapshot_omits_metadata_nontext_and_private_reasoning(native_message_snapshot):
    raw = native_message_snapshot
    raw["messages"] = [
        {"row_id": 1, "role": "user", "text": "legacy user"},
        {"row_id": 2, "role": "assistant", "text": "legacy assistant"},
        {"row_id": 3, "role": "assistant", "content": "", "text": "stale"},
        {"row_id": 4, "role": "session_meta", "content": None},
        {"row_id": 5, "role": "session_meta", "content": "PRIVATE"},
        {"row_id": 6, "role": "assistant", "content": None,
         "text": "stale", "reasoning_content": "PRIVATE"},
        {"row_id": 7, "role": "assistant", "content": {"text": "PRIVATE"}},
        {"row_id": 8, "role": "assistant", "reasoning": "PRIVATE"},
        {"row_id": 9, "role": "reasoning", "content": "PRIVATE"},
        {"row_id": 10, "role": "assistant", "content": [
            {"type": "reasoning", "text": "PRIVATE"},
            {"type": "text", "text": "unsupported parts"},
        ]},
        {"row_id": 11, "role": "assistant", "text": None},
        {"row_id": 12, "role": "user", "content": "native", "text": "stale"},
        {"row_id": 13, "role": "assistant", "content": 123},
    ]
    assert HermesBackend()._snapshot(raw)["messages"] == [
        {"id": 1, "role": "user", "text": "legacy user"},
        {"id": 2, "role": "assistant", "text": "legacy assistant"},
        {"id": 3, "role": "assistant", "text": "stale"},
        {"id": 6, "role": "assistant", "text": "stale"},
        {"id": 7, "role": "assistant", "text": ""},
        {"id": 8, "role": "assistant", "text": ""},
        {"id": 10, "role": "assistant", "text": "unsupported parts"},
        {"id": 11, "role": "assistant", "text": ""},
        {"id": 12, "role": "user", "text": "stale"},
        {"id": 13, "role": "assistant", "text": ""},
    ]


def test_client_debug_logs_never_contain_remote_token(caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="websockets.client")

    async def case():
        async with owner() as (b, _calls):
            await b.list_sessions()

    run(case())
    client_records = [r.getMessage() for r in caplog.records if r.name == "websockets.client"]
    assert all("synthetic-token" not in message for message in client_records)


def test_missing_config_fails_closed():
    async def case():
        b = HermesBackend()
        assert (await b.capabilities())["connected"] is False
        with pytest.raises(BackendUnavailable):
            await b.list_sessions()

    run(case())


def test_real_socket_normalization_and_exact_admission():
    async def case():
        async with owner() as (b, calls):
            caps = await b.capabilities()
            assert caps["connected"] is True
            assert caps["profile_id"] == "native-profile-id"
            rows = await b.list_sessions()
            assert rows[0]["state"] == "unknown"
            snap = await b.snapshot("s:original")
            assert snap["messages"] == [{"id": 41, "role": "assistant", "text": "hello"}]
            assert snap["pending"][0]["kind"] == "clarify"
            assert snap["execution_generation"] == 7
            receipt = await b.submit("s:original", "submission:unchanged", "test")
            assert receipt["status"] == "queued"
            assert receipt["admission_id"] == "a:exact"
            assert receipt["submission_id"] == "submission:unchanged"
            assert receipt["execution_generation"] is None
            assert all(
                c["params"]["profile"] == "my-profile"
                for c in calls
                if c["method"] != "runtime.describe"
            )
            assert next(c for c in calls if c["method"] == "runtime.describe")["params"] == {}
            submit = next(c for c in calls if c["method"] == "prompt.submit")
            assert submit["params"]["session_id"] == "s:original"
            await b.submit("s:original", "another-stable-id", "second test")
            submit = [c for c in calls if c["method"] == "prompt.submit"][-1]
            assert calls[calls.index(submit) - 1]["method"] == "session.resume"

    run(case())


def test_decision_targets_exact_prompt_not_first_and_rejects_clarify():
    async def case():
        async with owner() as (b, calls):
            with pytest.raises(BackendUnavailable):
                await b.decide("s:original", 7, "question", "once")
            with pytest.raises(BackendUnavailable):
                await b.decide("s:original", 7, "exact", "always")
            result = await b.decide("s:original", 7, "exact", "deny")
            assert result["status"] == "already_resolved"
            decisions = [c for c in calls if c["method"] == "approval.respond"]
            assert len(decisions) == 1
            assert decisions[0]["params"]["prompt_id"] == "exact"
            assert decisions[0]["params"]["execution_generation"] == 7

    run(case())


def test_stale_generation_closes_without_sending_decision():
    async def case():
        async with owner() as (b, calls):
            with pytest.raises(BackendUnavailable):
                await b.decide("s:original", 6, "exact", "once")
            assert b._ws is None
            assert not any(c["method"] == "approval.respond" for c in calls)

    run(case())


@pytest.mark.parametrize("reason", ["stale_generation", "permission_denied"])
def test_remote_refusal_not_success(reason):
    async def case():
        async with owner(error=reason) as (b, _calls):
            with pytest.raises(BackendUnavailable):
                await b.interrupt("s:original", 7)
            assert b._ws is None

    run(case())


def test_legacy_authority_rejected():
    async def case():
        async with owner(authority=False) as (b, calls):
            assert (await b.capabilities())["connected"] is False
            assert not calls

    run(case())


def test_timeout_bounded_and_closes():
    async def case():
        async with owner(silent=True) as (b, _calls):
            b._timeout = 0.05
            with pytest.raises(BackendUnavailable):
                await b.list_sessions()
            assert b._ws is None

    run(case())


def test_serialized_concurrent_calls_and_close():
    async def case():
        async with owner() as (b, calls):
            results = await asyncio.gather(*(b.snapshot("s:original") for _ in range(5)))
            assert len(results) == 5
            ids = [c["id"] for c in calls]
            assert len(ids) == len(set(ids))
            await b.close()
            with pytest.raises(BackendUnavailable):
                await b.snapshot("s:original")

    run(case())


@pytest.mark.parametrize(
    "url",
    [
        "ws://example.com/api/ws",
        "wss://example.com/api/ws?internal=x",
        "wss://user:pass@example.com/api/ws",
        "wss://example.com/api/ws?token=x",
    ],
)
def test_unsafe_config_rejected(url):
    async def case():
        b = HermesBackend(url, "synthetic-token")
        with pytest.raises(BackendUnavailable):
            await b.list_sessions()

    run(case())


def test_create_pending_interrupt_and_attachments_fail_closed(tmp_path):
    from hermes_mobile_bridge.store import Store
    store = Store(tmp_path / "synthetic-create-ledger.sqlite3", profile="my-profile")
    async def case():
        async with owner() as (b, calls):
            b.bind_metadata_store(store)
            assert (await b.create_session("new title", intent_scope=('my-profile', 'synthetic-phone')))["session_id"] == "s:original"
            create = next(c for c in calls if c["method"] == "session.create")
            assert set(create["params"]) == {"profile", "source", "request_id"}
            assert create["params"]["source"] == "gui"
            assert len(await b.pending("s:original")) == 2
            assert (await b.interrupt("s:original", 7))["execution_state"] == "idle"
            with pytest.raises(BackendUnavailable, match="BLOCKED_FILES"):
                await b.submit("s:original", "sub", "test", [{"path": "untrusted"}])
            assert not any(c["method"] == "prompt.submit" for c in calls)

    try:
        run(case())
    finally:
        store.close()


@pytest.mark.parametrize(
    "receipt",
    [
        {},
        {"voice_stopped": True},
        {"admission_id": "a", "status": "done"},
        {"admission_id": "a", "status": "queued", "ref": {"session_id": "different"}},
    ],
)
def test_unconfirmed_admission_never_retry_or_invent_success(receipt):
    async def case():
        async with owner(overrides={"prompt.submit": receipt}) as (b, calls):
            with pytest.raises(BackendUnavailable):
                await b.submit("s:original", "stable-id", "test")
            assert sum(c["method"] == "prompt.submit" for c in calls) == 1

    run(case())


def test_read_permission_required_even_if_describe_succeeds():
    async def case():
        async with owner(error="permission_denied", error_method="session.list") as (b, _calls):
            assert (await b.capabilities())["connected"] is False
            assert b._ws is None

    run(case())


def test_redirects_never_forward_token():
    async def case():
        targets = []

        async def destination(ws):
            targets.append(ws.request.path)

        async with serve(destination, "127.0.0.1", 0) as dest:
            port = dest.sockets[0].getsockname()[1]

            def redirect(connection, request):
                response = connection.respond(302, "redirect")
                response.headers["Location"] = f"ws://127.0.0.1:{port}/?token=synthetic-token"
                return response

            async with serve(destination, "127.0.0.1", 0, process_request=redirect) as src:
                b = HermesBackend(
                    f"ws://127.0.0.1:{src.sockets[0].getsockname()[1]}/api/ws", "synthetic-token"
                )
                b._timeout = 0.1
                with pytest.raises(BackendUnavailable):
                    await b.list_sessions()
                await b.close()
            assert targets == []

    run(case())


def test_real_wss_trust_and_untrusted_certificate(tmp_path, monkeypatch):
    import datetime
    import ipaddress
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from hermes_mobile_bridge import hermes_adapter

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-loopback")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "synthetic.pem", tmp_path / "synthetic-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)

    async def case():
        async with owner(tls=server_context) as (b, calls):
            assert (await b.capabilities())["connected"] is False
            assert not calls
        # Inject a test-only trust root into the transport; no trust-all production path.
        client_context = ssl.create_default_context(cafile=str(cert_path))
        real_connect = hermes_adapter._NoRedirectConnect

        def trusted_connect(*args, **kwargs):
            return real_connect(*args, ssl=client_context, **kwargs)

        monkeypatch.setattr(hermes_adapter, "_NoRedirectConnect", trusted_connect)
        async with owner(tls=server_context) as (b, calls):
            assert (await b.capabilities())["connected"] is True
            assert (await b.snapshot("s:original"))["session_id"] == "s:original"

    run(case())
