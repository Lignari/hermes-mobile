"""Narrow one-job Mobile worker; VoiceStudio receives DATA, never agent commands.

This deliberately does not invoke stt-preview, write its fixed preview file,
import Hermes or connect to a session. STT output has only draft semantics.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys

import stat

HERE = Path(__file__).resolve().parent
MAX_WAV = 12 * 1024 * 1024
MAX_MESSAGE = MAX_WAV * 4 // 3 + 4096


def _require_safe_studio_dir() -> Path:
    raw = os.environ.get('HERMES_VOICE_STUDIO_DIR', '').strip()
    if not raw:
        raise RuntimeError('voice_studio_not_configured')
    p = Path(raw)
    if not p.is_absolute():
        raise RuntimeError('voice_studio_path_must_be_absolute')
    for part in (*reversed(p.parents), p):
        if part.exists():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                raise RuntimeError('voice_studio_symlink_refused')
    resolved = p.resolve(strict=True)
    bridge_py = resolved / 'voice_bridge.py'
    binfo = bridge_py.lstat()
    if (
        stat.S_ISLNK(binfo.st_mode)
        or bool(getattr(binfo, 'st_file_attributes', 0) & 0x400)
        or not stat.S_ISREG(binfo.st_mode)
        or binfo.st_nlink != 1
    ):
        raise RuntimeError('voice_studio_bridge_invalid')
    return resolved


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_data_key')
        result[key] = value
    return result


def main():
    raw = sys.stdin.buffer.read(MAX_MESSAGE + 1)
    if len(raw) > MAX_MESSAGE:
        raise ValueError('bounded_data_required')
    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError('data_object_required')
    op = value.get('op')
    if (op == 'stt_draft' and set(value) != {'op', 'wav'} or
            op == 'tts_attachment' and set(value) != {'op', 'text'} or
            op not in ('stt_draft', 'tts_attachment')):
        raise ValueError('unsupported_data_operation')
    spec = importlib.util.spec_from_file_location('_mobile_voice_data_policy', HERE / 'voice_studio.py')
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    if op == 'stt_draft':
        if type(value['wav']) is not str or len(value['wav']) > MAX_MESSAGE - 4096:
            raise ValueError('invalid_audio_data')
        data = base64.b64decode(value['wav'], validate=True)
        policy.validate_pcm16_audio(data)
        payload = {'op': 'stt', 'wav': base64.b64encode(data).decode('ascii')}
    else:
        text = value['text']
        if (type(text) is not str or not text.strip() or len(text) > 2000 or
                any(ord(char) < 32 and char not in '\n\t' for char in text)):
            raise ValueError('invalid_text_data')
        payload = {'op': 'tts', 'text': text}
    # This existing approved bridge rechecks the exact pinned container image,
    # user, no-network/read-only profile, mounts and integrity before inference.
    # No VoiceStudio files or sandbox settings are changed by this caller.
    studio_dir = _require_safe_studio_dir()
    sys.path.insert(0, str(studio_dir))
    import voice_bridge
    result = voice_bridge.request(payload, timeout=280)
    if op == 'stt_draft':
        text = result.get('text')
        if (type(text) is not str or len(text) > 20000 or
                any(ord(char) < 32 and char not in '\n\t' for char in text)):
            raise ValueError('invalid_draft_output')
        reply = {'ok': True, 'op': op, 'text': text}
    else:
        data = base64.b64decode(result['wav'], validate=True)
        policy.validate_pcm16_audio(data)
        reply = {'ok': True, 'op': op, 'wav': base64.b64encode(data).decode('ascii')}
    encoded = json.dumps(reply, ensure_ascii=False).encode('utf-8')
    if len(encoded) > MAX_MESSAGE:
        raise ValueError('bounded_output_required')
    sys.stdout.buffer.write(encoded)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # No transcript, provider body, recording bytes or environment in logs.
        sys.stdout.write('{"ok":false,"error":"local_voice_request_failed"}')
        raise SystemExit(1)
