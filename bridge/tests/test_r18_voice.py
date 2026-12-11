"""Voice provider transitions and bounded TTS downloads, using only synthetic audio."""
import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_voice_http import SPEECH, poll
from test_voice_http import voice as voice
from test_voice_inbox import pcm

from hermes_mobile_bridge.voice_inbox import VoiceBusy, VoiceExpired, VoiceInbox, VoiceScope
from hermes_mobile_bridge.voice_providers import RoutedVoiceProcessor, VoiceProviderStore
from hermes_mobile_bridge.voice_studio import VoiceStudioUnavailable


def provider_store(root, key):
    return VoiceProviderStore(root / 'providers.json', root, allow_cloud_voice=True,
                              key_loader=lambda: key[0], local_available_probe=lambda: True)


@pytest.mark.parametrize('first,second', [('stt_provider', 'tts_provider'), ('tts_provider', 'stt_provider')])
def test_r18_31_explicit_local_recovery_one_channel_at_a_time(voice, tmp_path, first, second):
    client, _, _, _, device, _ = voice
    key = ['synthetic']
    store = provider_store(tmp_path, key)
    client.app.state.voice_provider_store = store
    route = '/mobile/v1/voice/providers'
    assert client.put(route, json={first: 'elevenlabs', second: 'elevenlabs'}).status_code == 200
    key[0] = None
    result = client.put(route, json={first: 'local'})
    assert result.status_code == 200
    assert result.json()[first] == 'local' and result.json()[second] == 'elevenlabs'
    assert result.json()['elevenlabs_configured'] is False
    assert client.put(route, json={first: 'elevenlabs'}).status_code == 409
    assert client.put(route, json={second: 'local'}).status_code == 200
    persisted = provider_store(tmp_path, key).public_status(device_id=device)
    assert persisted[first] == persisted[second] == 'local'


@pytest.mark.parametrize('action', ['unchanged', 'stt', 'tts', 'logout'])
def test_r18_32_only_tts_changes_or_logout_interrupt_chunks(tmp_path, action):
    store = provider_store(tmp_path, ['synthetic'])
    cloud = Mock()
    calls = []

    def synth(text):
        calls.append(text)
        if len(calls) == 1:
            if action == 'logout':
                store.clear_device('phone')
            elif action == 'tts':
                store.update(device_id='phone', tts_provider='elevenlabs')
                store.update(device_id='phone', tts_provider='local')
            elif action == 'stt':
                store.update(device_id='phone', stt_provider='elevenlabs')
            else:
                store.update(device_id='phone', tts_provider='local')
                assert not store.path.exists()
        return pcm()

    processor = RoutedVoiceProcessor(SimpleNamespace(synthesize=synth), store, cloud)
    text = 'Zwykłe zdanie. ' * 220
    if action in ('logout', 'tts'):
        with pytest.raises(VoiceStudioUnavailable):
            processor.synthesize(text, device_id='phone')
        assert len(calls) == 1
    else:
        assert processor.synthesize(text, device_id='phone').startswith(b'RIFF')
        assert len(calls) > 1
    cloud.synthesize.assert_not_called()


def test_r18_33_status_uses_metadata_and_audio_decodes_once_off_loop(voice, monkeypatch):
    client, inbox, _, _, _, _ = voice
    loop_thread = client.portal.call(threading.get_ident)
    reads = []
    codec = inbox.codec

    def traced(data, *, decrypt=False):
        if decrypt:
            reads.append(threading.get_ident())
        return codec(data, decrypt=decrypt)

    monkeypatch.setattr(inbox, 'codec', traced)
    assert client.post(SPEECH, json={'message_id': 7}).status_code == 202
    result = poll(client, SPEECH, 'ready')
    assert client.get(SPEECH).json()['audio'] == result['audio']
    assert not reads
    download = client.get(SPEECH + '/audio')
    assert download.status_code == 200
    assert len(reads) == 1 and reads[0] != loop_thread
    assert len(download.content) == result['audio']['size']
    assert hashlib.sha256(download.content).hexdigest() == result['audio']['sha256']


def test_r18_33_legacy_status_backfills_size_once(voice, monkeypatch):
    client, inbox, _, _, _, _ = voice
    assert client.post(SPEECH, json={'message_id': 7}).status_code == 202
    result = poll(client, SPEECH, 'ready')

    def erase_size():
        inbox.db.execute('UPDATE tts SET audio_size=NULL')
        inbox.db.commit()

    client.portal.call(erase_size)
    reads = Mock(wraps=inbox.codec)
    monkeypatch.setattr(inbox, 'codec', reads)
    for _ in range(2):
        assert client.get(SPEECH).json()['audio'] == result['audio']
    assert reads.call_count == 1


def test_r18_33_cancelled_download_keeps_slot_and_purge_wins(tmp_path):
    release = threading.Event()
    started = threading.Event()
    scope = VoiceScope('home', 'phone', 'session')

    def codec(data, *, decrypt=False):
        if decrypt:
            started.set()
            assert release.wait(5)
        return data

    async def exercise():
        inbox = VoiceInbox(tmp_path / 'audio', SimpleNamespace(synthesize=lambda _: pcm()), codec=codec)
        await inbox.synthesize(scope, 'speech', 1, 'Tekst')
        downloads = []
        try:
            downloads = [asyncio.create_task(inbox.get_audio(scope, 'speech')) for _ in range(2)]
            assert await asyncio.to_thread(started.wait, 2)
            downloads[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await downloads[0]
            with pytest.raises(VoiceBusy):
                await inbox.get_audio(scope, 'speech')
            inbox.purge_device('phone')
            release.set()
            with pytest.raises(VoiceExpired):
                await downloads[1]
        finally:
            release.set()
            await asyncio.gather(*downloads, return_exceptions=True)
            await inbox.drain_audio_reads()
            inbox.close()

    asyncio.run(exercise())


def test_po_get_audio_cancel_is_not_masked_by_concurrent_purge(tmp_path):
    release = threading.Event()
    started = threading.Event()
    scope = VoiceScope('home', 'phone', 'session')

    def codec(data, *, decrypt=False):
        if decrypt:
            started.set()
            assert release.wait(5)
        return data

    async def exercise():
        inbox = VoiceInbox(tmp_path / 'audio-cancel', SimpleNamespace(synthesize=lambda _: pcm()), codec=codec)
        await inbox.synthesize(scope, 'speech', 1, 'Tekst')
        task = asyncio.create_task(inbox.get_audio(scope, 'speech'))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            inbox.purge_device('phone')
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await inbox.drain_audio_reads()
            inbox.close()

    asyncio.run(exercise())
