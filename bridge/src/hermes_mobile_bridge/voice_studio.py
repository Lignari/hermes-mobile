"""Mobile-only, data-only boundary for the isolated local VoiceStudio.

Transcription returns untrusted draft text. This module has no session sender,
approval responder, shell command interpreter or cloud provider.
"""
import base64
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import wave

MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
MAX_TTS_AUDIO_BYTES = 24 * 1024 * 1024
MAX_TTS_AUDIO_SECONDS = 540
MAX_TTS_CHARS = 2000


def validate_pcm16_audio(
    data: bytes,
    *,
    max_bytes: int = MAX_AUDIO_BYTES,
    max_seconds: int = MAX_AUDIO_SECONDS,
) -> dict:
    """Validate bounded complete RIFF PCM16 without a native host media decoder."""
    if type(data) is not bytes or not 44 <= len(data) <= max_bytes:
        raise ValueError('Nieprawidłowy rozmiar nagrania.')
    if (data[:4] != b'RIFF' or data[8:12] != b'WAVE' or
            struct.unpack('<I', data[4:8])[0] + 8 != len(data)):
        raise ValueError('Wymagany jest kompletny plik PCM16 WAV.')
    try:
        with wave.open(io.BytesIO(data), 'rb') as source:
            rate, frames = source.getframerate(), source.getnframes()
            channels, width = source.getnchannels(), source.getsampwidth()
            if (source.getcomptype() != 'NONE' or channels not in (1, 2) or
                    width != 2 or not 16000 <= rate <= 48000 or
                    not 0 < frames <= rate * max_seconds):
                raise ValueError(f'Wymagany PCM16 WAV, 16–48 kHz, mono/stereo, do {max_seconds} sekund.')
            if len(source.readframes(frames)) != frames * channels * width:
                raise ValueError('Nagranie jest niekompletne.')
    except (wave.Error, EOFError, OverflowError) as exc:
        raise ValueError('Nieprawidłowy plik WAV.') from exc
    return {'sample_rate': rate, 'frames': frames, 'channels': channels,
            'seconds': frames / rate}


class VoiceStudioUnavailable(RuntimeError):
    """A bounded local operation failed; no cloud fallback or automatic replay."""


def _validate_studio_dir(raw_dir: Path | str | None) -> Path | None:
    import stat as _stat
    if not raw_dir:
        return None
    p = Path(str(raw_dir).strip())
    if not p.is_absolute():
        return None
    try:
        for part in (*reversed(p.parents), p):
            if part.exists():
                info = part.lstat()
                if _stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                    return None
        resolved = p.resolve(strict=True)
        bridge_py = resolved / 'voice_bridge.py'
        binfo = bridge_py.lstat()
        if _stat.S_ISLNK(binfo.st_mode) or bool(getattr(binfo, 'st_file_attributes', 0) & 0x400):
            return None
        if not _stat.S_ISREG(binfo.st_mode) or binfo.st_nlink != 1:
            return None
        return resolved
    except OSError:
        return None


class VoiceStudioProcessor:
    """Calls only our fixed data worker; no credentials, arbitrary commands or paths."""

    def __init__(self, studio_dir: Path | str | None = None):
        self._explicit_studio_dir = studio_dir

    @staticmethod
    def validate_audio(data: bytes) -> dict:
        return validate_pcm16_audio(data)

    def is_available(self) -> bool:
        raw = self._explicit_studio_dir if self._explicit_studio_dir is not None else os.environ.get('HERMES_VOICE_STUDIO_DIR', '')
        return _validate_studio_dir(raw) is not None

    def _resolve_studio_dir(self) -> Path:
        raw = self._explicit_studio_dir if self._explicit_studio_dir is not None else os.environ.get('HERMES_VOICE_STUDIO_DIR', '')
        valid = _validate_studio_dir(raw)
        if valid is None:
            raise VoiceStudioUnavailable('Lokalne VoiceStudio nie jest skonfigurowane (brak zweryfikowanego voice_studio_dir).')
        return valid

    def _request(self, payload: dict) -> dict:
        studio_dir = self._resolve_studio_dir()
        allowed = {'SYSTEMROOT', 'WINDIR', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                   'PROGRAMDATA', 'TEMP', 'TMP', 'PATH', 'HOMEDRIVE', 'HOMEPATH'}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        env.update(
            PYTHONUTF8='1',
            PYTHONDONTWRITEBYTECODE='1',
            HERMES_VOICE_STUDIO_DIR=str(studio_dir),
        )
        worker = Path(__file__).with_name('voice_studio_worker.py')
        command = [sys.executable, '-I', '-B', '-X', 'utf8', str(worker)]
        try:
            result = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                    timeout=300, shell=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VoiceStudioUnavailable('Lokalna operacja głosowa jest niedostępna; nie ponowiono jej automatycznie.') from exc
        if result.returncode != 0 or len(result.stdout) > MAX_AUDIO_BYTES * 4 // 3 + 4096:
            raise VoiceStudioUnavailable('Lokalne VoiceStudio odmówiło operacji.')
        try:
            value = json.loads(result.stdout)
        except (ValueError, UnicodeError) as exc:
            raise VoiceStudioUnavailable('Nieprawidłowa odpowiedź lokalnego VoiceStudio.') from exc
        if (not isinstance(value, dict) or value.get('ok') is not True or
                value.get('op') != payload['op']):
            raise VoiceStudioUnavailable('Lokalne VoiceStudio nie potwierdziło operacji.')
        return value

    def transcribe(self, data: bytes) -> str:
        validate_pcm16_audio(data)
        result = self._request({'op': 'stt_draft', 'wav': base64.b64encode(data).decode('ascii')})
        text = result.get('text')
        if (set(result) != {'ok', 'op', 'text'} or type(text) is not str or len(text) > 20000 or
                any(ord(char) < 32 and char not in '\n\t' for char in text)):
            raise VoiceStudioUnavailable('Nieprawidłowy szkic lokalnej transkrypcji.')
        return text

    def synthesize(self, text: str) -> bytes:
        if (type(text) is not str or not text.strip() or len(text) > MAX_TTS_CHARS or
                any(ord(char) < 32 and char not in '\n\t' for char in text)):
            raise ValueError('Tekst załącznika TTS musi mieć od 1 do 2000 znaków.')
        result = self._request({'op': 'tts_attachment', 'text': text})
        if set(result) != {'ok', 'op', 'wav'} or type(result.get('wav')) is not str:
            raise VoiceStudioUnavailable('Nieprawidłowy załącznik lokalnego VoiceStudio.')
        try:
            data = base64.b64decode(result['wav'], validate=True)
            validate_pcm16_audio(data)
        except (ValueError, TypeError) as exc:
            raise VoiceStudioUnavailable('Nieprawidłowy plik audio lokalnego VoiceStudio.') from exc
        return data
