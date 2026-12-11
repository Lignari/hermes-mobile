"""Synthetic canonical resume contract; no gateway import, RPC or private history.

Producer evidence: installed gateway/session_controls.py:97-103,628-634 and
canonical_sessions.py:58-74,137-142. `messages` is stored history; only explicitly
requested `display_messages` is the producer-owned presentation projection.
"""
import copy

import pytest

from hermes_mobile_bridge.hermes_adapter import HermesBackend
from hermes_mobile_bridge.transcript import project_message


def test_canonical_display_projection_is_not_raw_history():
    raw = {
        "session_id": "synthetic-display-contract",
        "messages": [
            {"row_id": 1, "role": "assistant", "content": "Synthetic model handoff"},
            {"row_id": 2, "role": "user", "content": "Synthetic internal notice"},
            {"row_id": 3, "role": "assistant", "content": "Visible reply"},
        ],
        "display_messages": [
            {"row_id": 3, "role": "assistant", "text": "Visible reply"},
        ],
        "prompts": [],
    }
    before = copy.deepcopy(raw)
    projected = HermesBackend()._snapshot(raw, raw["session_id"])
    assert raw == before
    assert projected["messages"] == [
        {"id": 3, "role": "assistant", "text": "Visible reply"},
    ]


@pytest.mark.parametrize("text", [
    "Synthetic compression summary: keep this authored explanation.",
    "[System: this is an authored example, not a typed machine notice]",
    "[System note: Your previous turn was interrupted mid-run (quoted example)]",
    '```json\n{"model_only":true,"path":"D:/work/summary.json"}\n```',
    "C:\\work\\compression-summary.txt",
])
@pytest.mark.parametrize("role", ["user", "assistant"])
def test_untyped_prose_is_not_a_visibility_signal(role, text):
    assert project_message({"row_id": 7, "role": role, "content": text}) == {
        "id": 7, "role": role, "text": text,
    }


@pytest.mark.parametrize("visibility", [
    {"display_kind": "hidden"},
    {"display_metadata": {"model_only": True}},
    {"display_metadata": '{"model_only":true}'},
])
def test_explicit_producer_visibility_hides_handoff_without_text_sniffing(visibility):
    raw = {"row_id": 8, "role": "assistant",
           "content": "Synthetic compression handoff with code and paths", **visibility}
    before = copy.deepcopy(raw)
    projected = project_message(raw)
    assert projected["id"] == 8
    assert projected["role"] == "assistant"
    assert projected["hidden"] is True
    assert projected["text"] == ""
    assert raw == before
