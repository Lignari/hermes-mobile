"""Synthetic producer contract cases; no RPC, model, private state or artifacts."""
import json
from pathlib import Path

import pytest

from hermes_mobile_bridge.hermes_adapter import HermesBackend

FIXTURE = Path(__file__).parent / "fixtures" / "transcript_projection.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_canonical_producer_to_snapshot(case):
    raw = {"session_id": "synthetic", "messages": [case["raw"]], "prompts": [],
           "authority_epoch": 9, "execution_generation": 7, "revision": 11}
    before = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    snapshot = HermesBackend()._snapshot(raw, "synthetic")
    assert snapshot["messages"] == [case["bridge"]]
    assert len(snapshot["messages"]) == 1  # hidden rows remain durable history rows
    assert snapshot["authority_epoch"] == 9
    assert snapshot["execution_generation"] == 7
    assert snapshot["revision"] == 11
    assert json.dumps(raw, ensure_ascii=False, sort_keys=True) == before


def test_empty_history_is_still_empty():
    assert HermesBackend()._snapshot({"session_id": "new", "messages": [], "prompts": []})["messages"] == []
