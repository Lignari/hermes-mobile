"""Tests for Stage 5 VoiceStudio/ElevenLabs provider routing (zero silent fallback) & multi-profile voice."""
from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.voice_inbox import VoiceInbox
from hermes_mobile_bridge.voice_providers import (
    ElevenLabsClient,
    RoutedVoiceProcessor,
    VoiceProviderStore,
    load_elevenlabs_api_key,
    pcm16_to_wav,
)
from hermes_mobile_bridge.voice_studio import VoiceStudioUnavailable


def make_wav(samples: int = 800, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(b'\x00\x00' * samples)
    return buf.getvalue()


def test_default_providers_and_zero_silent_fallback(tmp_path: Path):
    key = {'val': 'el-secret-test-key'}
    store = VoiceProviderStore(tmp_path / 'voice-providers-v1.json', tmp_path, key_loader=lambda: key['val'], allow_cloud_voice=True)
    assert store.stt_provider == 'local'
    assert store.tts_provider == 'local'

    local = MagicMock()
    cloud = MagicMock()
    router = RoutedVoiceProcessor(local, store, cloud)
    wav = make_wav()

    # Local STT fails -> MUST NOT call cloud
    local.transcribe.side_effect = VoiceStudioUnavailable('local stt down')
    with pytest.raises(VoiceStudioUnavailable):
        router.transcribe(wav)
    assert local.transcribe.call_count == 1
    assert cloud.transcribe.call_count == 0

    # Local TTS fails -> MUST NOT call cloud
    local.synthesize.side_effect = VoiceStudioUnavailable('local tts down')
    with pytest.raises(VoiceStudioUnavailable):
        router.synthesize('Cześć')
    assert local.synthesize.call_count == 1
    assert cloud.synthesize.call_count == 0

    # Switch explicitly to elevenlabs -> cloud fails -> MUST NOT call local
    store.update(stt_provider='elevenlabs', tts_provider='elevenlabs')
    local.reset_mock()
    cloud.transcribe.side_effect = VoiceStudioUnavailable('cloud stt down')
    with pytest.raises(VoiceStudioUnavailable):
        router.transcribe(wav)
    assert cloud.transcribe.call_count == 1
    assert local.transcribe.call_count == 0

    cloud.synthesize.side_effect = VoiceStudioUnavailable('cloud tts down')
    with pytest.raises(VoiceStudioUnavailable):
        router.synthesize('Cześć')
    assert cloud.synthesize.call_count == 1
    assert local.synthesize.call_count == 0


def test_elevenlabs_client_stt_and_tts_pcm16_wav():
    wav = make_wav()
    sent_headers = []

    class FakeResp:
        def __init__(self, status_code, *, json_data=None, content=b''):
            self.status_code = status_code
            self._json = json_data
            self.content = content

        def json(self):
            return self._json

    class FakeHttp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kwargs):
            sent_headers.append(kwargs.get('headers', {}))
            if '/speech-to-text' in url:
                return FakeResp(200, json_data={'text': 'Transkrypcja testowa'})
            if '/text-to-speech/' in url:
                return FakeResp(200, content=b'\x01\x00' * 1200)
            return FakeResp(404)

    client = ElevenLabsClient(lambda: 'el-secret-123', http_client_factory=FakeHttp)
    assert client.transcribe(wav) == 'Transkrypcja testowa'
    out_wav = client.synthesize('Dzień dobry')
    assert out_wav[:4] == b'RIFF'
    assert sent_headers[0]['xi-api-key'] == 'el-secret-123'
    assert sent_headers[1]['xi-api-key'] == 'el-secret-123'


def test_pcm16_to_wav_rejects_empty():
    with pytest.raises(VoiceStudioUnavailable):
        pcm16_to_wav(b'')


def test_canonical_text_strips_media_and_markdown_links_for_tts():
    from hermes_mobile_bridge.voice_http import VoiceHTTP

    snap = {
        'session_id': 's1',
        'messages': [{
            'id': 2475,
            'role': 'assistant',
            'text': (
                'Cześć, **wycofałem pozycję** i wybrałem [wariant testowy](https://example.com/p/123).\n\n'
                'MEDIA:/tmp/sample/photo.jpg\n\n'
                '| Pozycja | Kod |\n|---|---|\n| Produkt | `IR-1` |'
            ),
        }],
    }
    spoken = VoiceHTTP.canonical_text(snap, 's1', 2475)
    assert 'MEDIA:' not in spoken
    assert 'https://' not in spoken
    assert 'wycofałem pozycję' in spoken
    assert 'wariant testowy' in spoken
    assert 'Produkt' in spoken


def test_load_elevenlabs_api_key_ignores_hermes_dotenv_and_uses_bridge_store(tmp_path: Path, monkeypatch):
    monkeypatch.delenv('ELEVENLABS_API_KEY', raising=False)
    monkeypatch.delenv('HERMES_HOME', raising=False)
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    hermes_home = tmp_path / 'hermes'
    hermes_home.mkdir()
    (hermes_home / '.env').write_text(
        '# ELEVENLABS_API_KEY=commented-out\n'
        'OTHER_KEY=123\n'
        'ELEVENLABS_API_KEY="sk-test-hermes-secret"\n',
        encoding='utf-8',
    )
    # Bridge MUST NEVER read Hermes Core .env files!
    assert load_elevenlabs_api_key(tmp_path, hermes_home=hermes_home) is None
    # Explicit Bridge-owned key + allow_cloud_voice opt-in works cleanly.
    monkeypatch.setenv('ELEVENLABS_API_KEY', 'sk-test-bridge-secret')
    assert load_elevenlabs_api_key(tmp_path, hermes_home=hermes_home) == 'sk-test-bridge-secret'
    store_disabled = VoiceProviderStore(tmp_path / 'vp1.json', tmp_path, allow_cloud_voice=False)
    assert store_disabled.public_status()['elevenlabs_configured'] is False
    store_enabled = VoiceProviderStore(tmp_path / 'vp2.json', tmp_path, allow_cloud_voice=True)
    status = store_enabled.public_status()
    assert status['elevenlabs_configured'] is True
    assert 'sk-test-bridge-secret' not in str(status)


PC_ID = 'a' * 64


class StubProfileBackend:
    """Minimal backend exposing local_profiles_v1 + local_profiles_write_v1 for multi-profile voice."""

    def __init__(self):
        self._expected_runtime = 'runtime-1'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID

    async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
        if authorize:
            authorize()
        if method == 'session.view.page':
            return {
                'session_id': params['session_id'],
                'messages': [
                    {'row_id': 7, 'role': 'assistant', 'text': 'Odpowiedź z profilu roboczego.'},
                ],
                'has_more_before': False,
            }
        raise AssertionError(f'unexpected method {method}')

    async def capabilities(self):
        return {'connected': True}


def test_voice_providers_http_and_multiprofile_voice(tmp_path: Path):
    async def run():
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        invite = store.invite()
        device_id = store.request_pairing(invite, 'Phone-1')
        store.approve_pairing(device_id)
        issued = store.poll_pairing(device_id, invite)
        store.set_local_profiles(device_id, pc=PC_ID)
        token = issued['access_token']
        headers = {'Authorization': f'Bearer {token}'}

        key_box = {'key': None}
        provider_store = VoiceProviderStore(tmp_path / 'vp.json', tmp_path, key_loader=lambda: key_box['key'], allow_cloud_voice=True)

        class FakeLocalProcessor:
            @staticmethod
            def validate_audio(data: bytes):
                from hermes_mobile_bridge.voice_studio import validate_pcm16_audio
                return validate_pcm16_audio(data)

            def transcribe(self, data: bytes) -> str:
                return 'Lokalny tekst STT'

            def synthesize(self, text: str) -> bytes:
                return make_wav(400, 16000)

        routed = RoutedVoiceProcessor(
            FakeLocalProcessor(),
            provider_store,
            ElevenLabsClient(lambda: key_box['key']),
        )
        inbox = VoiceInbox(tmp_path / 'voice-inbox', routed)
        backend = StubProfileBackend()
        app = create_app(store, backend, tmp_path / 'artifacts', voice_inbox=inbox)
        app.state.voice_provider_store = provider_store

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='https://localhost',
            ) as client:
                # 1. GET defaults
                r = await client.get('/mobile/v1/voice/providers', headers=headers)
                assert r.status_code == 200
                body = r.json()
                assert body['stt_provider'] == 'local'
                assert body['tts_provider'] == 'local'
                assert body['elevenlabs_configured'] is False
                assert 'api_key' not in body

                # 2. PUT elevenlabs without PC key -> 409 ELEVENLABS_NOT_CONFIGURED
                r = await client.put('/mobile/v1/voice/providers', headers=headers, json={'stt_provider': 'elevenlabs'})
                assert r.status_code == 409
                assert r.json()['detail']['code'] == 'ELEVENLABS_NOT_CONFIGURED'

                # 3. Configure PC key -> PUT succeeds and never leaks key
                key_box['key'] = 'el-pc-only-secret'
                r = await client.put('/mobile/v1/voice/providers', headers=headers, json={'tts_provider': 'elevenlabs'})
                assert r.status_code == 200
                data = r.json()
                assert data['stt_provider'] == 'local'
                assert data['tts_provider'] == 'elevenlabs'
                assert data['elevenlabs_configured'] is True
                assert 'el-pc-only-secret' not in r.text

                # Switch back to local for multi-profile voice test
                r = await client.put('/mobile/v1/voice/providers', headers=headers, json={'tts_provider': 'local'})
                assert r.status_code == 200

                # 4. Multi-profile STT upload with X-Hermes-Profile-Ref
                p_headers = {**headers, 'X-Hermes-Profile-Ref': 'prof_work', 'Content-Type': 'audio/wav'}
                r = await client.post('/mobile/v1/sessions/sess-1/voice/v_test_1', headers=p_headers, content=make_wav())
                assert r.status_code == 202
                assert r.json()['voice_id'] == 'v_test_1'
                assert r.json()['provider'] == 'local'

                # 5. Multi-profile TTS synthesis with X-Hermes-Profile-Ref
                p_json_headers = {**headers, 'X-Hermes-Profile-Ref': 'prof_work'}
                r = await client.post('/mobile/v1/sessions/sess-1/speech/sp_test_1', headers=p_json_headers, json={'message_id': 7})
                assert r.status_code == 202
                assert r.json()['request_id'] == 'sp_test_1'
                assert r.json()['provider'] == 'local'
        finally:
            await app.state.voice_http.drain()
            store.close()

    asyncio.run(run())


def test_ind11_local_available_reflects_voice_studio_configuration(tmp_path: Path, monkeypatch):
    from hermes_mobile_bridge.voice_studio import VoiceStudioProcessor

    monkeypatch.delenv('HERMES_VOICE_STUDIO_DIR', raising=False)
    unconfigured_proc = VoiceStudioProcessor(studio_dir=None)
    assert unconfigured_proc.is_available() is False
    store_unconfigured = VoiceProviderStore(
        tmp_path / 'vp-unconf.json',
        tmp_path,
        local_available_probe=unconfigured_proc.is_available,
    )
    assert store_unconfigured.public_status()['local_available'] is False

    studio_dir = tmp_path / 'voice_studio'
    studio_dir.mkdir()
    (studio_dir / 'voice_bridge.py').write_text('def request(payload, timeout=280): return {}\n', encoding='utf-8')
    configured_proc = VoiceStudioProcessor(studio_dir=studio_dir)
    assert configured_proc.is_available() is True
    store_configured = VoiceProviderStore(
        tmp_path / 'vp-conf.json',
        tmp_path,
        local_available_probe=configured_proc.is_available,
    )
    assert store_configured.public_status()['local_available'] is True
