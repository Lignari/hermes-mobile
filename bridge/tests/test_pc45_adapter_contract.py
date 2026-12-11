"""Synthetic adapter seams, not fabricated live RPC output."""
import asyncio

import pytest

from hermes_mobile_bridge.hermes_adapter import BackendUnavailable, HermesBackend


def raw_snapshot(**extra):
    return {"session_id":"synthetic-fresh", "messages":[], "prompts":[], "pending":[], **extra}


def client(monkeypatch, reply):
    from hermes_mobile_bridge.store import Store
    b = HermesBackend()
    b.bind_metadata_store(Store(':memory:'))
    b._description = {'instance_id': 'synthetic-owner', 'profile_id': 'synthetic/default', 'authority_epoch': 1}
    calls = []
    renamed = {}
    async def ensure():
        pass
    async def rpc(method, params):
        calls.append((method, params))
        if method == 'session.mutate':
            assert params['operation'] == 'rename'
            renamed.update(title=params['payload']['title'], revision=params['expected_revision'] + 1)
            return {'session_id': 'synthetic-fresh', 'operation': 'rename', **renamed}
        if method == 'session.resume' and renamed:
            return {**reply, 'display_messages': [], 'info': {'title': renamed['title']},
                    'revision': renamed['revision']}
        return reply
    monkeypatch.setattr(b, '_ensure', ensure)
    monkeypatch.setattr(b, '_rpc', rpc)
    return b, calls


@pytest.mark.parametrize("hint",["", "Nowa rozmowa", "A named display hint", "   "])
def test_fresh_create_never_uses_title_as_existing_session_selector(monkeypatch,hint):
    b, calls = client(monkeypatch, raw_snapshot(revision=0, execution_generation=0,
                                              authority_epoch=1, message_count=0))
    result = asyncio.run(b.create_session(hint, intent_scope=('default', 'synthetic-phone')))
    assert result['session_id'] == 'synthetic-fresh'
    creates = [call for call in calls if call[0] == 'session.create']
    assert len(creates) == 1
    assert 'title' not in creates[0][1]
    assert creates[0][1]['source'] == 'gui'
    assert len(creates[0][1]['request_id']) == 32
    if hint.strip():
        rename = next(call for call in calls if call[0] == 'session.mutate')
        assert rename[1]['payload'] == {'title': hint}
        assert result['naming_status'] == 'applied' and result['title'] == hint


def test_resume_explicitly_requests_authoritative_projection(monkeypatch):
    b,calls=client(monkeypatch,raw_snapshot(display_messages=[]))
    asyncio.run(b.snapshot("synthetic-fresh"))
    assert calls==[("session.resume",{"session_id":"synthetic-fresh","display_projection":True})]


def test_requested_projection_must_not_fall_back_to_raw_history(monkeypatch):
    b,_=client(monkeypatch,raw_snapshot())
    with pytest.raises(BackendUnavailable):
        asyncio.run(b.snapshot("synthetic-fresh"))


def test_empty_projection_preserves_independent_raw_counts():
    raw=raw_snapshot(messages=[{"role":"assistant","content":"synthetic hidden handoff"}],
                     display_messages=[],pending=[{"admission_id":"synthetic-queued"}])
    result=HermesBackend()._snapshot(raw)
    assert result["messages"]==[]
    assert result["raw_message_count"]==1
    assert result["raw_pending_admission_count"]==1
    assert len(result["pending_admissions"])==1


@pytest.mark.parametrize("projection",[None,{},"[]",False])
def test_malformed_projection_is_not_raw_history_fallback(projection):
    with pytest.raises(BackendUnavailable):
        HermesBackend()._snapshot(raw_snapshot(display_messages=projection))


def test_missing_raw_admission_list_does_not_claim_zero():
    raw=raw_snapshot()
    raw.pop("pending")
    assert HermesBackend()._snapshot(raw)["raw_pending_admission_count"] is None
