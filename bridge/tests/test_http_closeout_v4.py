"""Public V4 HTTP regression SOURCES. Not run before the parent source freeze."""
import hashlib

import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store

BINDING = ('default', 'instance', 'opaque-profile', 7)
SID = 'literal-beyond-200'


class HttpOwner:
    _expected_runtime = BINDING[1:]

    def __init__(self):
        self.calls = []
        self.receipts = {}
        self.revoke = None

    def _binding(self):
        return BINDING

    async def capabilities(self):
        return dict(configured=True, connected=True, session_authority=True, profile='default',
            instance_id=BINDING[1], profile_id=BINDING[2], authority_epoch=7,
            document_admission=True, pdf_attachments=True, max_document_bytes=4*1024*1024,
            attachments=True, files=True,
            canonical_capabilities=['durable-admission-v1', 'local-pdf-admission-v1', 'queued-only-cancel-v1'],
            max_document_attachments=1, queued_admission_cancel=True,
            sessions_pagination_available=True, history_pagination_available=True)

    async def list_sessions(self):
        raise AssertionError('bounded/all-session listing must not authorize exact targets')

    async def exact_session_access(self, session_id, *, authorize=None):
        if authorize:
            authorize()
        assert session_id == SID
        return {'session_id': session_id, 'source': 'canonical-session-info-exact-read'}

    async def snapshot(self, session_id, *, authorize=None):
        if authorize:
            authorize()
        assert session_id == SID
        return {'session_id': SID, 'messages': [], 'pending': [], 'revision': 3,
                'execution_generation': 0, 'raw_message_count': 0, 'raw_pending_admission_count': 0}

    async def session_inventory(self, *, cursor=None, authorize=None, intent_scope=None):
        authorize()
        self.calls.append(('inventory', cursor, intent_scope))
        return {'sessions': [{'session_id': SID}], 'has_more': cursor is None,
                'next_cursor': 'source-bound' if cursor is None else None, 'atomic': False,
                'complete': cursor is not None, 'pagination_available': True}

    async def session_history(self, session_id, *, cursor=None, authorize=None, intent_scope=None):
        authorize()
        self.calls.append(('history', session_id, cursor, intent_scope))
        return {'session_id': SID, 'messages': [{'id': 'literal-id', 'role': 'user', 'text': 'Literal'}],
                'has_more': False, 'complete': True, 'pagination_available': True, 'atomic': False}

    async def submit(self, session_id, submission_id, text, attachments=None, *, authorize=None):
        authorize()
        assert session_id == SID
        self.calls.append(('submit', attachments))
        ref = attachments[0]
        assert ref['data'].startswith(b'%PDF-') and 'path' not in ref
        documents = [{'mime': 'application/pdf', 'filename': 'mobile.pdf',
                      'size': ref['size'], 'sha256': ref['sha256']}]
        receipt = dict(submission_id=submission_id, session_id=SID,
            admission_id='canonical-admission', status='queued', outcome=None,
            documents=documents, execution_generation=None, authority_epoch=7,
            source='canonical_prompt_receipt')
        self.receipts['canonical-admission'] = receipt
        return receipt

    async def receipt(self, session_id, admission_id, *, authorize=None):
        authorize()
        return self.receipts[admission_id]

    async def cancel_admission(self, session_id, admission_id, request_id, *, authorize=None, intent_scope=None):
        authorize()
        self.calls.append(('cancel', session_id, admission_id, request_id, intent_scope))
        if self.revoke:
            self.revoke()
        return {'session_id': session_id, 'admission_id': admission_id, 'request_id': request_id,
            'operation': 'queued_cancel', 'queued_only': True, 'status': 'applied',
            'native_status': 'terminal', 'outcome': 'cancelled', 'authority_verified': True,
            'intent_binding': list(BINDING), 'source': 'canonical_prompt_receipt'}

    async def close(self):
        pass


@pytest.fixture
def http_owner(tmp_path):
    store = Store(tmp_path / 'v4.sqlite3')
    invitation = store.invite()
    device = store.request_pairing(invitation, 'synthetic-phone')
    store.approve_pairing(device)
    token = store.poll_pairing(device, invitation)['access_token']
    owner = HttpOwner()
    app = create_app(store, owner, tmp_path / 'files', allow_loopback_http=True)
    with TestClient(app, base_url='http://127.0.0.1', headers={
            'Authorization': 'Bearer ' + token, 'X-Hermes-Mobile-Protocol': '2'}) as client:
        yield client, owner, store, device
    store.close()


def upload_and_submit(client):
    data = b'%PDF-1.7\nsynthetic source fixture'
    staged = client.post('/mobile/v1/uploads', data={'session_id': SID},
        files={'file': ('input.pdf', data, 'application/pdf')})
    assert staged.status_code == 200 and staged.json()['admitted'] is False
    assert staged.json()['document_admission_available'] is True
    ref = staged.json()['artifact_id']
    response = client.post(f'/mobile/v1/sessions/{SID}/submissions', json={
        'submission_id': 'submission', 'text': 'PDF', 'attachments': [ref]})
    assert response.status_code == 200
    expected = [{'mime': 'application/pdf', 'filename': 'mobile.pdf', 'size': len(data),
                 'sha256': hashlib.sha256(data).hexdigest()}]
    assert response.json()['documents'] == expected
    assert response.json()['expected_documents'] == expected
    return response.json()


def test_http_cursor_history_and_selected_literal_beyond_first200(http_owner):
    client, owner, store, device = http_owner
    page = client.get('/mobile/v1/sessions').json()
    assert page['has_more'] and not page['complete']
    final = client.get('/mobile/v1/sessions', params={'cursor': page['next_cursor']}).json()
    assert final['complete'] and owner.calls[-1] == ('inventory', 'source-bound', ('default', device))
    response = client.get(f'/mobile/v1/sessions/{SID}/history')
    assert response.status_code == 200 and response.json()['messages'][0]['id'] == 'literal-id'
    client.headers['X-Hermes-Mobile-Protocol'] = '1'
    assert client.get(f'/mobile/v1/sessions/{SID}/history').status_code == 409


def test_http_pdf_canonical_evidence_receipt_and_cancel_contract(http_owner):
    client, owner, store, device = http_owner
    result = upload_and_submit(client)
    refreshed = client.get('/mobile/v1/submissions/submission')
    assert refreshed.status_code == 200 and refreshed.json()['documents'] == result['documents']
    url = f'/mobile/v1/sessions/{SID}/admissions/canonical-admission/cancel'
    assert client.post(url, json={'request_id': 'cancel', 'queued_only': False}).status_code == 422
    response = client.post(url, json={'request_id': 'cancel'})
    assert response.status_code == 200 and response.json()['outcome'] == 'cancelled'
    assert owner.calls[-1] == ('cancel', SID, 'canonical-admission', 'cancel', ('default', device))
    assert client.post(url.replace('canonical-admission', 'foreign'), json={'request_id': 'x'}).status_code == 404


def test_http_pdf_receipt_mismatch_does_not_replace_original_evidence(http_owner):
    client, owner, store, device = http_owner
    result = upload_and_submit(client)
    owner.receipts['canonical-admission']['documents'] = []
    refreshed = client.get('/mobile/v1/submissions/submission').json()
    assert refreshed['receipt_refresh_unknown'] is True
    assert refreshed['expected_documents'] == result['expected_documents']


def test_http_revoke401_wins_after_cancel_dispatch(http_owner):
    client, owner, store, device = http_owner
    upload_and_submit(client)
    owner.revoke = lambda: store.revoke(device)
    response = client.post(f'/mobile/v1/sessions/{SID}/admissions/canonical-admission/cancel',
                           json={'request_id': 'cancel'})
    assert response.status_code == 401


def test_exact_beyond200_readback_does_not_resume_or_list_again(http_owner):
    client, owner, _, _ = http_owner
    resumed = []
    original = owner.snapshot

    async def once(session_id, *, authorize=None):
        resumed.append(session_id)
        return await original(session_id, authorize=authorize)

    owner.snapshot = once
    response = client.get(f'/mobile/v1/sessions/{SID}/snapshot')
    assert response.status_code == 200
    assert resumed == [SID]


@pytest.mark.parametrize('change,expected', [('runtime', 403), ('profile', 403),
    ('revoke', 401), ('revoke-profile', 401), ('expiry', 401), ('rotation', 401), ('membership', 404)])
@pytest.mark.parametrize('lost_reply', [False, True])
def test_exact_readback_preserves_all_fences(http_owner, change, expected, lost_reply):
    client, owner, store, device = http_owner

    async def exact(session_id, *, authorize=None):
        if change == 'runtime':
            owner._expected_runtime = ('changed', 'profile', 8)
        elif change == 'profile':
            store._profile = 'changed'
        elif change == 'revoke':
            store.revoke(device)
        elif change == 'revoke-profile':
            store.revoke(device)
            store._profile = 'changed'
        elif change in {'expiry', 'rotation'}:
            with store.transaction() as db:
                if change == 'expiry':
                    db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))
                else:
                    db.execute("UPDATE devices SET token_hash='rotated' WHERE id=?", (device,))
        if lost_reply:
            raise RuntimeError('synthetic exact read lost ACK')
        return {'session_id': 'foreign' if change == 'membership' else session_id}

    owner.exact_session_access = exact
    response = client.get(f'/mobile/v1/sessions/{SID}/snapshot')
    assert response.status_code == (503 if lost_reply and change == 'membership' else expected)
    assert 'messages' not in response.json()


def test_pdf_requires_canonical_admission_even_when_legacy_attachments_true(http_owner):
    client, owner, _, _ = http_owner
    original = owner.capabilities

    async def legacy_caps():
        return {**await original(), 'document_admission': False}

    owner.capabilities = legacy_caps
    staged = client.post('/mobile/v1/uploads', data={'session_id': SID},
        files={'file': ('input.pdf', b'%PDF-1.7\nfixture', 'application/pdf')})
    assert staged.status_code == 200 and not staged.json()['document_admission_available']
    response = client.post(f'/mobile/v1/sessions/{SID}/submissions', json={
        'submission_id': 'no-admission', 'text': 'PDF', 'attachments': [staged.json()['artifact_id']]})
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'DOCUMENT_ADMISSION_UNAVAILABLE'
    assert not any(call[0] == 'submit' for call in owner.calls)


def test_revocation_wins_even_when_cancel_reply_is_lost(http_owner):
    client, owner, store, device = http_owner
    upload_and_submit(client)

    async def lost(*args, authorize=None, intent_scope=None):
        authorize()
        store.revoke(device)
        raise RuntimeError('synthetic lost cancellation ACK')

    owner.cancel_admission = lost
    response = client.post(f'/mobile/v1/sessions/{SID}/admissions/canonical-admission/cancel',
        json={'request_id': 'lost-cancel'})
    assert response.status_code == 401
