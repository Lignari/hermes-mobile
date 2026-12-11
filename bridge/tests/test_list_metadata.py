import asyncio

from hermes_mobile_bridge.hermes_adapter import HermesBackend


def test_list_preserves_only_valid_sort_and_durable_flag_metadata(monkeypatch):
    backend = HermesBackend(profile="default")
    metadata = dict(started_at=10, last_active=20, input_tokens=30, output_tokens=40,
                    actual_cost_usd=0, estimated_cost_usd=0.2, pinned=True, unread=False)

    async def ensure():
        pass

    calls = []

    async def rpc(method, params):
        calls.append((method, params))
        return {"sessions": [dict(session_id=" Opaque\\Root ", title="test", **metadata,
                                  preview="NEVER", connection_id="NEVER", running=True),
                             dict(session_id="invalid", started_at=True, last_active=-1,
                                  input_tokens="30", output_tokens=float("inf"),
                                  actual_cost_usd=None, estimated_cost_usd=float("nan"),
                                  pinned=1, unread="false")]}

    monkeypatch.setattr(backend, "_ensure", ensure)
    monkeypatch.setattr(backend, "_rpc", rpc)
    rows = asyncio.run(backend.list_sessions())
    assert rows == [dict(session_id=" Opaque\\Root ", title="test", state="unknown", **metadata,
                        desktop_presentation={"schema_version": 1, "available": False},
                        desktop_presentation_source={"schema_version": 1, "available": False,
                                                     "coverage": "unavailable", "has_more": True}),
                    dict(session_id="invalid", title=None, state="unknown",
                         desktop_presentation={"schema_version": 1, "available": False},
                         desktop_presentation_source={"schema_version": 1, "available": False,
                                                      "coverage": "unavailable", "has_more": True})]
    assert calls == [("session.list", {"scope": "live", "limit": 200}),
                     ("session.list", {"scope": "stored", "limit": 200})]
