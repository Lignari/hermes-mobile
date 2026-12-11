"""Export actual ASGI response bodies for the Kotlin consumer contract test.

The upstream authority is an explicit test fixture. This is not a production
connection test and this module is never imported by the application.
"""
import json
import os
from pathlib import Path

import pytest
from test_api import setup as receipt_setup

from hermes_mobile_bridge.hermes_adapter import HermesBackend

fixture = pytest.fixture(name='setup')(receipt_setup.__wrapped__)


def fixture_destination(name):
    # Packaging invokes this same real producer from its isolated source root.
    # An explicit override keeps targeted verifier runs out of the canonical tree.
    override = os.environ.get('HERMES_MOBILE_CONTRACT_FIXTURES')
    directory = Path(override) if override else Path(__file__).resolve().parents[2] / 'contracts/fixtures'
    directory.mkdir(parents=True, exist_ok=True)
    return directory / name


def test_export_canonical_lifecycle_for_android_consumer(setup):
    client, store, backend, _ = setup
    phase = {'status': 'queued'}

    def native(sid):
        raw = {'admission_id': 'contract-admission', 'ref': {'session_id': sid},
               'status': phase['status'], 'execution_generation': 7, 'authority_epoch': 9}
        if phase['status'] == 'terminal':
            raw.update(outcome='completed', result={
                'completed': True, 'final_response': 'CONTRACT_FIXTURE_FINAL_NOT_PRODUCTION'})
        return raw

    # Stub only the upstream RPC transport. Execute the production adapter,
    # projections and ASGI routes, rather than hand-writing a mobile response.
    producer = HermesBackend()

    async def operation(fn):
        return await fn()

    async def rpc(method, params):
        if method == 'session.list':
            return {'sessions': [{'session_id': 'contract-session', 'execution_state': 'idle'}]}
        assert params['session_id'] == 'contract-session'
        if method == 'session.info':
            return {'session_id': 'contract-session', 'profile_id': 'contract-profile'}
        if method == 'session.resume':
            return {'session_id': 'contract-session', 'messages': [], 'display_messages': [], 'pending': [], 'prompts': []}
        if method == 'prompt.submit':
            assert params['text'] == 'CONTRACT_FIXTURE_PROMPT'
            backend.calls.append(params['submission_id'])
        else:
            assert method == 'prompt.receipt'
            assert params['admission_id'] == 'contract-admission'
            assert params['include_result'] is True
        return native(params['session_id'])

    producer._operation, producer._rpc = operation, rpc
    producer._binding = lambda: ('default', 'contract-instance', 'contract-profile', 9)
    backend._binding = producer._binding
    backend.submit, backend.receipt = producer.submit, producer.receipt
    backend.list_sessions = producer.list_sessions
    body = {'submission_id': 'contract-submission', 'text': 'CONTRACT_FIXTURE_PROMPT'}
    response = client.post('/mobile/v1/sessions/contract-session/submissions', json=body)
    assert response.status_code == 200
    responses = [response.json()]
    for status in ('started', 'terminal'):
        phase['status'] = status
        response = client.get('/mobile/v1/submissions/contract-submission')
        assert response.status_code == 200
        responses.append(response.json())
    assert [r['status'] for r in responses] == ['accepted', 'running', 'completed']
    assert backend.calls == ['contract-submission']
    persisted = store.db.execute('SELECT result FROM receipts').fetchone()[0]
    assert 'CONTRACT_FIXTURE_FINAL_NOT_PRODUCTION' not in persisted
    destination = fixture_destination('receipt-roundtrip.json')
    destination.write_text(json.dumps({
        'synthetic_authority_fixture_not_production': True,
        'producer': 'create_app ASGI HTTP responses; project_native; mobile_metadata',
        'responses': responses,
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def test_export_actual_pairing_http_contract_for_android(setup):
    client, store, _, _ = setup
    invitation = store.invite()
    client.headers.clear()
    requested = client.post('/mobile/v1/pairings', json={
        'pair_token': invitation, 'device_name': 'SYNTHETIC_CONTRACT_PHONE'})
    assert requested.status_code == 200
    started = requested.json()
    pairing_id = started['pairing_id']
    url = f'/mobile/v1/pairings/{pairing_id}'
    waiting = client.get(url, params={'pair_token': invitation})
    assert waiting.status_code == 200 and waiting.json()['status'] == 'pending'
    # This explicitly simulates the trusted PC's existing approval operation.
    store.approve_pairing(pairing_id)
    delivered = client.get(url, params={'pair_token': invitation})
    assert delivered.status_code == 200
    approved = delivered.json()
    assert approved['pairing_id'] == pairing_id and approved['status'] == 'approved'
    assert approved['access_token'] and approved['refresh_token']
    assert approved['token_type'] == 'Bearer' and approved['expires_in'] > 0
    # Do not commit random credential-like strings, even from the test-only ASGI
    # world. Redact only these values; IDs, statuses, types and expiry are actual
    # production HTTP output from this explicit synthetic client/PC lifecycle.
    approved = {**approved, 'access_token': 'synthetic-access',
                'refresh_token': 'synthetic-refresh'}
    document = {
        'synthetic_authority_fixture_not_production': True,
        'credentials_replaced_with_obvious_test_values': True,
        'producer': 'create_app ASGI + Store request/poll/approve_pairing',
        'started': started, 'waiting': waiting.json(), 'approved': approved,
    }
    destination = fixture_destination('pairing-roundtrip.json')
    destination.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n',
                           encoding='utf-8')
