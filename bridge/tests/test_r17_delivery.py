"""Behavioural regressions for delivery, voices and release status."""

import asyncio
import base64
from unittest.mock import Mock

import httpx
import pytest
from test_e2e_full_matrix import _pair_device, _setup_full_app
from test_voice_inbox import Processor, pcm

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.app_updates import EXPECTED_PACKAGE_ID, AppUpdateStore
from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry
from hermes_mobile_bridge.voice_inbox import VoiceBusy, VoiceInbox, VoiceScope


def test_inventory_cursor_round_trips_binary_separator(tmp_path):
    backend = StockHermesBackend(tmp_path)
    backend._cursor_secret = b'cursor-codec-test'
    backend._authority_epoch = 1
    entry = _ProfileEntry('prof_a', 'default', 'Default', 'profile', str(tmp_path))
    positions = set()
    for offset in range(1, 1001):
        token = backend._encode_inventory_cursor(entry, offset)
        raw = base64.urlsafe_b64decode(token)
        positions.update(i for i, byte in enumerate(raw[-16:]) if byte == ord('.'))
        assert backend._decode_inventory_cursor(token, entry) == offset
    assert {0, 15} <= positions
    bad = base64.urlsafe_b64encode(raw[:-17] + b'!' + raw[-16:]).decode()
    with pytest.raises(lp.LocalProfilesError):
        backend._decode_inventory_cursor(bad, entry)


def test_late_message_events_preserve_new_stream_and_prompt(tmp_path):
    backend = StockHermesBackend(tmp_path)
    entry = _ProfileEntry('prof_a', 'default', 'Default', 'profile', str(tmp_path))
    backend._profiles_by_name[entry.name] = entry
    notify = backend._emit_or_defer_terminal_notification = Mock()

    def emit(event, generation, **details):
        backend._handle_ws_event(dict(profile=entry.name, session_id='s', event=event,
                                      execution_generation=generation, replay_epoch='one', **details))

    emit('turn.start', 8)
    emit('message.delta', 8, text='active', sequence=12)
    emit('clarify.request', 8, prompt_id='ask', question='Size?')
    live = backend._live_sessions[entry.name, 's']
    assert 'ask' in live.pending
    emit('message.complete', 7, sequence=10)
    emit('message.delta', 7, text='old', sequence=11)
    assert (live.execution_generation, live.last_sequence, live.streaming_text) == (8, 12, 'active')
    assert live.execution_state == 'running' and 'ask' in live.pending
    notify.assert_not_called()
    emit('message.complete', 8)
    assert live.execution_state == 'idle' and not live.pending
    notify.assert_called_once()


@pytest.mark.parametrize('lane', ['stt', 'tts'])
def test_busy_voice_does_not_discard_previous_result(tmp_path, lane):
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(tmp_path / 'inbox', Processor(), max_payloads=2, evict_oldest_completed=True)
    try:
        first = asyncio.run(inbox.upload(scope, 'first', pcm()))
        inbox.reserve_speech(scope, 'in-flight', 3, 'pending')
        files = set(inbox.root.glob('*.bin'))
        assert files
        with pytest.raises(VoiceBusy):
            if lane == 'stt':
                inbox.reserve_upload(scope, 'refused', pcm())
            else:
                inbox.reserve_speech(scope, 'refused', 5, 'next')
        assert set(inbox.root.glob('*.bin')) == files
        assert inbox.reserve_upload(scope, 'first', pcm()) == first
    finally:
        inbox.close()


@pytest.mark.parametrize('with_document', [False, True])
@pytest.mark.parametrize('after_dispatch', [False, True])
def test_addressed_cancellation_preserves_only_uncertain_submissions(tmp_path, after_dispatch, with_document):
    store, backend, app, _, ref, _, _, inbox = _setup_full_app(tmp_path, ota_dir=tmp_path / 'ota')
    _, token, _ = _pair_device(store, backend.local_profiles_pc, 'Phone')
    headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': ref}
    real_rpc = backend._ws_rpc
    attempts = []

    async def cancel_rpc(method, params, **kwargs):
        if method == ('prompt.submit' if after_dispatch else 'session.resume'):
            attempts.append(method)
            if after_dispatch:
                kwargs['dispatch_state']['dispatched'] = True
            raise asyncio.CancelledError()
        return await real_rpc(method, params, **kwargs)

    async def run():
        backend._ws_reader = asyncio.current_task()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url='https://bridge.example.ts.net', headers=headers) as client:
            url = '/mobile/v1/sessions/sess-1/submissions'
            body = {'submission_id': 'sub-retry', 'text': 'Hello'}
            if with_document:
                upload = await client.post('/mobile/v1/uploads', data={'session_id': 'sess-1'},
                                           files={'file': ('note.txt', b'Synthetic note', 'text/plain')})
                assert upload.status_code == 200
                body['attachments'] = [upload.json()['artifact_id']]
            backend._ws_rpc = cancel_rpc
            # Starlette maps the cancelled downstream task to a missing response.
            interrupted = await client.post(url, json=body)
            assert len(attempts) == 1
            assert interrupted.status_code == 503
            if with_document:
                artifact = body['attachments'][0]
                lifecycle = store.db.execute('SELECT lifecycle FROM artifacts WHERE id=?', (artifact,)).fetchone()
                assert lifecycle[0] == ('submitted' if after_dispatch else 'staged')
                count = store.db.execute('SELECT count(*) FROM materialized_attachments_v1 WHERE artifact_id=?',
                                         (artifact,)).fetchone()[0]
                assert count == int(after_dispatch)
            backend._ws_rpc = real_rpc
            replay = await client.post(url, json=body)
            assert replay.status_code == 200
            assert replay.json()['status'] == ('unknown' if after_dispatch else 'running')

    try:
        asyncio.run(run())
    finally:
        inbox.close()
        store.close()


@pytest.mark.parametrize('outcome, row, visible', [
    ('completed', 123, True), ('rejected', 123, False), ('completed', True, False),
    ('completed', 0, False), ('completed', '123', False),
])
def test_addressed_receipt_projects_only_confirmed_row(outcome, row, visible):
    raw = {'receipt': {'admission_id': 'a1', 'ref': {'session_id': 's'}, 'status': 'terminal',
                       'outcome': outcome, 'result': {'final_response': 'never forward transcript',
                       'persisted_turn': {'final_assistant_row_id': row, 'extra': 'discard'}}}}
    result = lp.project_write_receipt(raw, requested_session_id='s', submission_id='sub', profile_ref='prof_a')
    assert 'result' not in result and 'final_response' not in result
    if visible:
        assert result['persisted_turn'] == {'final_assistant_row_id': row}
    else:
        assert 'persisted_turn' not in result


def test_local_release_retains_remote_failure_during_backoff(tmp_path, monkeypatch):
    fetch = Mock(side_effect=OSError('offline'))
    store = AppUpdateStore(tmp_path, expected_package_id=EXPECTED_PACKAGE_ID,
                           expected_signer_sha256='a' * 64, github_repo='owner/repo',
                           check_github_updates=True, github_fetcher=fetch)
    local = {'available': True, 'version_code': 42}
    monkeypatch.setattr(store, '_local_latest', lambda: local)
    for _ in range(2):
        assert store.latest() == {'available': True, 'version_code': 42, 'remote_check_failed': True}
    fetch.assert_called_once()
    assert 'remote_check_failed' not in local
