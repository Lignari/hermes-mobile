import asyncio
import json

import pytest
from test_api import setup as receipt_setup


@pytest.fixture(name='setup')
def fixture(tmp_path):
    # Canonical receipt refresh requires the original native owner tuple.
    for context in receipt_setup.__wrapped__(tmp_path):
        context[2]._binding = lambda: ('default', 'receipt-instance', 'receipt-profile', 9)
        yield context


@pytest.mark.parametrize('missing', [None, 'configured', 'connected', 'session_authority',
                                     'canonical_capabilities', 'method'])
def test_capability_requires_live_authority_contract(setup, missing):
    client, _, backend, _ = setup
    async def caps():
        result = {'configured': True, 'connected': True, 'session_authority': True,
                  'canonical_capabilities': ['durable-admission-v1']}
        if missing not in (None, 'method'):
            result.pop(missing)
        return result
    async def receipt(*args):
        raise AssertionError('capabilities do not read a receipt')
    backend.capabilities = caps
    if missing != 'method':
        backend.receipt = receipt
    assert client.get('/mobile/v1/capabilities').json()['correlated_receipts'] is (missing is None)


def test_unknown_reservation_and_foreign_device_never_lookup_receipt(setup):
    client, store, backend, _ = setup
    async def submit(*args):
        raise RuntimeError('transport lost')
    async def receipt(*args):
        raise AssertionError('must not guess admission')
    backend.submit, backend.receipt = submit, receipt
    body = {'submission_id': 'unknown', 'text': 'test'}
    posted = client.post('/mobile/v1/sessions/s1/submissions', json=body).json()
    assert client.get('/mobile/v1/submissions/unknown').json() == posted
    assert client.post('/mobile/v1/sessions/s1/submissions', json=body).json() == posted
    with store.transaction() as db:
        db.execute("UPDATE receipts SET device='foreign'")
    assert client.get('/mobile/v1/submissions/unknown').status_code == 404


def final(sid, aid):
    return {'session_id': sid, 'admission_id': aid, 'status': 'terminal',
            'outcome': 'completed', 'execution_generation': 7, 'authority_epoch': 9,
            'source': 'canonical_prompt_receipt', 'final_response': 'private final'}


def test_refresh_exact_receipt_no_transcript_and_no_resubmit(setup):
    client, store, backend, _ = setup
    async def receipt(sid, aid):
        assert (sid, aid) == ('s1', 'a1')
        return final(sid, aid)
    backend.receipt = receipt
    body = {'submission_id': 'm1', 'text': 'hello'}
    posted = client.post('/mobile/v1/sessions/s1/submissions', json=body).json()
    result = client.get('/mobile/v1/submissions/m1').json()
    assert result['reply'] == {'submission_id': 'm1', 'session_id': 's1',
        'admission_id': 'a1', 'final': True, 'text': 'private final',
        'source': 'canonical_prompt_receipt'}
    assert result['status'] == 'completed'
    stored = store.db.execute('SELECT result FROM receipts').fetchone()[0]
    assert 'private final' not in stored and 'reply' not in json.loads(stored)
    client.post('/mobile/v1/sessions/s1/submissions', json=body)
    assert backend.calls == ['m1']
    assert posted['session_id'] == 's1'


@pytest.mark.parametrize('status,expected', [('queued', 'accepted'), ('started', 'running'),
                                           ('unknown', 'unknown')])
def test_native_status_not_local_outbox(setup, status, expected):
    client, _, backend, _ = setup
    async def submit(sid, mid, text, attachments):
        return {'submission_id': mid, 'admission_id': 'a1', 'status': status}
    backend.submit = submit
    result = client.post('/mobile/v1/sessions/s1/submissions',
                         json={'submission_id': 'm', 'text': 'test'}).json()
    assert result['status'] == expected
    assert result['native_status'] == status and result['admission_id'] == 'a1'


@pytest.mark.parametrize('change', ['revoke', 'expiry', 'rotation', 'replacement'])
def test_receipt_reauth_after_await(setup, change):
    client, store, backend, device = setup
    client.post('/mobile/v1/sessions/s1/submissions', json={'submission_id': 'm', 'text': 't'})
    async def receipt(sid, aid):
        if change == 'revoke':
            store.revoke(device)
        elif change == 'expiry':
            with store.transaction() as db:
                db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))
        elif change == 'rotation':
            with store.transaction() as db:
                db.execute("UPDATE devices SET token_hash='different' WHERE id=?", (device,))
        else:
            # Replacing is explicit; approving an additional device is not revocation.
            store.revoke(device)
            invite = store.invite()
            replacement = store.request_pairing(invite, 'replacement')
            store.approve_pairing(replacement)
        await asyncio.sleep(0)
        return final(sid, aid)
    backend.receipt = receipt
    response = client.get('/mobile/v1/submissions/m')
    assert response.status_code == 401 and 'private final' not in response.text


def test_refresh_failure_never_replays_or_invents_final(setup):
    from hermes_mobile_bridge.hermes_adapter import BackendUnavailable
    client, _, backend, _ = setup
    client.post('/mobile/v1/sessions/s1/submissions', json={'submission_id': 'm', 'text': 't'})
    async def receipt(*args):
        raise BackendUnavailable('unknown')
    backend.receipt = receipt
    response = client.get('/mobile/v1/submissions/m').json()
    assert response['reply'] is None and response['receipt_refresh_unknown'] is True
    assert backend.calls == ['m']


@pytest.mark.parametrize('change', [{'session_id': 'other'}, {'admission_id': 'other'},
                                  {'source': 'snapshot'}, {'status': 'started'}])
def test_no_final_without_exact_projection(setup, change):
    client, _, backend, _ = setup
    client.post('/mobile/v1/sessions/s1/submissions', json={'submission_id': 'm', 'text': 't'})
    async def receipt(sid, aid):
        return {**final(sid, aid), **change}
    backend.receipt = receipt
    assert client.get('/mobile/v1/submissions/m').json()['reply'] is None


def test_unbound_legacy_receipt_never_reads_a_canonical_final(setup):
    client, _, backend, _ = setup
    del backend._binding
    called = []

    async def receipt(sid, aid):
        called.append((sid, aid))
        return final(sid, aid)

    backend.receipt = receipt
    client.post('/mobile/v1/sessions/s1/submissions', json={'submission_id': 'unbound', 'text': 't'})
    result = client.get('/mobile/v1/submissions/unbound').json()
    assert result['reply'] is None and result['authority_verified'] is False
    assert result['receipt_refresh_unknown'] is True
    assert called == []
