"""Sprint C tests: clean file attachment validation & staging (zero Office/ZIP parsing, FR-017/FR-019)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.attachments import (
    DOCX_MIME,
    XLSX_MIME,
    ZIP_MIME,
    materialize_clean_attachment,
    sanitize_attachment_filename,
    validate_attachment_bytes,
)
from hermes_mobile_bridge.store import Store

PC_ID = 'b' * 64


def _valid_png() -> bytes:
    import struct
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', 4, 4) + b'\x08\x02\x00\x00\x00' + b'\x00' * 4


def _valid_jpeg() -> bytes:
    return b'\xff\xd8\xff\xc0\x00\x0b\x08\x00\x04\x00\x04\x01\x01\x11\x00\xff\xd9'


def _valid_zip(*names: str) -> bytes:
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name in (names or ('hello.txt',)):
            zf.writestr(name, 'ok')
    return buf.getvalue()


@pytest.mark.parametrize(('mime', 'payload', 'raw_name', 'expected_ext'), [
    ('image/png', _valid_png(), 'screen.png', '.png'),
    ('image/jpeg', _valid_jpeg(), 'photo.jpg', '.jpg'),
    ('application/pdf', b'%PDF-1.7\n1 0 obj\n', 'raport.pdf', '.pdf'),
    ('text/plain', b'Czesc Hermes\nLinia 2', 'notatki.txt', '.txt'),
    ('text/markdown', b'# Tytul\n- punkt', 'spec.md', '.md'),
    ('text/csv', b'a,b\n1,2\n', 'dane.csv', '.csv'),
    ('application/json', b'{"ok":true}', 'config.json', '.json'),
    (DOCX_MIME, _valid_zip('[Content_Types].xml', 'word/document.xml'), 'umowa.docx', '.docx'),
    (XLSX_MIME, _valid_zip('[Content_Types].xml', 'xl/workbook.xml'), 'budzet.xlsx', '.xlsx'),
    (ZIP_MIME, _valid_zip('data.txt'), 'archiwum.zip', '.zip'),
])
def test_validate_attachment_bytes_accepts_all_clean_types(mime, payload, raw_name, expected_ext):
    canonical, safe_name, size = validate_attachment_bytes(mime, payload, raw_name)
    assert canonical == mime
    assert safe_name.endswith(expected_ext)
    assert size == len(payload)


def test_validate_attachment_bytes_rejects_spoofed_magic_oversized_and_nul():
    # Spoofed PDF as PNG -> mismatch
    with pytest.raises(ValueError, match='UNSUPPORTED_OR_MISMATCHED_TYPE'):
        validate_attachment_bytes('image/png', b'%PDF-1.7', 'fake.png')
    # Non-PK bytes as DOCX -> mismatch
    with pytest.raises(ValueError, match='UNSUPPORTED_OR_MISMATCHED_TYPE'):
        validate_attachment_bytes(DOCX_MIME, b'not-a-zip', 'evil.docx')
    # NUL byte in text/plain -> rejected
    with pytest.raises(ValueError, match='UNSUPPORTED_OR_MISMATCHED_TYPE'):
        validate_attachment_bytes('text/plain', b'hello\x00world', 'bin.txt')
    # Oversized PDF (> 4 MiB)
    with pytest.raises(ValueError, match='FILE_TOO_LARGE'):
        validate_attachment_bytes('application/pdf', b'%PDF-' + b'x' * (4 * 1024 * 1024), 'big.pdf')
    # Oversized image (> 5 MiB)
    with pytest.raises(ValueError, match='FILE_TOO_LARGE'):
        validate_attachment_bytes('image/png', b'\x89PNG\r\n\x1a\n' + b'x' * (5 * 1024 * 1024), 'big.png')
    # Oversized ZIP (> 10 MiB)
    with pytest.raises(ValueError, match='FILE_TOO_LARGE'):
        validate_attachment_bytes(ZIP_MIME, b'PK\x03\x04' + b'x' * (10 * 1024 * 1024), 'big.zip')


def test_sanitize_filename_blocks_traversal_and_unc():
    assert sanitize_attachment_filename('../../etc/passwd.pdf', 'application/pdf') == 'passwd.pdf'
    assert sanitize_attachment_filename(r'\\server\share\secret.docx', DOCX_MIME) == 'secret.docx'
    assert sanitize_attachment_filename('evil.exe', 'application/pdf') == 'evil.pdf'
    assert sanitize_attachment_filename('', 'text/plain') == 'zalacznik.txt'


def test_materialize_clean_attachment_verifies_sha256(tmp_path: Path):
    payload = b'PK\x03\x04raw-docx-payload-never-parsed'
    sha = hashlib.sha256(payload).hexdigest()
    path = materialize_clean_attachment(
        tmp_path, 'prof_a', 'sess-1', 'art-1', '../../umowa.docx', DOCX_MIME, payload, sha,
    )
    assert path.is_file()
    assert path.read_bytes() == payload
    assert path.parent == (tmp_path / 'mobile-attachments').resolve()

    with pytest.raises(ValueError, match='ATTACHMENT_INTEGRITY_MISMATCH'):
        materialize_clean_attachment(
            tmp_path, 'prof_a', 'sess-1', 'art-2', 'umowa.docx', DOCX_MIME, payload, '0' * 64,
        )


class _StubBackend:
    def __init__(self):
        self._expected_runtime = 'rt-1'
        self.generation = 1
        self.local_profiles_available = True
        self.local_profiles_write_available = True
        self.local_profiles_pc = PC_ID
        self.submitted: list[dict] = []

    async def read_local_profiles(self, method, params, *, profile_ref=None, authorize=None):
        if authorize:
            authorize()
        return {'profiles': [{'ref': 'prof_shop', 'label': 'Shop'}]}

    async def submit_local_profile(self, ref, session_id, submission_id, text, *, authorize=None, image_attachment=None):
        if authorize:
            authorize()
        self.submitted.append({
            'ref': ref,
            'session_id': session_id,
            'submission_id': submission_id,
            'text': text,
            'image_attachment': image_attachment,
        })
        return {'submission_id': submission_id, 'admission_id': 'adm-1', 'status': 'admitted'}


def test_addressed_upload_and_submit_clean_pdf_and_docx(tmp_path: Path):
    store = Store(tmp_path / 'bridge.sqlite3', profile='default')
    invite = store.invite()
    device_id = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(device_id)
    issued = store.poll_pairing(device_id, invite)
    store.set_local_profiles(device_id, pc=PC_ID)
    token = issued['access_token']
    backend = _StubBackend()
    app = create_app(store, backend, tmp_path / 'artifacts')
    client = TestClient(app, base_url='https://hermes-pc.example.ts.net')
    headers = {'Authorization': f'Bearer {token}', 'X-Hermes-Profile-Ref': 'prof_shop'}

    # Upload clean DOCX (valid ZIP container) — Bridge inspects central directory only
    import io as _io
    import zipfile as _zipfile
    _buf = _io.BytesIO()
    with _zipfile.ZipFile(_buf, 'w') as _zf:
        _zf.writestr('[Content_Types].xml', b'<Types/>')
        _zf.writestr('word/document.xml', b'<w:document/>')
    docx_bytes = _buf.getvalue()
    up = client.post(
        '/mobile/v1/uploads',
        headers=headers,
        data={'session_id': 'sess-1'},
        files={'file': ('../../oferta.docx', docx_bytes, DOCX_MIME)},
    )
    assert up.status_code == 200
    body = up.json()
    assert body['filename'] == 'oferta.docx'
    assert body['mime'] == DOCX_MIME
    aid = body['artifact_id']

    # Submit message referencing that clean DOCX
    sub = client.post(
        '/mobile/v1/sessions/sess-1/submissions',
        headers=headers,
        json={'submission_id': 'sub-doc-1', 'text': 'Sprawdź tę ofertę.', 'attachments': [aid]},
    )
    assert sub.status_code == 200
    assert len(backend.submitted) == 1
    sent = backend.submitted[0]
    assert sent['image_attachment'] is None
    assert '[Załącznik mobilny]' in sent['text']
    assert 'Plik: oferta.docx' in sent['text']
    assert f'SHA-256: {body["sha256"]}' in sent['text']

    # Spoofed MIME rejected with 415
    bad = client.post(
        '/mobile/v1/uploads',
        headers=headers,
        data={'session_id': 'sess-1'},
        files={'file': ('fake.pdf', b'not-a-pdf', 'application/pdf')},
    )
    assert bad.status_code == 415

    # Decompression bomb PNG (30000x30000 IHDR) rejected with 413
    import struct
    bomb_png = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', 30000, 30000) + b'\x08\x02\x00\x00\x00' + b'\x00' * 16
    bomb_resp = client.post(
        '/mobile/v1/uploads',
        headers=headers,
        data={'session_id': 'sess-1'},
        files={'file': ('bomb.png', bomb_png, 'image/png')},
    )
    assert bomb_resp.status_code == 413
    assert 'dimension' in bomb_resp.json()['detail'].lower()

    # Normal 64x64 PNG accepted
    ok_png = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', 64, 64) + b'\x08\x02\x00\x00\x00' + b'\x00' * 16
    ok_resp = client.post(
        '/mobile/v1/uploads',
        headers=headers,
        data={'session_id': 'sess-1'},
        files={'file': ('ok.png', ok_png, 'image/png')},
    )
    assert ok_resp.status_code == 200

    # An admitted retry is a receipt lookup even after the upload has expired.
    image_id = ok_resp.json()['artifact_id']
    url = '/mobile/v1/sessions/sess-1/submissions'
    body = {'submission_id': 'sub-image-1', 'text': 'Image', 'attachments': [image_id]}
    accepted = client.post(url, headers=headers, json=body)
    assert accepted.status_code == 200
    assert backend.submitted[-1]['image_attachment']['ext'] == 'png'
    with store.transaction() as db:
        db.execute('DELETE FROM addressed_uploads_v1 WHERE artifact_id=?', (image_id,))
    retry = client.post(url, headers=headers, json=body)
    assert retry.status_code == 200
    assert retry.json() == accepted.json()
    assert client.post(url, headers=headers, json={**body, 'text': 'Changed'}).status_code == 409
    assert client.post(url, headers=headers, json={**body, 'submission_id': 'sub-new-1'}).status_code == 404
    assert len(backend.submitted) == 2
    store.close()
