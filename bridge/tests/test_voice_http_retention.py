"""Retention HTTP mapping/lifecycle; isolated authority, never live Core or audio hardware."""
import pytest
from fastapi.testclient import TestClient
from test_voice_http import SECRET, SPEECH, VOICE, Backend
from test_voice_http import voice as voice

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.voice_inbox import VoiceExpired


@pytest.mark.parametrize('method,path', [
    ('get', VOICE), ('get_recording', VOICE + '/audio'),
    ('get_speech', SPEECH), ('get_audio', SPEECH + '/audio'),
])
def test_known_expired_payload_is_410_without_data_or_retry(voice, monkeypatch, method, path):
    client, inbox, backend, _, _, processor = voice

    async def expired(*args):
        raise VoiceExpired(SECRET)

    monkeypatch.setattr(inbox, method, expired)
    response = client.get(path)
    assert response.status_code == 410
    assert response.headers['cache-control'] == 'no-store'
    assert SECRET not in response.text
    assert not backend.calls and processor.stt == 0 and processor.tts == []


@pytest.mark.parametrize('change,status', [('revoke', 401), ('authority', 403),
    ('membership', 404), ('generation', 403)])
def test_final_auth_and_scope_fence_win_over_expiration_error(voice, monkeypatch, change, status):
    client, inbox, backend, store, device, _ = voice
    backend.generation = 0

    async def expired(*args):
        if change == 'revoke':
            store.revoke(device)
        elif change == 'authority':
            backend._expected_runtime = ('different', 'canonical-profile', 2)
        elif change == 'membership':
            backend.visible = False
        else:
            backend.generation += 1
        raise VoiceExpired(SECRET)

    monkeypatch.setattr(inbox, 'get', expired)
    response = client.get(VOICE)
    assert response.status_code == status
    assert SECRET not in response.text
    assert not backend.calls


def test_lifespan_runs_the_same_retention_cleanup_used_by_maintenance(tmp_path):
    class ManagedInbox:
        processor = object()
        cleanups = 0
        closed = False

        def cleanup(self):
            self.cleanups += 1
            return 0

        def close(self):
            self.closed = True

    inbox = ManagedInbox()
    store = Store(tmp_path / 'pairing.sqlite3', 'default')
    app = create_app(store, Backend(), tmp_path / 'files',
        voice_inbox=inbox, allow_loopback_http=True)
    try:
        with TestClient(app) as client:
            assert inbox.cleanups >= 1
            assert app.state.voice_retention_health == 'ok'
            before = inbox.cleanups
            client.portal.call(app.state.voice_http.cleanup)
            assert inbox.cleanups == before + 1
        assert inbox.closed is True
    finally:
        store.close()
