"""V4 regression SOURCES. NOT RUN during source-only closeout."""
import asyncio
import hashlib
from functools import wraps

import pytest

from hermes_mobile_bridge.channel_config import validate_channel_gates
from hermes_mobile_bridge.hermes_adapter import BackendUnavailable, HermesBackend
from hermes_mobile_bridge.receipts import mobile_metadata, project_native
from hermes_mobile_bridge.session_metadata_gate import valid_base_params, valid_channel_params

BINDING = ('default', 'instance', 'opaque-profile', 7)


def run_async(fn):
    """Match the existing asyncio.run suite without adding pytest-asyncio."""
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


class PageBackend(HermesBackend):
    def __init__(self):
        super().__init__()
        self._description = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), BINDING[1:], strict=True))
        self._description['mobile_inventory_available'] = True
        self.calls = []

    async def _operation(self, fn):
        return await fn()

    async def _rpc(self, method, params):
        if method != 'session.inventory.page':
            raise BackendUnavailable('optional presentation unavailable')
        self.calls.append((method, params))
        offset = params['offset']
        return {'schema_version': 1, 'available': True, 'profile': 'default',
            'owner': dict(zip(('instance_id', 'profile_id', 'authority_epoch'), BINDING[1:], strict=True)),
            'coverage': 'owner-http-supported-default-inventory', 'atomic': False,
            'sessions': [{'session_id': 'pin'}, {'session_id': str(offset)}],
            'pagination': {'offset': offset, 'limit': 100, 'returned': 2,
                'total': 250, 'has_more': offset < 200,
                'next_offset': offset + 100 if offset < 200 else None}}


@run_async
async def test_inventory_real_offsets_pin_dedupe_and_exact_caller_cursor():
    backend = PageBackend()
    page = await backend.session_inventory(intent_scope=('default', 'caller'))
    assert [r['session_id'] for r in page['sessions']] == ['pin', '0']
    second = await backend.session_inventory(cursor=page['next_cursor'], intent_scope=('default', 'caller'))
    assert [r['session_id'] for r in second['sessions']] == ['100']
    assert backend.calls[-1][1]['offset'] == 100  # never +returned including backfilled pins
    with pytest.raises(BackendUnavailable):
        await backend.session_inventory(cursor=second['next_cursor'], intent_scope=('default', 'different'))
    final = await backend.session_inventory(cursor=second['next_cursor'], intent_scope=('default', 'caller'))
    assert final['complete'] is True and final['next_cursor'] is None and final['atomic'] is False


@run_async
async def test_cursor_rejects_changed_owner_before_page_dispatch():
    backend = PageBackend()
    page = await backend.session_inventory(intent_scope=('default', 'caller'))
    backend._description['authority_epoch'] = 8
    before = len(backend.calls)
    with pytest.raises(BackendUnavailable):
        await backend.session_inventory(cursor=page['next_cursor'], intent_scope=('default', 'caller'))
    assert len(backend.calls) == before


def test_four_independent_gates_default_closed_and_strict_native_cancel():
    assert all(validate_channel_gates()[k] is False for k in ('inventory', 'history', 'documents', 'cancel'))
    exact = dict(profile='default', session_id='literal', admission_id='admitted', queued_only=True)
    assert valid_channel_params('prompt.cancel', exact)
    for value in (False, None, 1):
        assert not valid_channel_params('prompt.cancel', {**exact, 'queued_only': value})
    assert not valid_channel_params('prompt.cancel', {**exact, 'execution_generation': 2})
    assert valid_base_params('prompt.submit', dict(profile='default', session_id='s', submission_id='r',
        text='PDF', attachments=[{'path': 'owner-chosen', 'mime': 'application/pdf'}]))


def test_pdf_evidence_survives_projection_without_owner_path():
    documents = [{'mime': 'application/pdf', 'filename': 'mobile.pdf', 'size': 12,
                  'sha256': hashlib.sha256(b'%PDF-1.7\nEOF').hexdigest()}]
    raw = dict(admission_id='a', ref={'session_id': 's'}, status='queued', documents=documents)
    projected = project_native(raw, 's', 'a')
    assert projected['documents'] == documents
    assert mobile_metadata(projected, 'r', 's')['documents'] == documents
    with pytest.raises(ValueError):
        project_native({**raw, 'documents': [{**documents[0], 'path': 'private-owner-path'}]}, 's')


def test_pdf_staging_is_not_admission_and_integrity_is_exact():
    from hermes_mobile_bridge.documents import document_params, staged_ref
    data = b'%PDF-1.7\nEOF'
    ref = {'data': data, 'mime': 'application/pdf', 'size': len(data),
           'sha256': hashlib.sha256(data).hexdigest(), 'session_id': 's'}
    params = document_params(ref, 's')
    assert set(params) == {'session_id', 'content_base64', 'mime', 'filename'}
    ack = {'session_id': 's', 'staged': True, 'path': 'owner-stage', 'mime': 'application/pdf',
           'filename': 'mobile.pdf', 'size': len(data), 'sha256': ref['sha256']}
    assert staged_ref(ack, ref, 's') == {'path': 'owner-stage', 'mime': 'application/pdf'}
    with pytest.raises(ValueError):
        staged_ref({**ack, 'sha256': '0' * 64}, ref, 's')


def test_canonical_snapshot_coverage_survives_empty_display_and_raw_empty_is_separate():
    backend = HermesBackend()
    coverage = {'coverage': 'owner-display-history-snapshot', 'atomic': False,
        'source_returned': 0, 'display_returned': 0, 'archived_omitted': True, 'complete': False}
    raw = {'session_id': 's', 'messages': [], 'display_messages': [], 'prompts': [],
           'pending': [], 'history_coverage': coverage}
    result = backend._snapshot(raw, 's', display_required=True)
    assert result['history_coverage'] == coverage
    assert result['history_complete'] is False and result['history_archive_truncated'] is True
    assert result['raw_message_count'] is None  # omitted archive cannot prove raw empty
    without = backend._snapshot({k: v for k, v in raw.items() if k != 'history_coverage'}, 's')
    assert without['history_complete'] is None


@run_async
async def test_actual_adapter_pdf_requires_positive_exact_canonical_receipt():
    data = b'%PDF-1.7\nEOF'
    ref = {'data': data, 'mime': 'application/pdf', 'size': len(data),
           'sha256': hashlib.sha256(data).hexdigest(), 'session_id': 's'}
    evidence = [{'mime': 'application/pdf', 'filename': 'mobile.pdf',
                 'sha256': ref['sha256'], 'size': len(data)}]

    class DocumentBackend(HermesBackend):
        def __init__(self, verified):
            super().__init__()
            self.verified, self.calls = verified, []
            self._documents_enabled = True
            self._description = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), BINDING[1:], strict=True))
            self._description.update(capabilities=['local-pdf-admission-v1'],
                mobile_document_admission_available=True, max_document_bytes=4*1024*1024)

        async def _operation(self, fn):
            return await fn()

        async def _resume(self, session_id):
            return {'session_id': session_id, 'messages': []}

        async def _rpc(self, method, params):
            self.calls.append((method, dict(params)))
            if method == 'document.attach_bytes':
                assert set(params) == {'session_id', 'content_base64', 'filename', 'mime'}
                return {'session_id': 's', 'staged': True, 'path': 'canonical-issued-path',
                    'filename': 'mobile.pdf', 'mime': ref['mime'], 'size': ref['size'], 'sha256': ref['sha256']}
            if method == 'prompt.submit':
                assert params['attachments'] == [{'path': 'canonical-issued-path', 'mime': 'application/pdf'}]
            else:
                assert method == 'prompt.receipt' and params['admission_id'] == 'known-admission'
            return {'admission_id': 'known-admission', 'ref': {'session_id': 's'}, 'status': 'queued',
                    'documents': evidence if method == 'prompt.submit' or self.verified else []}

    for verified in (False, True):
        backend = DocumentBackend(verified)
        result = await backend.submit('s', 'submission', 'PDF', [ref])
        assert result['admission_id'] == 'known-admission'
        assert result['status'] == ('queued' if verified else 'unknown')
        assert (result.get('documents') == evidence) is verified
        assert [m for m, _ in backend.calls] == ['document.attach_bytes', 'prompt.submit', 'prompt.receipt']


@run_async
async def test_empty_display_page_follows_source_not_visible_row_count():
    from hermes_mobile_bridge.v4_features import HISTORY_COVERAGE, validate_page
    raw = {'schema_version': 1, 'available': True, 'profile': 'default',
        'owner': dict(zip(('instance_id', 'profile_id', 'authority_epoch'), BINDING[1:], strict=True)),
        'coverage': HISTORY_COVERAGE, 'atomic': False, 'session_id': 's',
        'authoritative_display': True, 'messages': [], 'pagination': {
            'offset': 500, 'limit': 500, 'returned': 0, 'source_returned': 500,
            'has_more': True, 'next_offset': 1000}}
    assert validate_page(raw, BINDING, HISTORY_COVERAGE, 500, 500, 's')[1]['next_offset'] == 1000
    with pytest.raises(BackendUnavailable):
        validate_page({**raw, 'pagination': {**raw['pagination'], 'next_offset': 500}},
                      BINDING, HISTORY_COVERAGE, 500, 500, 's')


class CancelBackend(HermesBackend):
    def __init__(self, store, *, outcome=None, receipt_lost=False):
        super().__init__()
        self.bind_metadata_store(store)
        self._description = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), BINDING[1:], strict=True))
        self._description.update(capabilities=['queued-only-cancel-v1'], mobile_cancel_available=True)
        self.calls = []
        self.outcome, self.receipt_lost = outcome, receipt_lost

    async def _operation(self, fn):
        return await fn()

    async def _exact_read(self, session_id):
        self.calls.append(('session.info', {'session_id': session_id}))
        return {'session_id': session_id}

    async def _rpc(self, method, params):
        self.calls.append((method, dict(params)))
        if method == 'prompt.cancel':
            # A real reservation must predate dispatch, even on lost ACK.
            assert self._metadata_store.db.execute('SELECT COUNT(*) FROM metadata_intents').fetchone()[0] == 1
            assert params == {'session_id': 's', 'admission_id': 'a', 'queued_only': True}
            raise BackendUnavailable('ACK lost')
        assert method == 'prompt.receipt'  # session.interrupt is never acceptable
        if self.receipt_lost:
            raise BackendUnavailable('readback unavailable')
        return {'admission_id': 'a', 'ref': {'session_id': 's'},
            'status': 'terminal' if self.outcome else 'started', 'outcome': self.outcome,
            'execution_generation': 4 if not self.outcome else None, 'authority_epoch': 7}


@run_async
async def test_cancel_lost_ack_survives_reopen_read_only_and_exact_payload(tmp_path):
    from hermes_mobile_bridge.store import Store
    path = tmp_path / 'cancel.sqlite3'
    store = Store(path)
    first = CancelBackend(store, receipt_lost=True)
    result = await first.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'))
    assert result['status'] == 'unknown'
    store.close()
    store = Store(path)
    try:
        second = CancelBackend(store, outcome='cancelled')
        result = await second.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'))
        assert result['status'] == 'applied' and result['native_status'] == 'terminal'
        assert not any(m in {'prompt.cancel', 'session.interrupt'} for m, _ in second.calls)
        with pytest.raises(ValueError):
            await second.cancel_admission('s', 'different-admission', 'request', intent_scope=('default', 'caller'))
    finally:
        store.close()


@run_async
async def test_cancel_claim_race_never_stops_started_admission(tmp_path):
    from hermes_mobile_bridge.store import Store
    store = Store(tmp_path / 'cancel-race.sqlite3')
    try:
        backend = CancelBackend(store)
        result = await backend.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'))
        assert result['status'] == 'rejected' and result['native_status'] == 'started'
        assert all(m != 'session.interrupt' for m, _ in backend.calls)
    finally:
        store.close()


@run_async
async def test_cancel_revoke_wins_over_unknown_ack_and_owner_change(tmp_path):
    from hermes_mobile_bridge.store import Store
    store = Store(tmp_path / 'cancel-revoke.sqlite3')
    try:
        backend = CancelBackend(store, receipt_lost=True)
        await backend.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'))
        backend._description['authority_epoch'] = 8
        before = len(backend.calls)
        result = await backend.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'))
        assert result['status'] == 'unknown' and result['intent_binding'] == list(BINDING)
        assert len(backend.calls) == before
        def revoked():
            raise PermissionError('revoked')
        with pytest.raises(PermissionError):
            await backend.cancel_admission('s', 'a', 'request', intent_scope=('default', 'caller'), authorize=revoked)
    finally:
        store.close()
