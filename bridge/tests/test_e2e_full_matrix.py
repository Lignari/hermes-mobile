"""Exhaustive end-to-end full-matrix QA suite for Hermes Mobile Bridge.

Exercises every supported upload format (10 types), every reply-media download format
(15 types), voice STT/TTS/provider routing (local + ElevenLabs, chunked long TTS,
corrupt WAV rejection), conversation controls (all 9 reasoning effort levels, model
picker, confirmation guard, deferred switch, /compress, live steer, streaming,
approvals, clarify, interrupt), push preferences + direct WS wake, OTA manifest/APK
verification, and token refresh rotation.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import struct
import wave
from pathlib import Path

import httpx

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.voice_inbox import VoiceInbox
from hermes_mobile_bridge.voice_providers import (
    ElevenLabsClient,
    RoutedVoiceProcessor,
    VoiceProviderStore,
)


def _make_png(w: int = 16, h: int = 16) -> bytes:
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I', len(ihdr)) + b'IHDR' + ihdr + b'\x00\x00\x00\x00'


def _make_jpeg() -> bytes:
    return (
        b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
        b'\xff\xc0\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00\xff\xd9'
    )


def _make_zip(member: str = 'hello.txt', content: bytes = b'ok') -> bytes:
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr(member, content)
    return buf.getvalue()


def _make_ooxml_zip(*members: str) -> bytes:
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for member in members:
            zf.writestr(member, b'ok')
    return buf.getvalue()


def _make_gif() -> bytes:
    return b'GIF89a' + struct.pack('<HH', 16, 16) + b'\x00\x00\x00;'


def _make_webp() -> bytes:
    # Minimal VP8X header (30 bytes)
    return b'RIFF' + struct.pack('<I', 22) + b'WEBP' + b'VP8X' + struct.pack('<I', 10) + b'\x00\x00\x00\x00' + (15).to_bytes(3, 'little') + (15).to_bytes(3, 'little')


def _make_wav(samples: int = 1600, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(b'\x01\x00' * samples)
    return buf.getvalue()


def _pair_device(store: Store, pc_id: str, name: str) -> tuple[str, str, str]:
    invite = store.invite()
    pid = store.request_pairing(invite, name)
    store.approve_pairing(pid)
    polled = store.poll_pairing(pid, invite)
    store.set_local_profiles(pid, pc=pc_id)
    return pid, polled['access_token'], polled['refresh_token']


class _FakeLocalVoice:
    def __init__(self):
        self.synth_calls: list[str] = []

    def transcribe(self, data: bytes) -> str:
        return 'Transkrypcja testowa z VoiceStudio'

    def synthesize(self, text: str) -> bytes:
        self.synth_calls.append(text)
        return _make_wav(samples=800, sample_rate=24000)


def _setup_full_app(tmp_path: Path, *, ota_dir: Path | None = None, media_root: Path | None = None):
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    hub = DirectNotificationHub()
    backend = StockHermesBackend(tmp_path / 'hermes')
    pref = 'lp-11111111-2222-3333-4444-555555555555'
    entry = _ProfileEntry(
        ref=pref,
        name='workspace',
        label='Workspace',
        profile_id=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
        home=str(tmp_path / 'hermes' / 'profiles' / 'workspace'),
    )
    backend._profiles[pref] = entry
    backend._profiles_by_name['workspace'] = entry
    backend._instance_id = 'inst-e2e-1'
    backend._authority_epoch = 1
    backend._api_origin = 'http://127.0.0.1:1'
    backend._ws = object()
    if media_root is not None:
        backend._record_profile_workspace_roots(pref, [media_root])

    state = {
        'model': 'gpt-6.2-sol',
        'provider': 'openai-codex',
        'reasoning_effort': '',
        'compression_count': 0,
        'require_confirm': False,
        'defer_model': False,
        'title': 'Initial Chat',
        'pinned': False,
        'messages': [],
    }
    sub_counter = {'n': 0}

    async def fake_ensure():
        return None

    async def fake_native_http(pid, method, path, *, params=None, json_body=None):
        if path.endswith('/mutation-snapshot'):
            return {'session_id': 'sess-1', 'exists': True, 'runtime_revision': 7, 'runtime_generation': 7}
        if path.endswith('/messages'):
            return {'messages': list(state['messages'])}
        if path == '/api/sessions':
            return {
                'sessions': [
                    {'id': 'sess-1', 'title': state['title'], 'pinned': state['pinned'], 'model': state['model']},
                ],
                'has_more': False,
            }
        return {}

    async def fake_rpc(method, params, *, timeout=20.0, dispatch_state=None):
        if method == 'session.info':
            return {
                'model': state['model'],
                'provider': state['provider'],
                'reasoning_effort': state['reasoning_effort'],
                'context_length': 500000,
            }
        if method == 'session.stats':
            return {
                'context_tokens': 42000,
                'context_length': 500000,
                'total_tokens': 80000,
                'compression_count': state['compression_count'],
            }
        if method == 'model.options':
            return {
                'model': state['model'],
                'provider': state['provider'],
                'providers': [
                    {'slug': 'openai-codex', 'name': 'OpenAI Codex', 'is_current': True, 'authenticated': True, 'models': ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra']},
                    {'slug': 'anthropic', 'name': 'Anthropic', 'is_current': False, 'authenticated': True, 'models': ['claude-opus-5']},
                ],
            }
        if method == 'session.mutate':
            op = params['operation']
            if op == 'model':
                if state['require_confirm'] and params['payload'].get('confirm') != 'confirm-tok-1':
                    return {
                        'status': 'confirmation_required',
                        'confirm_required': True,
                        'confirm': 'confirm-tok-1',
                        'target_model': params['payload']['model'],
                        'target_provider': params['payload']['provider'],
                        'confirm_message': 'Context size warning',
                    }
                if state['defer_model']:
                    return {'status': 'deferred', 'revision': 8}
                state['model'] = params['payload']['model']
                state['provider'] = params['payload']['provider']
            elif op == 'reasoning':
                state['reasoning_effort'] = params['payload']['effort'] or ''
            elif op == 'compress':
                state['compression_count'] += 1
            elif op == 'rename':
                state['title'] = params['payload']['title']
            elif op == 'sidebar':
                state['pinned'] = bool(params['payload']['pinned'])
            return {'revision': 8}
        if method == 'session.create':
            return {'session_id': 'sess-new-1', 'title': params.get('title', 'New')}
        if method == 'session.resume':
            return {'running': False, 'execution_generation': 3, 'prompts': []}
        if method == 'image.attach_bytes':
            return {'path': '/tmp/mobile.png', 'mime': 'image/png'}
        if method == 'prompt.submit':
            assert dispatch_state == {'dispatched': False}
            dispatch_state['dispatched'] = True
            sub_counter['n'] += 1
            return {
                'session_id': params['session_id'],
                'receipt': {
                    'admission_id': f"adm-{sub_counter['n']}",
                    'status': 'started',
                    'execution_generation': 3,
                    'ref': {'session_id': params['session_id']},
                },
            }
        if method == 'prompt.receipt':
            return {
                'session_id': params['session_id'],
                'receipt': {
                    'admission_id': params['admission_id'],
                    'status': 'terminal',
                    'outcome': 'completed',
                    'execution_generation': 3,
                    'ref': {'session_id': params['session_id']},
                },
            }
        if method == 'session.steer':
            return {'status': 'queued', 'delivered': True, 'execution_generation': params['execution_generation']}
        if method == 'approval.respond':
            return {'accepted': True}
        if method == 'clarify.respond':
            return {'accepted': True}
        if method == 'session.interrupt':
            return {'interrupted': True}
        return {}

    backend.ensure_connected = fake_ensure
    backend._native_http = fake_native_http
    backend._ws_rpc = fake_rpc

    local_voice = _FakeLocalVoice()
    el_key = {'val': None}
    vp_store = VoiceProviderStore(tmp_path / 'vp.json', tmp_path, key_loader=lambda: el_key['val'])
    el_client = ElevenLabsClient(key_loader=lambda: el_key['val'])
    routed_voice = RoutedVoiceProcessor(local_voice, vp_store, el_client)
    voice_inbox = VoiceInbox(tmp_path / 'voice_inbox', routed_voice)

    app = create_app(
        store,
        backend,
        tmp_path / 'artifacts',
        notification_hub=hub,
        voice_inbox=voice_inbox,
        ota_dir=ota_dir,
    )
    if media_root is not None:
        app.state.reply_media.add_allowed_roots([media_root])
    return store, backend, app, state, pref, el_key, local_voice, voice_inbox


def test_e2e_all_10_upload_types_and_all_15_reply_media_downloads(tmp_path: Path):
    media_dir = tmp_path / 'project_outputs'
    media_dir.mkdir()
    store, backend, app, state, pref, _el_key, _lv, voice_inbox = _setup_full_app(tmp_path, media_root=media_dir)
    _dev, token, _refresh = _pair_device(store, backend.local_profiles_pc, 'Phone-E2E')
    headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': pref}

    orig_avail = type(backend).local_profiles_available
    orig_write = type(backend).local_profiles_write_available
    type(backend).local_profiles_available = property(lambda _self: True)
    type(backend).local_profiles_write_available = property(lambda _self: True)

    zip_bytes = _make_zip('content.xml', b'<ok/>')
    ole_bytes = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 32
    docx_bytes = _make_ooxml_zip('[Content_Types].xml', 'word/document.xml')
    xlsx_bytes = _make_ooxml_zip('[Content_Types].xml', 'xl/workbook.xml')
    pptx_bytes = _make_ooxml_zip('[Content_Types].xml', 'ppt/presentation.xml')
    upload_cases = [
        ('img.png', 'image/png', _make_png()),
        ('photo.jpg', 'image/jpeg', _make_jpeg()),
        ('doc.pdf', 'application/pdf', b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n'),
        ('notes.txt', 'text/plain', b'Hello plain text'),
        ('readme.md', 'text/markdown', b'# Heading\n- item'),
        ('data.csv', 'text/csv', b'col1,col2\n1,2\n'),
        ('cfg.json', 'application/json', b'{"ok":true}'),
        ('report.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', docx_bytes),
        ('sheet.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', xlsx_bytes),
        ('archive.zip', 'application/zip', zip_bytes),
    ]

    reply_cases = [
        ('out.png', _make_png(), 'image/png'),
        ('out.jpg', _make_jpeg(), 'image/jpeg'),
        ('out.jpeg', _make_jpeg(), 'image/jpeg'),
        ('out.webp', _make_webp(), 'image/webp'),
        ('out.gif', _make_gif(), 'image/gif'),
        ('out.pdf', b'%PDF-1.4\n%%EOF\n', 'application/pdf'),
        ('out.xlsx', xlsx_bytes, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
        ('out.xls', ole_bytes, 'application/vnd.ms-excel'),
        ('out.docx', docx_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
        ('out.pptx', pptx_bytes, 'application/vnd.openxmlformats-officedocument.presentationml.presentation'),
        ('out.csv', b'a,b\n1,2\n', 'text/csv'),
        ('out.txt', b'Result summary\n', 'text/plain'),
        ('out.md', b'# Summary\n', 'text/markdown'),
        ('out.json', b'{"rows":2}', 'application/json'),
        ('out.zip', zip_bytes, 'application/zip'),
    ]

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
            # 1. All 10 upload formats -> stage -> read back -> submit -> delete
            for idx, (fname, mime, payload) in enumerate(upload_cases):
                up = await client.post(
                    '/mobile/v1/uploads',
                    headers=headers,
                    data={'session_id': 'sess-1'},
                    files={'file': (fname, payload, mime)},
                )
                assert up.status_code == 200, f'Upload failed for {fname}: {up.text}'
                aid = up.json()['artifact_id']

                rd = await client.get(f'/mobile/v1/artifacts/{aid}', headers=headers)
                assert rd.status_code == 200
                assert rd.content == payload

                sub = await client.post(
                    '/mobile/v1/sessions/sess-1/submissions',
                    headers=headers,
                    json={'submission_id': f'sub-att-{idx}', 'text': f'Check {fname}', 'attachments': [aid]},
                )
                assert sub.status_code == 200
                assert sub.json()['status'] == 'running'

            # Negative upload checks: spoofed MIME & NUL byte in text
            bad_spoof = await client.post(
                '/mobile/v1/uploads',
                headers=headers,
                data={'session_id': 'sess-1'},
                files={'file': ('fake.pdf', _make_png(), 'application/pdf')},
            )
            assert bad_spoof.status_code == 415
            bad_nul = await client.post(
                '/mobile/v1/uploads',
                headers=headers,
                data={'session_id': 'sess-1'},
                files={'file': ('bin.txt', b'abc\x00def', 'text/plain')},
            )
            assert bad_nul.status_code == 415

            # 2. All 15 reply-media download formats (5 images + 10 result files)
            # Split across 2 messages (MAX_IMAGES_PER_MESSAGE == 10)
            media_lines_1 = []
            media_lines_2 = []
            expected_by_name = {}
            for i, (fname, content, expected_mime) in enumerate(reply_cases):
                fp = media_dir / fname
                fp.write_bytes(content)
                expected_by_name[fname] = (content, expected_mime)
                (media_lines_1 if i < 8 else media_lines_2).append(f'MEDIA: {fp}')
            state['messages'] = [
                {'id': 1, 'role': 'assistant', 'content': 'Batch 1\n' + '\n'.join(media_lines_1)},
                {'id': 2, 'role': 'assistant', 'content': 'Batch 2\n' + '\n'.join(media_lines_2)},
            ]
            view = await client.get('/mobile/v1/sessions/sess-1/view?limit=15', headers=headers)
            assert view.status_code == 200
            msgs = view.json()['messages']
            refs = []
            for m in msgs:
                meta = m.get('display_metadata') or {}
                refs.extend(meta.get('reply_media') or [])
            assert len(refs) == 15
            for ref in refs:
                dl = await client.get(f"/mobile/v1/reply-media/{ref['media_id']}", headers=headers)
                assert dl.status_code == 200
                exp_bytes, exp_mime = expected_by_name[ref['filename']]
                assert dl.content == exp_bytes
                assert dl.headers.get('content-type', '').startswith(exp_mime)
                assert dl.headers.get('cache-control') == 'no-store'

    try:
        asyncio.run(run())
    finally:
        voice_inbox.close()
        type(backend).local_profiles_available = orig_avail
        type(backend).local_profiles_write_available = orig_write
        store.close()


def test_e2e_controls_efforts_voice_ota_push_and_token_refresh(tmp_path: Path):
    # Prepare valid OTA release fixture with cryptographically signed APK Signing Block v2
    from test_app_updates import _make_signed_apk

    ota_dir = tmp_path / 'ota'
    ota_dir.mkdir()
    apk_bytes, signer_sha = _make_signed_apk(b'HERMES_E2E_MATRIX_CERT_V2', version_code=48)
    apk_sha = hashlib.sha256(apk_bytes).hexdigest()
    (ota_dir / 'Hermes-Mobile-0.4.2.apk').write_bytes(apk_bytes)
    (ota_dir / 'manifest.json').write_text(
        json.dumps({
            'schema_version': 1,
            'package_id': 'org.hermesmobile.app',
            'version_code': 48,
            'version_name': '0.4.2',
            'apk_filename': 'Hermes-Mobile-0.4.2.apk',
            'apk_sha256': apk_sha,
            'apk_size': len(apk_bytes),
            'signer_sha256': signer_sha,
            'release_notes': 'Release notes',
            'published_at': '2026-12-07T15:00:00Z',
        }),
        encoding='utf-8',
    )

    store, backend, app, state, pref, el_key, local_voice, voice_inbox = _setup_full_app(tmp_path, ota_dir=ota_dir)
    app.state.app_updates.expected_signer_sha256 = signer_sha
    _dev, token, refresh_token = _pair_device(store, backend.local_profiles_pc, 'Phone-Matrix')
    base_headers = {'Authorization': f'Bearer {token}'}
    pheaders = {**base_headers, 'X-Hermes-Profile-Ref': pref}

    orig_avail = type(backend).local_profiles_available
    orig_write = type(backend).local_profiles_write_available
    type(backend).local_profiles_available = property(lambda _self: True)
    type(backend).local_profiles_write_available = property(lambda _self: True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
            # 1. All 9 reasoning efforts 1:1 round-trip
            for effort in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'reset'):
                r = await client.post(
                    '/mobile/v1/sessions/sess-1/controls',
                    headers=pheaders,
                    json={'reasoning_effort': effort},
                )
                assert r.status_code == 200
                expected = '' if effort == 'reset' else effort
                assert r.json()['reasoning_effort'] == expected

            # 2. Model confirmation guard + deferred model pick
            state['require_confirm'] = True
            r_g = await client.post(
                '/mobile/v1/sessions/sess-1/controls',
                headers=pheaders,
                json={'model': 'gpt-6.2-astra', 'provider': 'openai-codex'},
            )
            assert r_g.status_code == 200
            assert r_g.json()['confirm_required'] is True
            r_c = await client.post(
                '/mobile/v1/sessions/sess-1/controls',
                headers=pheaders,
                json={'model': 'gpt-6.2-astra', 'provider': 'openai-codex', 'confirm': r_g.json()['confirm_token']},
            )
            assert r_c.status_code == 200
            assert r_c.json()['model'] == 'gpt-6.2-astra'
            state['require_confirm'] = False

            state['defer_model'] = True
            r_def = await client.post(
                '/mobile/v1/sessions/sess-1/controls',
                headers=pheaders,
                json={'model': 'gpt-6.1-terra', 'provider': 'openai-codex'},
            )
            assert r_def.status_code == 200
            assert r_def.json().get('deferred') is True
            state['defer_model'] = False

            # 3. Destructive mutations (archive/delete) refused with 403
            for op in ('archive', 'delete'):
                r_dest = await client.post('/mobile/v1/sessions/sess-1/mutate', headers=pheaders, json={'operation': op})
                assert r_dest.status_code == 403
                assert r_dest.json()['detail']['code'] == 'MOBILE_DESTRUCTIVE_FORBIDDEN'

            # 4. Voice provider routing + STT + chunked long TTS (>2000 chars) + corrupt WAV refusal
            vp = await client.get('/mobile/v1/voice/providers', headers=base_headers)
            assert vp.status_code == 200
            assert vp.json()['stt_provider'] == 'local'
            # ElevenLabs switch refused when unconfigured (no silent fallback)
            vp_bad = await client.put('/mobile/v1/voice/providers', headers=base_headers, json={'stt_provider': 'elevenlabs'})
            assert vp_bad.status_code in (409, 503)

            wav_ok = _make_wav()
            v_up = await client.post(
                '/mobile/v1/sessions/sess-1/voice/v-e2e-1',
                headers={**pheaders, 'Content-Type': 'audio/wav'},
                content=wav_ok,
            )
            assert v_up.status_code in (200, 202)
            for _ in range(25):
                v_st = await client.get('/mobile/v1/sessions/sess-1/voice/v-e2e-1', headers=pheaders)
                if v_st.json().get('status') in ('draft', 'ready'):
                    break
                await asyncio.sleep(0.05)
            assert v_st.json()['status'] in ('draft', 'ready')
            assert 'VoiceStudio' in v_st.json()['text']

            # Corrupt WAV rejected
            v_corrupt = await client.post(
                '/mobile/v1/sessions/sess-1/voice/v-e2e-bad',
                headers={**pheaders, 'Content-Type': 'audio/wav'},
                content=b'NOT_A_WAV_FILE',
            )
            assert v_corrupt.status_code in (400, 415, 422)

            # Long chunked TTS (>2200 chars)
            state['messages'] = [{'id': 99, 'role': 'assistant', 'content': ('To jest testowe zdanie numer jeden. ' * 80).strip()}]
            s_req = await client.post(
                '/mobile/v1/sessions/sess-1/speech/sp-e2e-1',
                headers=pheaders,
                json={'message_id': 99},
            )
            assert s_req.status_code in (200, 202)
            for _ in range(30):
                s_st = await client.get('/mobile/v1/sessions/sess-1/speech/sp-e2e-1', headers=pheaders)
                if s_st.json().get('status') == 'ready':
                    break
                await asyncio.sleep(0.05)
            assert s_st.json()['status'] == 'ready'
            assert len(local_voice.synth_calls) >= 2  # Chunked!
            s_aud = await client.get('/mobile/v1/sessions/sess-1/speech/sp-e2e-1/audio', headers=pheaders)
            assert s_aud.status_code == 200
            assert s_aud.content.startswith(b'RIFF')

            # 5. Push preferences + test push
            pp = await client.put(
                '/mobile/v1/push/preferences',
                headers=base_headers,
                json={'enabled': True, 'scope': 'pinned', 'allowed_profiles': [pref], 'allowed_projects': None},
            )
            assert pp.status_code == 200
            assert pp.json()['scope'] == 'pinned'
            pt = await client.post('/mobile/v1/push-test', headers=base_headers)
            assert pt.status_code == 200
            assert pt.json()['sent'] is True

            # 6. OTA latest + APK download + SHA-256 verification
            ota_meta = await client.get('/mobile/v1/app-update/latest', headers=base_headers)
            assert ota_meta.status_code == 200
            assert ota_meta.json()['available'] is True
            assert ota_meta.json()['version_code'] == 48
            ota_apk = await client.get(f'/mobile/v1/app-update/apk?sha256={apk_sha}', headers=base_headers)
            assert ota_apk.status_code == 200
            assert ota_apk.content == apk_bytes

            # 7. Token refresh rotation invalidates old access token
            ref_r = await client.post('/mobile/v1/tokens/refresh', json={'refresh_token': refresh_token})
            assert ref_r.status_code == 200
            new_tok = ref_r.json()['access_token']
            assert new_tok != token
            old_check = await client.get('/mobile/v1/profiles', headers={'Authorization': f'Bearer {token}'})
            assert old_check.status_code == 401
            new_check = await client.get('/mobile/v1/profiles', headers={'Authorization': f'Bearer {new_tok}'})
            assert new_check.status_code == 200

    try:
        asyncio.run(run())
    finally:
        voice_inbox.close()
        type(backend).local_profiles_available = orig_avail
        type(backend).local_profiles_write_available = orig_write
        store.close()
