"""Synthetic presentation contract tests. Prepared during implementation; NOT_RUN."""
import asyncio

import pytest

from hermes_mobile_bridge.hermes_adapter import HermesBackend


def projection(dot="idle"):
    return dict(schema_version=1, available=True, project_id="real-project", project_name="Registry", project_color="#aabbcc", dot_state=dot, status_bucket="working" if dot in {"stalled", "background"} else dot, running_arc=dot in {"working", "stalled"}, is_archived=False)


@pytest.mark.parametrize("dot", ["needs-input", "working", "stalled", "background", "unread", "draft", "idle"])
def test_projection_preserves_only_allowed_fields(dot):
    expected = projection(dot)
    assert HermesBackend._presentation({**expected, "messages": ["private"], "tools": {}}) == expected
    assert HermesBackend._presentation({**expected, "running_arc": not expected["running_arc"]}) == {"schema_version": 1, "available": False}


@pytest.mark.parametrize("value", [None, {}, {"schema_version": True, "available": True}, {**projection(), "dot_state": []}, {**projection(), "project_name": "x" * 513}, {**projection(), "project_id": None}, {**projection(), "available": False}])
def test_invalid_or_unavailable_never_becomes_idle(value):
    assert HermesBackend._presentation(value) == {"schema_version": 1, "available": False}


def test_adapter_read_preserves_projection_coverage_and_qol_without_resume():
    async def scenario():
        backend = HermesBackend()
        calls = []
        async def rpc(method, params):
            calls.append((method, params))
            return {"sessions": [{"session_id": "opaque", "running": True, "pinned": True, "unread": False, "input_tokens": 12, "desktop_presentation": projection("background")}], "desktop_presentation_source": {"schema_version": 1, "available": True, "coverage": "loaded-inventory", "has_more": True}}
        async def operation(fn):
            return await fn()
        backend._rpc, backend._operation = rpc, operation
        rows = await backend.list_sessions()
        assert len(rows) == 1
        assert rows[0]["state"] == "unknown"
        assert rows[0]["desktop_presentation"] == projection("background")
        assert rows[0]["desktop_presentation_source"]["has_more"] is True
        assert rows[0]["pinned"] is True and rows[0]["input_tokens"] == 12
        assert [method for method, _ in calls] == ["session.list", "session.list"]
    asyncio.run(scenario())


def test_adapter_honors_unavailable_source_even_if_row_contains_projection():
    async def scenario():
        backend = HermesBackend()
        async def rpc(*_):
            return {"sessions": [{"session_id": "opaque", "desktop_presentation": projection("working")}], "desktop_presentation_source": {"schema_version": 1, "available": False}}
        async def operation(fn):
            return await fn()
        backend._rpc, backend._operation = rpc, operation
        rows = await backend.list_sessions()
        assert rows[0]["desktop_presentation"] == {"schema_version": 1, "available": False}
        assert rows[0]["desktop_presentation_source"]["has_more"] is True
    asyncio.run(scenario())
