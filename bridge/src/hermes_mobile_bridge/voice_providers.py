"""Explicit STT/TTS provider routing on PC: local VoiceStudio (default) or optional ElevenLabs.

- Default for both STT and TTS is isolated, free, local VoiceStudio on PC.
- Optional ElevenLabs may be explicitly selected per device when allow_cloud_voice is enabled on PC.
- API key is loaded ONLY on PC (ELEVENLABS_API_KEY env or DPAPI-encrypted .private/bridge/elevenlabs.dpapi).
  Never accepted from phone, never returned over HTTP, never logged, never read from Hermes .env.
- ZERO SILENT FALLBACK: local failure never falls back to cloud; cloud failure never falls back to local.
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import stat
import threading
import wave
from pathlib import Path

import httpx

from .polish_tts import (
    MAX_TTS_CHUNK_CHARS,
    MAX_TTS_TOTAL_CHARS,
    WavConcatAccumulator,
    split_tts_chunks,
)
from .voice_studio import (
    MAX_AUDIO_BYTES,
    MAX_TTS_CHARS,
    VoiceStudioProcessor,
    VoiceStudioUnavailable,
    validate_pcm16_audio,
)

VALID_PROVIDERS = ('local', 'elevenlabs')
DEFAULT_ELEVENLABS_VOICE_ID = '21m00Tcm4TlvDq8ikWAM'
_VOICE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{4,64}$')
CLOUD_NOTICE = (
    'Tryb chmurowy ElevenLabs: nagranie/tekst są wysyłane do zewnętrznego API ElevenLabs '
    '(obowiązuje retencja dostawcy). Klucz API pozostaje wyłącznie na PC.'
)


def _is_safe_secret_file(path: Path, *, max_bytes: int = 65536) -> bool:
    try:
        for ancestor in reversed(path.parents):
            if ancestor.exists():
                ainfo = ancestor.lstat()
                if stat.S_ISLNK(ainfo.st_mode) or bool(getattr(ainfo, 'st_file_attributes', 0) & 0x400):
                    return False
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            return False
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 <= info.st_size <= max_bytes
    except OSError:
        return False


def _guard_path_chain(path: Path) -> None:
    raw = str(path)
    if raw.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')) or '..' in path.parts:
        raise OSError('Refused unsafe voice provider path')
    abs_path = path if path.is_absolute() else (Path.cwd() / path)
    for cur in (*reversed(abs_path.parents), abs_path):
        try:
            info = cur.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            raise OSError('Refused symlinked voice provider path')


def save_elevenlabs_api_key(data_dir: Path, api_key: str) -> Path:
    """Persist a Bridge-owned ElevenLabs API key encrypted via Windows DPAPI under <data_dir>/elevenlabs.dpapi."""
    from .secrets import protect
    clean = api_key.strip()
    if not clean:
        raise ValueError('empty ElevenLabs API key')
    raw_dir = Path(data_dir)
    _guard_path_chain(raw_dir)
    base = raw_dir.resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = base / 'elevenlabs.dpapi'
    _guard_path_chain(target)
    blob = protect(clean.encode('utf-8'), decrypt=False)
    tmp = base / f'.elevenlabs.{secrets.token_hex(4)}.tmp'
    _guard_path_chain(tmp)
    try:
        with tmp.open('xb') as handle:
            handle.write(blob)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def load_elevenlabs_api_key(
    project_root: Path,
    *,
    hermes_home: Path | None = None,
    data_dir: Path | None = None,
) -> str | None:
    """Load Bridge-owned ElevenLabs API key (NEVER reads Hermes Core .env files)."""
    _ = hermes_home  # Deliberately ignored to maintain strict credential isolation from Hermes Core.
    env_key = os.environ.get('ELEVENLABS_API_KEY', '').strip()
    if env_key:
        return env_key
    private_dir = project_root / '.private'
    dpapi_candidates = [
        *([] if data_dir is None else [Path(data_dir) / 'elevenlabs.dpapi']),
        private_dir / 'bridge' / 'elevenlabs.dpapi',
        private_dir / 'elevenlabs.dpapi',
    ]
    if os.name == 'nt':
        from .secrets import protect
        for dpapi_file in dpapi_candidates:
            if _is_safe_secret_file(dpapi_file, max_bytes=16384):
                try:
                    raw = dpapi_file.read_bytes()
                    val = protect(raw, decrypt=True).decode('utf-8').strip()
                    if val:
                        return val
                except (OSError, UnicodeDecodeError):
                    continue
    return None


def load_elevenlabs_voice_id(project_root: Path) -> str:
    env_voice = os.environ.get('ELEVENLABS_VOICE_ID', '').strip()
    if env_voice and _VOICE_ID_RE.fullmatch(env_voice):
        return env_voice
    cfg_file = project_root / '.private' / 'voice-providers.json'
    if _is_safe_secret_file(cfg_file, max_bytes=16384):
        try:
            data = json.loads(cfg_file.read_text(encoding='utf-8'))
            val = data.get('voice_id') or data.get('elevenlabs_voice_id')
            if isinstance(val, str) and _VOICE_ID_RE.fullmatch(val.strip()):
                return val.strip()
        except (OSError, ValueError):
            pass
    return DEFAULT_ELEVENLABS_VOICE_ID


def pcm16_to_wav(pcm: bytes, *, sample_rate: int = 24000, channels: int = 1) -> bytes:
    if not isinstance(pcm, (bytes, bytearray)) or not pcm or len(pcm) % (2 * channels) != 0:
        raise VoiceStudioUnavailable('Nieprawidłowy strumień PCM16 z ElevenLabs.')
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(pcm)
    wav_bytes = buf.getvalue()
    try:
        validate_pcm16_audio(wav_bytes)
    except ValueError as exc:
        raise VoiceStudioUnavailable('Synteza ElevenLabs przekroczyła limity PCM16 WAV.') from exc
    return wav_bytes


class VoiceProviderStore:
    """Persists per-device STT/TTS provider selection without storing any API keys."""

    def __init__(
        self,
        path: Path,
        project_root: Path,
        *,
        key_loader=None,
        hermes_home: Path | None = None,
        allow_cloud_voice: bool = False,
        data_dir: Path | None = None,
        local_available_probe=None,
    ):
        self.path = Path(path)
        self.project_root = Path(project_root)
        self._data_dir = Path(data_dir) if data_dir is not None else self.path.parent
        self._hermes_home = Path(hermes_home) if hermes_home is not None else None
        self.allow_cloud_voice = bool(allow_cloud_voice)
        self._key_loader = key_loader or (
            lambda: load_elevenlabs_api_key(self.project_root, data_dir=self._data_dir)
        )
        self._local_available_probe = local_available_probe
        self._lock = threading.Lock()
        self._state = {'stt_provider': 'local', 'tts_provider': 'local'}
        self._devices: dict[str, dict[str, str]] = {}
        self._consent_epochs: dict[tuple[str, str], int] = {}
        self._load()

    def _load(self):
        try:
            _guard_path_chain(self.path)
        except OSError:
            return
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            stt = raw.get('stt_provider')
            tts = raw.get('tts_provider')
            if stt in VALID_PROVIDERS:
                self._state['stt_provider'] = stt
            if tts in VALID_PROVIDERS:
                self._state['tts_provider'] = tts
            raw_devs = raw.get('devices')
            if isinstance(raw_devs, dict):
                for dev_id, entry in raw_devs.items():
                    if isinstance(dev_id, str) and isinstance(entry, dict):
                        d_stt = entry.get('stt_provider')
                        d_tts = entry.get('tts_provider')
                        self._devices[dev_id] = {
                            'stt_provider': d_stt if d_stt in VALID_PROVIDERS else 'local',
                            'tts_provider': d_tts if d_tts in VALID_PROVIDERS else 'local',
                        }
        except (OSError, ValueError):
            pass

    def _save(self, payload: dict | None = None):
        _guard_path_chain(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _guard_path_chain(self.path)
        if payload is None:
            payload = {**self._state, 'devices': self._devices}
        tmp = self.path.with_name(f'.{self.path.name}.{secrets.token_hex(4)}.tmp')
        _guard_path_chain(tmp)
        try:
            with tmp.open('x', encoding='utf-8') as handle:
                handle.write(json.dumps(payload, indent=2) + '\n')
            os.replace(tmp, self.path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _effective(self, raw_provider: str) -> str:
        if raw_provider == 'elevenlabs' and not self.allow_cloud_voice:
            return 'local'
        return raw_provider

    def stt_provider_for(self, device_id: str | None = None) -> str:
        with self._lock:
            if device_id and device_id in self._devices:
                return self._effective(self._devices[device_id]['stt_provider'])
            if device_id:
                return 'local'
            return self._effective(self._state['stt_provider'])

    def tts_provider_for(self, device_id: str | None = None) -> str:
        with self._lock:
            if device_id and device_id in self._devices:
                return self._effective(self._devices[device_id]['tts_provider'])
            if device_id:
                return 'local'
            return self._effective(self._state['tts_provider'])

    @property
    def stt_provider(self) -> str:
        return self.stt_provider_for(None)

    @property
    def tts_provider(self) -> str:
        return self.tts_provider_for(None)

    def elevenlabs_configured(self) -> bool:
        return self.allow_cloud_voice and bool(self._key_loader())

    def local_available(self) -> bool:
        if self._local_available_probe is not None:
            return bool(self._local_available_probe())
        return VoiceStudioProcessor().is_available()

    def public_status(self, *, device_id: str | None = None) -> dict:
        stt = self.stt_provider_for(device_id)
        tts = self.tts_provider_for(device_id)
        return {
            'stt_provider': stt,
            'tts_provider': tts,
            'local_available': self.local_available(),
            'elevenlabs_configured': self.elevenlabs_configured(),
            'allow_cloud_voice': self.allow_cloud_voice,
            'cloud_notice': CLOUD_NOTICE,
        }

    def update(
        self,
        *,
        stt_provider: str | None = None,
        tts_provider: str | None = None,
        device_id: str | None = None,
    ) -> dict:
        with self._lock:
            if device_id:
                cur = self._devices.get(device_id, {'stt_provider': 'local', 'tts_provider': 'local'})
            else:
                cur = self._state
            next_stt = cur['stt_provider'] if stt_provider is None else stt_provider
            next_tts = cur['tts_provider'] if tts_provider is None else tts_provider
            selection = {'stt_provider': next_stt, 'tts_provider': next_tts}
            if any(not isinstance(v, str) or v not in VALID_PROVIDERS for v in selection.values()):
                raise ValueError('INVALID_VOICE_PROVIDER')
            changed = {k: v for k, v in selection.items() if cur[k] != v}
            # A missing key must not prevent switching the other channel back to local.
            if 'elevenlabs' in changed.values():
                if not self.allow_cloud_voice:
                    raise ValueError('CLOUD_VOICE_DISABLED_ON_PC')
                if not bool(self._key_loader()):
                    raise ValueError('ELEVENLABS_NOT_CONFIGURED')
            if changed:
                next_devices = dict(self._devices)
                next_state = self._state
                if device_id:
                    next_devices[device_id] = selection
                else:
                    next_state = selection
                self._save({**next_state, 'devices': next_devices})
                self._state = next_state
                self._devices = next_devices
                for channel in changed:
                    self._bump_epoch(device_id, channel)
        return self.public_status(device_id=device_id)

    def _bump_epoch(self, device_id: str | None, channel: str) -> None:
        key = (device_id or '', channel)
        self._consent_epochs[key] = self._consent_epochs.get(key, 0) + 1

    def consent_epoch(self, device_id: str | None = None, *, channel: str = 'tts_provider') -> int:
        with self._lock:
            return self._consent_epochs.get((device_id or '', channel), 0)

    def clear_device(self, device_id: str) -> None:
        if not device_id:
            return
        with self._lock:
            for channel in ('stt_provider', 'tts_provider'):
                self._bump_epoch(device_id, channel)
            if device_id not in self._devices:
                return
            next_devices = {k: dict(v) for k, v in self._devices.items() if k != device_id}
            self._save({**self._state, 'devices': next_devices})
            self._devices = next_devices


class ElevenLabsClient:
    """Explicit cloud STT/TTS client; invoked ONLY when selected by user. Never logs keys."""

    def __init__(self, key_loader, *, voice_id_loader=None, http_client_factory=None):
        self._key_loader = key_loader
        self._voice_id_loader = voice_id_loader or (lambda: DEFAULT_ELEVENLABS_VOICE_ID)
        self._http_client_factory = http_client_factory or (
            lambda: httpx.Client(timeout=60.0, follow_redirects=False, trust_env=False)
        )

    def _require_key(self) -> str:
        key = self._key_loader()
        if not key:
            raise VoiceStudioUnavailable('Brak klucza ELEVENLABS_API_KEY po stronie PC.')
        return key

    def transcribe(self, data: bytes) -> str:
        validate_pcm16_audio(data)
        api_key = self._require_key()
        try:
            with self._http_client_factory() as client:
                resp = client.post(
                    'https://api.elevenlabs.io/v1/speech-to-text',
                    headers={'xi-api-key': api_key},
                    data={'model_id': 'scribe_v1', 'language_code': 'pl'},
                    files={'file': ('audio.wav', data, 'audio/wav')},
                )
        except Exception as exc:
            raise VoiceStudioUnavailable('ElevenLabs STT niedostępny; nie przełączono na inny silnik.') from exc
        if resp.status_code != 200:
            raise VoiceStudioUnavailable(f'ElevenLabs STT odrzucił żądanie (HTTP {resp.status_code}).')
        try:
            payload = resp.json()
        except ValueError as exc:
            raise VoiceStudioUnavailable('Nieprawidłowa odpowiedź JSON z ElevenLabs STT.') from exc
        text = payload.get('text')
        if (not isinstance(text, str) or len(text) > 20000
                or any(ord(ch) < 32 and ch not in '\n\t' for ch in text)):
            raise VoiceStudioUnavailable('Nieprawidłowy szkic transkrypcji z ElevenLabs.')
        return text

    def synthesize(self, text: str) -> bytes:
        if (type(text) is not str or not text.strip() or len(text) > MAX_TTS_CHARS
                or any(ord(ch) < 32 and ch not in '\n\t' for ch in text)):
            raise ValueError('Nieprawidłowy tekst do syntezy (limit 2000 znaków).')
        api_key = self._require_key()
        voice_id = self._voice_id_loader()
        if not isinstance(voice_id, str) or not _VOICE_ID_RE.fullmatch(voice_id):
            raise ValueError('Nieprawidłowy identyfikator głosu ElevenLabs.')
        try:
            with self._http_client_factory() as client:
                resp = client.post(
                    f'https://api.elevenlabs.io/v1/text-to-speech/{voice_id}',
                    params={'output_format': 'pcm_24000'},
                    headers={'xi-api-key': api_key, 'Content-Type': 'application/json'},
                    json={'text': text, 'model_id': 'eleven_multilingual_v2'},
                )
        except Exception as exc:
            raise VoiceStudioUnavailable('ElevenLabs TTS niedostępny; nie przełączono na inny silnik.') from exc
        if resp.status_code != 200:
            raise VoiceStudioUnavailable(f'ElevenLabs TTS odrzucił żądanie (HTTP {resp.status_code}).')
        pcm = resp.content
        if not pcm or len(pcm) > MAX_AUDIO_BYTES - 44:
            raise VoiceStudioUnavailable('Odpowiedź audio ElevenLabs jest pusta lub zbyt duża.')
        return pcm16_to_wav(pcm, sample_rate=24000, channels=1)


class RoutedVoiceProcessor:
    """Routes STT and TTS strictly to the explicitly selected provider with ZERO silent fallback."""

    def __init__(self, local_processor, provider_store: VoiceProviderStore, elevenlabs_client: ElevenLabsClient):
        self.local_processor = local_processor
        self.provider_store = provider_store
        self.elevenlabs_client = elevenlabs_client

    @staticmethod
    def validate_audio(data: bytes) -> dict:
        return validate_pcm16_audio(data)

    def transcribe(
        self,
        data: bytes,
        *,
        device_id: str | None = None,
        expected_provider: str | None = None,
    ) -> str:
        provider = self.provider_store.stt_provider_for(device_id)
        if expected_provider is not None and (
            expected_provider not in VALID_PROVIDERS or provider != expected_provider
        ):
            raise VoiceStudioUnavailable('Dostawca głosu uległ zmianie w trakcie przetwarzania — przerwano bezpiecznie.')
        if provider == 'local':
            return self.local_processor.transcribe(data)
        if provider == 'elevenlabs':
            if not self.provider_store.allow_cloud_voice:
                raise VoiceStudioUnavailable('Tryb chmurowy ElevenLabs jest wyłączony na PC.')
            return self.elevenlabs_client.transcribe(data)
        raise VoiceStudioUnavailable('Nieznany provider STT.')

    def synthesize(
        self,
        text: str,
        *,
        device_id: str | None = None,
        expected_provider: str | None = None,
    ) -> bytes:
        if (type(text) is not str or not text.strip() or len(text) > MAX_TTS_TOTAL_CHARS
                or any(ord(ch) < 32 and ch not in '\n\t' for ch in text)):
            raise ValueError(f'Nieprawidłowy tekst do syntezy (limit {MAX_TTS_TOTAL_CHARS} znaków).')
        provider = self.provider_store.tts_provider_for(device_id)
        if expected_provider is not None and (
            expected_provider not in VALID_PROVIDERS or provider != expected_provider
        ):
            raise VoiceStudioUnavailable('Dostawca głosu uległ zmianie w trakcie przetwarzania — przerwano bezpiecznie.')
        if provider == 'local':
            synth = self.local_processor.synthesize
        elif provider == 'elevenlabs':
            if not self.provider_store.allow_cloud_voice:
                raise VoiceStudioUnavailable('Tryb chmurowy ElevenLabs jest wyłączony na PC.')
            synth = self.elevenlabs_client.synthesize
        else:
            raise VoiceStudioUnavailable('Nieznany provider TTS.')

        start_epoch = self.provider_store.consent_epoch(device_id)
        chunks = split_tts_chunks(text, max_chars=MAX_TTS_CHUNK_CHARS)
        if not chunks:
            raise ValueError('Brak treści do syntezy TTS.')

        def _assert_still_authorized() -> None:
            cur_provider = self.provider_store.tts_provider_for(device_id)
            if (
                cur_provider != provider
                or (expected_provider is not None and cur_provider != expected_provider)
                or self.provider_store.consent_epoch(device_id) != start_epoch
            ):
                raise VoiceStudioUnavailable('Dostawca głosu uległ zmianie lub urządzenie zostało wylogowane — przerwano bezpiecznie.')
            if provider == 'elevenlabs' and not self.provider_store.allow_cloud_voice:
                raise VoiceStudioUnavailable('Tryb chmurowy ElevenLabs został wyłączony na PC.')

        if len(chunks) == 1:
            _assert_still_authorized()
            acc = WavConcatAccumulator()
            acc.add_chunk(synth(chunks[0]))
            return acc.build()
        acc = WavConcatAccumulator()
        for idx, chunk in enumerate(chunks):
            _assert_still_authorized()
            if idx > 0 and not acc.has_budget_for_another():
                raise VoiceStudioUnavailable('Łączne nagranie TTS przekracza maksymalny limit czasu lub rozmiaru.')
            acc.add_chunk(synth(chunk))
        return acc.build()

    def is_available(self) -> bool:
        probe = getattr(self.local_processor, 'is_available', None)
        return bool(probe()) if callable(probe) else True
