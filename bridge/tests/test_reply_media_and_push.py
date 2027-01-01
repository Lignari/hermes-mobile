"""Tests for inline MEDIA: reply images, profile isolation, and POST /mobile/v1/push-test."""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.notifications import DirectNotificationHub, make_wake_payload
from hermes_mobile_bridge.reply_media import ReplyMediaRegistry
from hermes_mobile_bridge.store import Store

PC_ID = 'b' * 64
PNG_BYTES = (
    b'\x89PNG\r\n\x1a\n'
    + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
    + b'\x00' * 16
)
JPG_BYTES = (
    b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
    b'\xff\xc0\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00\xff\xd9'
)


def test_reply_media_registry_validates_and_isolates_profiles(tmp_path: Path):
    img = tmp_path / 'sample.jpg'
    img.write_bytes(JPG_BYTES)
    fake_img = tmp_path / 'not_really.png'
    fake_img.write_bytes(b'NOT-A-PNG')

    reg = ReplyMediaRegistry(max_entries=16, allowed_roots=(tmp_path,))
    page = {
        'session_id': 's-shop-1',
        'messages': [
            {
                'row_id': 2295,
                'role': 'assistant',
                'text': f'Inspiracja:\n\nMEDIA:{img}\n\nMEDIA:{fake_img}\n\nMEDIA:{tmp_path / "missing.jpg"}',
            }
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_shop')
    meta = enriched['messages'][0]['display_metadata']
    assert 'reply_media' in meta
    assert len(meta['reply_media']) == 1
    ref = meta['reply_media'][0]
    assert ref['media_id'].startswith('rm_')
    assert ref['filename'] == 'sample.jpg'
    assert ref['mime'] == 'image/jpeg'
    assert str(img) not in str(ref)

    entry, data = reg.read(ref['media_id'], profile_ref='prof_shop')
    assert data == JPG_BYTES
    assert entry['filename'] == 'sample.jpg'

    # Foreign profile_ref MUST NOT read another profile's media
    with pytest.raises(KeyError):
        reg.read(ref['media_id'], profile_ref='prof_other')


class StubReplyMediaBackend:
    def __init__(self, img_path: Path):
        self._expected_runtime = 'rt-1'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID
        self._img_path = img_path

    async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
        if authorize:
            authorize()
        if method == 'session.view.page':
            return {
                'schema_version': 1,
                'available': True,
                'session_id': params['session_id'],
                'coverage': 'owner-passive-display-window-v1',
                'authoritative_display': True,
                'atomic': False,
                'owner': {'instance_id': 'inst-1', 'profile_id': 'shop', 'authority_epoch': 1},
                'pagination': {'limit': 15, 'returned': 1, 'source_returned': 1, 'has_older': False, 'older_cursor': None},
                'messages': [
                    {'row_id': 10, 'role': 'assistant', 'text': f'Gotowe zdjęcie:\n\nMEDIA:{self._img_path}'},
                ],
                'window': {'history_generation': 'rev-1', 'upper_bound': 'ub-1', 'projection_version': 'canonical-display-v1'},
                'raw_state': {'known': True, 'is_empty': False},
                'execution': {'state': 'idle', 'execution_generation': 1, 'inflight': None},
                'stream': {'replay_epoch': None, 'last_sequence': None},
            }
        raise AssertionError(f'unexpected {method}')

    async def capabilities(self):
        return {'connected': True}


class RecordingHub(DirectNotificationHub):
    def __init__(self):
        super().__init__()
        self.sent = []

    def publish(self, device_id, event, request_ref=None, *, kind=None):
        self.sent.append((device_id, event, request_ref, kind))
        return super().publish(device_id, event, request_ref, kind=kind)


def test_http_reply_media_and_push_test(tmp_path: Path):
    async def run():
        img = tmp_path / 'preview.png'
        img.write_bytes(PNG_BYTES)
        store = Store(tmp_path / 'meta.sqlite3', 'default')
        invite = store.invite()
        device_id = store.request_pairing(invite, 'Phone-1')
        store.approve_pairing(device_id)
        issued = store.poll_pairing(device_id, invite)
        store.set_local_profiles(device_id, pc=PC_ID)
        headers = {'Authorization': f"Bearer {issued['access_token']}"}
        hub = RecordingHub()
        app = create_app(store, StubReplyMediaBackend(img), tmp_path / 'artifacts', notification_hub=hub)
        app.state.reply_media.add_allowed_roots([tmp_path])

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='https://localhost',
            ) as client:
                # 1. GET /sessions/{id}/view enriches reply_media
                p_headers = {**headers, 'X-Hermes-Profile-Ref': 'prof_shop'}
                r = await client.get('/mobile/v1/sessions/sess-1/view', headers=p_headers)
                assert r.status_code == 200
                refs = r.json()['messages'][0]['display_metadata']['reply_media']
                assert len(refs) == 1
                media_id = refs[0]['media_id']

                # 2. GET /reply-media/{media_id} streams PNG with Cache-Control: no-store
                r2 = await client.get(f'/mobile/v1/reply-media/{media_id}', headers=p_headers)
                assert r2.status_code == 200
                assert r2.content == PNG_BYTES
                assert r2.headers.get('cache-control') == 'no-store'

                # 3. Different profile_ref gets 404
                other_headers = {**headers, 'X-Hermes-Profile-Ref': 'prof_other'}
                r3 = await client.get(f'/mobile/v1/reply-media/{media_id}', headers=other_headers)
                assert r3.status_code == 404

                # 4. POST /push-test needs no token: direct wake over the Tailscale stream
                r4 = await client.post('/mobile/v1/push-test', headers=headers)
                assert r4.status_code == 200
                assert r4.json() == {'sent': True, 'transport': 'direct_ws', 'delivered_live': False}

                # 5. Legacy token PUT is an accepted no-op; the test wake is content-free
                r5 = await client.put('/mobile/v1/push-token', headers=headers, json={'token': 'legacy-token-123456'})
                assert r5.status_code == 200 and r5.json()['transport'] == 'direct_ws'
                r6 = await client.post('/mobile/v1/push-test', headers=headers)
                assert r6.status_code == 200
                assert r6.json()['sent'] is True
                assert hub.sent == [(device_id, 'test', None, 'test')] * 2
        finally:
            store.close()

    asyncio.run(run())


def test_wake_payload_backward_compat_and_kind():
    assert make_wake_payload('approval') == {'wake': '1'}
    assert make_wake_payload('test', kind='test') == {'wake': '1', 'kind': 'test'}


def test_reply_media_blocks_non_assistant_foreign_roots_and_denied_segments(tmp_path: Path):
    allowed_dir = tmp_path / 'allowed'
    allowed_dir.mkdir()
    outside_dir = tmp_path / 'outside'
    outside_dir.mkdir()
    private_dir = allowed_dir / '.private'
    private_dir.mkdir()

    ok_img = allowed_dir / 'ok.png'
    ok_img.write_bytes(PNG_BYTES)
    outside_img = outside_dir / 'secret.png'
    outside_img.write_bytes(PNG_BYTES)
    private_img = private_dir / 'leak.png'
    private_img.write_bytes(PNG_BYTES)

    reg = ReplyMediaRegistry(max_entries=16, allowed_roots=[allowed_dir])
    page = {
        'session_id': 's-sec',
        'messages': [
            # User role MUST NEVER trigger MEDIA: resolution
            {'row_id': 1, 'role': 'user', 'text': f'MEDIA:{ok_img}'},
            # Assistant referencing outside allowed_roots or .private MUST be rejected
            {'row_id': 2, 'role': 'assistant', 'text': f'MEDIA:{outside_img}\nMEDIA:{private_img}'},
            # Legitimate assistant image inside allowed_dir succeeds
            {'row_id': 3, 'role': 'assistant', 'text': f'MEDIA:{ok_img}'},
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_shop', device_id='dev-A')
    assert 'display_metadata' not in enriched['messages'][0]
    assert 'display_metadata' not in enriched['messages'][1]
    refs = enriched['messages'][2]['display_metadata']['reply_media']
    assert len(refs) == 1
    mid = refs[0]['media_id']

    # Device A can read; Device B MUST be denied (IDOR protection)
    _, data = reg.read(mid, profile_ref='prof_shop', device_id='dev-A')
    assert data == PNG_BYTES
    with pytest.raises(KeyError):
        reg.read(mid, profile_ref='prof_shop', device_id='dev-B')


def test_http_security_headers_device_isolation_and_push_test_rate_limit(tmp_path: Path):
    async def run():
        img = tmp_path / 'preview.png'
        img.write_bytes(PNG_BYTES)
        store = Store(tmp_path / 'meta.sqlite3', 'default')

        def pair_device(name: str):
            inv = store.invite()
            dev = store.request_pairing(inv, name)
            store.approve_pairing(dev)
            issued = store.poll_pairing(dev, inv)
            store.set_local_profiles(dev, pc=PC_ID)
            return dev, issued['access_token']

        dev_a, tok_a = pair_device('Phone-A')
        _, tok_b = pair_device('Phone-B')
        app = create_app(store, StubReplyMediaBackend(img), tmp_path / 'artifacts')
        app.state.reply_media.add_allowed_roots([tmp_path])

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='https://localhost',
            ) as client:
                ha = {'Authorization': f'Bearer {tok_a}', 'X-Hermes-Profile-Ref': 'prof_shop'}
                hb = {'Authorization': f'Bearer {tok_b}', 'X-Hermes-Profile-Ref': 'prof_shop'}

                r = await client.get('/mobile/v1/sessions/sess-1/view', headers=ha)
                assert r.status_code == 200
                assert r.headers.get('x-content-type-options') == 'nosniff'
                assert r.headers.get('x-frame-options') == 'DENY'
                assert r.headers.get('referrer-policy') == 'no-referrer'
                mid = r.json()['messages'][0]['display_metadata']['reply_media'][0]['media_id']

                # Device B cannot read Device A's reply media
                r_idor = await client.get(f'/mobile/v1/reply-media/{mid}', headers=hb)
                assert r_idor.status_code == 404

                # Device-bound push ref cannot be resolved by Device B
                ref_hex = 'a' * 64
                app.state.remember_profile_push_ref(ref_hex, 'prof_shop', 'sess-1', 'approval', device=dev_a)
                r_ref_a = await client.get(f'/mobile/v1/profile-push-ref/{ref_hex}', headers={'Authorization': f'Bearer {tok_a}'})
                assert r_ref_a.status_code == 200
                r_ref_b = await client.get(f'/mobile/v1/profile-push-ref/{ref_hex}', headers={'Authorization': f'Bearer {tok_b}'})
                assert r_ref_b.status_code == 404

                # Push-test rate limit: 5 allowed, 6th returns 429 + Retry-After
                assert (await client.put('/mobile/v1/push-token', headers={'Authorization': f'Bearer {tok_a}'}, json={'token': 'legacy-token-rate-12345'})).status_code == 200
                for _ in range(5):
                    ok = await client.post('/mobile/v1/push-test', headers={'Authorization': f'Bearer {tok_a}'})
                    assert ok.status_code == 200
                limited = await client.post('/mobile/v1/push-test', headers={'Authorization': f'Bearer {tok_a}'})
                assert limited.status_code == 429
                assert limited.headers.get('retry-after') == '60'
        finally:
            store.close()

    asyncio.run(run())


def _make_png_ihdr(width: int, height: int) -> bytes:
    import struct
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', width, height) + b'\x08\x02\x00\x00\x00' + b'\x00' * 16


def test_reply_media_rejects_decompression_bomb_and_accepts_normal_png(tmp_path: Path):
    bomb = tmp_path / 'bomb.png'
    bomb.write_bytes(_make_png_ihdr(30000, 30000))
    ok = tmp_path / 'ok.png'
    ok.write_bytes(_make_png_ihdr(64, 64))

    reg = ReplyMediaRegistry(max_entries=16, allowed_roots=[tmp_path])
    page = {
        'session_id': 's-bomb',
        'messages': [
            {'row_id': 1, 'role': 'assistant', 'text': f'MEDIA:{bomb}'},
            {'row_id': 2, 'role': 'assistant', 'text': f'MEDIA:{ok}'},
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_shop', device_id='dev-1')
    assert 'display_metadata' not in enriched['messages'][0]
    refs = enriched['messages'][1]['display_metadata']['reply_media']
    assert len(refs) == 1
    meta, data = reg.read(refs[0]['media_id'], profile_ref='prof_shop', device_id='dev-1')
    assert meta['mime'] == 'image/png'
    assert data == ok.read_bytes()


def test_voice_endpoints_enforce_per_device_rate_limit(tmp_path: Path):
    from fastapi import HTTPException
    from hermes_mobile_bridge.voice_http import VoiceHTTP

    vh = object.__new__(VoiceHTTP)
    bucket: dict[str, list[float]] = {}
    vh._check_voice_rate(bucket, 'dev-1', 3)
    vh._check_voice_rate(bucket, 'dev-1', 3)
    vh._check_voice_rate(bucket, 'dev-1', 3)
    with pytest.raises(HTTPException) as exc_info:
        vh._check_voice_rate(bucket, 'dev-1', 3)
    assert exc_info.value.status_code == 429
    assert exc_info.value.headers.get('Retry-After') == '60'
    # Other device is isolated
    vh._check_voice_rate(bucket, 'dev-2', 3)


def test_reply_media_supports_result_files_and_rejects_spoofed_or_sensitive(tmp_path: Path):
    proj_dir = tmp_path / 'sample_project'
    proj_dir.mkdir()

    import io
    import zipfile

    xlsx = proj_dir / 'Raport sprzedaży ąęł.xlsx'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('[Content_Types].xml', '<Types/>')
        zf.writestr('xl/workbook.xml', '<workbook/>')
    xlsx.write_bytes(buf.getvalue())
    pdf = proj_dir / 'summary.pdf'
    pdf.write_bytes(b'%PDF-1.7\n%fake\n')
    csv = proj_dir / 'table.csv'
    csv.write_text('a,b\n1,2\n', encoding='utf-8')

    spoof_xlsx = proj_dir / 'spoof.xlsx'
    spoof_xlsx.write_bytes(b'NOT-A-ZIP-ARCHIVE')
    spoof_pdf = proj_dir / 'spoof.pdf'
    spoof_pdf.write_bytes(b'NOT-A-PDF')
    env_file = proj_dir / '.env'
    env_file.write_text('SECRET=1\n', encoding='utf-8')
    key_file = proj_dir / 'secret.key'
    key_file.write_text('PRIVATE', encoding='utf-8')
    db_file = proj_dir / 'state.db'
    db_file.write_bytes(b'SQLite format 3\x00')

    reg = ReplyMediaRegistry(max_entries=32, allowed_roots=[tmp_path / 'initial_empty'])
    # Before adding proj_dir, nothing is allowed
    page_before = {
        'session_id': 's-files',
        'messages': [{'row_id': 1, 'role': 'assistant', 'text': f'MEDIA:{xlsx}'}],
    }
    assert 'display_metadata' not in reg.enrich_view_page(page_before, profile_ref='prof_a')['messages'][0]

    # Dynamically add project root; drive root and denied segments must be ignored
    denied_root = tmp_path / '.ssh'
    denied_root.mkdir()
    denied_csv = denied_root / 'keys.csv'
    denied_csv.write_text('k,v\n1,2\n', encoding='utf-8')
    reg.add_allowed_roots([proj_dir, Path(tmp_path.anchor), denied_root])

    page = {
        'session_id': 's-files',
        'messages': [
            {
                'row_id': 2,
                'role': 'assistant',
                'text': '\n'.join([
                    f'MEDIA:{xlsx}',
                    f'MEDIA:{pdf}',
                    f'MEDIA:{csv}',
                    f'MEDIA:{spoof_xlsx}',
                    f'MEDIA:{spoof_pdf}',
                    f'MEDIA:{env_file}',
                    f'MEDIA:{key_file}',
                    f'MEDIA:{db_file}',
                    f'MEDIA:{denied_csv}',
                ]),
            }
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_a', device_id='dev-1')
    refs = enriched['messages'][0]['display_metadata']['reply_media']
    assert len(refs) == 3
    by_name = {r['filename']: r for r in refs}
    assert by_name['Raport sprzedaży ąęł.xlsx']['kind'] == 'file'
    assert by_name['Raport sprzedaży ąęł.xlsx']['mime'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    assert by_name['summary.pdf']['kind'] == 'file'
    assert by_name['summary.pdf']['mime'] == 'application/pdf'
    assert by_name['table.csv']['kind'] == 'file'
    assert by_name['table.csv']['mime'] == 'text/csv'

    meta, data = reg.read(by_name['Raport sprzedaży ąęł.xlsx']['media_id'], profile_ref='prof_a', device_id='dev-1')
    assert meta['kind'] == 'file'
    assert data.startswith(b'PK\x03\x04')


def test_reply_media_supports_file_uri_and_markdown_local_image(tmp_path: Path):
    proj_dir = tmp_path / 'gallery'
    proj_dir.mkdir()
    img1 = proj_dir / 'photo 1.png'
    img1.write_bytes(_make_png_ihdr(32, 32))
    img2 = proj_dir / 'banner.jpg'
    img2.write_bytes(JPG_BYTES)

    reg = ReplyMediaRegistry(max_entries=16, allowed_roots=[proj_dir])
    uri_path = img1.as_uri()
    page = {
        'session_id': 's-md',
        'messages': [
            {
                'row_id': 1,
                'role': 'assistant',
                'text': f'MEDIA:{uri_path}\n\n![Banner]({img2})\n![Remote](https://example.com/a.png)',
            }
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_a')
    refs = enriched['messages'][0]['display_metadata']['reply_media']
    assert len(refs) == 2
    assert {r['filename'] for r in refs} == {'photo 1.png', 'banner.jpg'}
    assert all(r['kind'] == 'image' for r in refs)


def test_content_disposition_unicode_rfc5987():
    from hermes_mobile_bridge.artifact_http import _content_disposition

    header = _content_disposition('Raport sprzedaży ąęł.xlsx')
    header.encode('latin-1')
    assert 'attachment;' in header
    assert "filename*=UTF-8''" in header
    assert '%C4%85' in header


MP4_BYTES = b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41' + (b'\x00' * 32)
WEBM_BYTES = b'\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81\x01\x42\x82\x84webm' + (b'\x00' * 32)
HEIC_FAKE_MP4 = b'\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heic' + (b'\x00' * 32)


def test_reply_media_video_profile_media_roots_and_path_extraction(tmp_path: Path):
    import json
    import urllib.parse

    gen_imgs = tmp_path / 'prof_a' / 'cache' / 'generated' / 'images'
    gen_vids = tmp_path / 'prof_a' / 'cache' / 'generated' / 'videos'
    gen_imgs.mkdir(parents=True)
    gen_vids.mkdir(parents=True)

    img1 = gen_imgs / 'render 01.png'
    img1.write_bytes(PNG_BYTES)
    vid1 = gen_vids / 'clip_01.mp4'
    vid1.write_bytes(MP4_BYTES)
    vid2 = gen_vids / 'clip_02.webm'
    vid2.write_bytes(WEBM_BYTES)
    bad_vid = gen_vids / 'fake.mp4'
    bad_vid.write_bytes(HEIC_FAKE_MP4)
    secret_json = gen_imgs / 'config.json'
    secret_json.write_text('{"x": 1}', encoding='utf-8')

    reg = ReplyMediaRegistry(max_entries=32, allowed_roots=())
    reg.sync_profile_media_roots({'prof_a': [gen_imgs, gen_vids]})

    encoded_vid1 = urllib.parse.quote(str(vid1), safe='')
    page = {
        'session_id': 's-gen',
        'messages': [
            {
                'row_id': 1,
                'role': 'tool',
                'name': 'video_generate',
                'context': json.dumps({'success': True, 'video': str(vid2)}),
            },
            {
                'row_id': 2,
                'role': 'assistant',
                'text': (
                    f'Wygenerowano obraz: `{img1}` oraz wideo [Video: clip_01.mp4](#media:{encoded_vid1}). '
                    f'Niepoprawne: `{bad_vid}` i `{secret_json}`.'
                ),
            },
            {
                'row_id': 3,
                'role': 'assistant',
                'text': f'Gotowe! **MEDIA: {vid1}**',
            },
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_a', device_id='dev-1')
    refs_msg2 = enriched['messages'][1]['display_metadata']['reply_media']
    by_name = {r['filename']: r for r in refs_msg2}
    assert set(by_name) == {'render 01.png', 'clip_01.mp4', 'clip_02.webm'}
    assert by_name['render 01.png']['kind'] == 'image'
    assert by_name['clip_01.mp4']['kind'] == 'video'
    assert by_name['clip_01.mp4']['mime'] == 'video/mp4'
    assert by_name['clip_02.webm']['kind'] == 'video'
    assert by_name['clip_02.webm']['mime'] == 'video/webm'

    # Inline **MEDIA: ...** also resolves cleanly
    refs_msg3 = enriched['messages'][2]['display_metadata']['reply_media']
    assert len(refs_msg3) == 1 and refs_msg3[0]['kind'] == 'video'

    # Read succeeds for prof_a, fails for prof_b, and evicts when prof_a is removed
    _, data_mp4 = reg.read(by_name['clip_01.mp4']['media_id'], profile_ref='prof_a', device_id='dev-1')
    assert data_mp4 == MP4_BYTES
    with pytest.raises(KeyError):
        reg.read(by_name['clip_01.mp4']['media_id'], profile_ref='prof_b', device_id='dev-1')
    reg.sync_profile_media_roots({})
    with pytest.raises(KeyError):
        reg.read(by_name['clip_01.mp4']['media_id'], profile_ref='prof_a', device_id='dev-1')


def test_reply_media_sentence_period_bold_table_escaped_tool_carry_and_workspace_age(tmp_path):
    """Verify sentence-ending periods, bold/table paths, browser_screenshot, empty tool-call carry, and workspace age split."""
    import json
    import os
    import time
    from hermes_mobile_bridge.reply_media import MAX_REPLY_IMAGE_BYTES

    ws = tmp_path / 'project'
    ws.mkdir()
    img_period = ws / 'chart.png'
    img_bold = ws / 'diagram.png'
    img_table = ws / 'banner.png'
    img_tool = ws / 'shot.png'
    old_pdf = ws / 'report.pdf'
    expired_pdf = ws / 'expired.pdf'
    for p in (img_period, img_bold, img_table, img_tool):
        p.write_bytes(PNG_BYTES)
    old_pdf.write_bytes(b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n')
    expired_pdf.write_bytes(b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n')

    # Sprint I (FR-058): 3-day-old workspace images & PDFs are BOTH served (<= 30 days); 31-day-old PDF is rejected.
    three_days_ago = time.time() - 3 * 86400
    thirty_one_days_ago = time.time() - 31 * 86400
    for p in (img_period, img_bold, img_table, img_tool, old_pdf):
        os.utime(p, (three_days_ago, three_days_ago))
    os.utime(expired_pdf, (thirty_one_days_ago, thirty_one_days_ago))

    reg = ReplyMediaRegistry(allowed_roots=(), allow_workspace=True)
    reg.sync_profile_workspace_roots({'prof_w': [ws]})

    escaped_bold = str(img_bold).replace('\\', '\\\\') if os.name == 'nt' else str(img_bold)
    page = {
        'session_id': 's-img',
        'messages': [
            {
                'row_id': 1,
                'role': 'tool',
                'name': 'browser_screenshot',
                'context': json.dumps({'success': True, 'screenshot_path': str(img_tool)}),
            },
            {
                'row_id': 2,
                'role': 'assistant',
                'text': '',
                'tool_calls': [{'id': 'tc1', 'name': 'terminal'}],
            },
            {
                'row_id': 3,
                'role': 'assistant',
                'text': (
                    f'Zapisałem wykres w {img_period}.\n'
                    f'Podgląd: **{escaped_bold}**\n'
                    f'| Plik | {img_table} |\n'
                    f'MEDIA: {old_pdf}\n'
                    f'MEDIA: {expired_pdf}'
                ),
            },
        ],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_w', device_id='dev-1')
    # Intermediate empty tool-calling assistant row must NOT swallow pending_tool_media
    assert 'display_metadata' not in enriched['messages'][1]
    refs = enriched['messages'][2]['display_metadata']['reply_media']
    names = {r['filename'] for r in refs}
    assert names == {'chart.png', 'diagram.png', 'banner.png', 'shot.png', 'report.pdf'}
    assert 'expired.pdf' not in names

    # Reading 3-day-old workspace images & PDF succeeds
    for ref in refs:
        meta, data = reg.read(ref['media_id'], profile_ref='prof_w', device_id='dev-1')
        if ref['filename'] == 'report.pdf':
            assert meta['kind'] == 'file'
            assert data.startswith(b'%PDF-')
        else:
            assert meta['kind'] == 'image'
            assert data == PNG_BYTES

    # Verify 25 MiB image limit constant
    assert MAX_REPLY_IMAGE_BYTES == 25 * 1024 * 1024




