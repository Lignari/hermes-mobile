"""Tests for private Tailscale HTTPS OTA self-update endpoints, store, guard, and publisher."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.app_updates import (
    EXPECTED_PACKAGE_ID,
    AppUpdateStore,
)
from hermes_mobile_bridge.desktop_app import install_full_scope_guard
from hermes_mobile_bridge.store import Store

def _make_binary_manifest(package_id: str = EXPECTED_PACKAGE_ID, version_code: int = 26) -> bytes:
    """Build a minimal valid Android binary AXML AndroidManifest.xml with package and android:versionCode."""
    import struct

    strings = ['manifest', 'package', package_id, 'versionCode']
    encoded_entries: list[bytes] = []
    offsets: list[int] = []
    cur = 0
    for s in strings:
        raw = s.encode('utf-8')
        entry = bytes([len(s), len(raw)]) + raw + b'\x00'
        offsets.append(cur)
        encoded_entries.append(entry)
        cur += len(entry)
    blob = b''.join(encoded_entries)
    while len(blob) % 4:
        blob += b'\x00'
    sp_hdr_size = 28
    strings_start = sp_hdr_size + 4 * len(strings)
    sp_chunk_size = strings_start + len(blob)
    sp_chunk = (
        struct.pack('<HHIIIIIII', 0x0001, sp_hdr_size, sp_chunk_size, len(strings), 0, 0x100, strings_start, 0, 0)[:28]
    )
    sp_chunk = (
        struct.pack('<HHI', 0x0001, sp_hdr_size, sp_chunk_size)
        + struct.pack('<IIIII', len(strings), 0, 0x100, strings_start, 0)
        + b''.join(struct.pack('<I', o) for o in offsets)
        + blob
    )
    # Resource map: index 3 ('versionCode') -> 0x0101021B
    res_ids = [0, 0, 0, 0x0101021B]
    rm_chunk = struct.pack('<HHI', 0x0180, 8, 8 + 4 * len(res_ids)) + b''.join(struct.pack('<I', r) for r in res_ids)
    # START_ELEMENT 'manifest' with 2 attributes: package (ns=-1, TYPE_STRING) and versionCode (ns=-1, TYPE_INT_DEC)
    attr_pkg = struct.pack('<iiiHBBI', -1, 1, 2, 8, 0, 0x03, 2)
    attr_vc = struct.pack('<iiiHBBI', -1, 3, -1, 8, 0, 0x10, int(version_code))
    se_body = struct.pack('<iiHHHHHH', -1, 0, 20, 20, 2, 0, 0, 0) + attr_pkg + attr_vc
    se_hdr = struct.pack('<HHIII', 0x0102, 16, 16 + len(se_body), 1, 0xFFFFFFFF)
    se_chunk = se_hdr + se_body
    ee_chunk = struct.pack('<HHIIIii', 0x0103, 16, 24, 1, 0xFFFFFFFF, -1, 0)
    body = sp_chunk + rm_chunk + se_chunk + ee_chunk
    return struct.pack('<HHI', 0x0003, 8, 8 + len(body)) + body


def _make_key_and_cert(cert_label: bytes = b'HERMES_SYNTHETIC_DER_CERT_V2', *, key_type: str = 'ecdsa'):
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.x509.oid import NameOID

    if key_type == 'rsa':
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    else:
        key = ec.generate_private_key(ec.SECP256R1())
    label_text = cert_label.decode('ascii', errors='replace')[:48]
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label_text)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    cert_der = cert.public_bytes(serialization.Encoding.DER)
    spki_der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return key, cert_der, spki_der


def _make_signed_apk(
    cert_label: bytes = b'HERMES_SYNTHETIC_DER_CERT_V2',
    *,
    package_id: str = EXPECTED_PACKAGE_ID,
    version_code: int = 26,
    scheme: str = 'v2',
    key_type: str = 'ecdsa',
    key_bundle=None,
    inject_v31: bool = False,
    v3_sd_sdk_mismatch: bool = False,
    return_sig_offset: bool = False,
) -> tuple[bytes, str] | tuple[bytes, str, int]:
    import io
    import struct
    import zipfile
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding

    key, cert_der, spki_der = key_bundle if key_bundle is not None else _make_key_and_cert(cert_label, key_type=key_type)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('AndroidManifest.xml', _make_binary_manifest(package_id, version_code))
        zf.writestr('payload.bin', b'hermes-mobile-apk-payload-' * 64)
    raw = buf.getvalue()
    eocd_pos = raw.rfind(b'PK\x05\x06')
    cd_offset = struct.unpack_from('<I', raw, eocd_pos + 16)[0]

    # Compute real APK Signature Scheme v2/v3 chunked SHA-256 content digest (sections 1, 3, 4)
    sec1 = raw[:cd_offset]
    sec3 = raw[cd_offset:eocd_pos]
    sec4 = raw[eocd_pos:eocd_pos + 16] + struct.pack('<I', cd_offset) + raw[eocd_pos + 20:]
    chunk_digests: list[bytes] = []
    for section in (sec1, sec3, sec4):
        for start in range(0, len(section), 1024 * 1024):
            chunk = section[start:start + 1024 * 1024]
            h = hashlib.sha256()
            h.update(b'\xa5')
            h.update(struct.pack('<I', len(chunk)))
            h.update(chunk)
            chunk_digests.append(h.digest())
    top_h = hashlib.sha256()
    top_h.update(b'\x5a')
    top_h.update(struct.pack('<I', len(chunk_digests)))
    for d in chunk_digests:
        top_h.update(d)
    content_digest = top_h.digest()

    alg_id = 0x0103 if key_type == 'rsa' else 0x0201
    digest_item = struct.pack('<I', alg_id) + struct.pack('<I', len(content_digest)) + content_digest
    digest_entry = struct.pack('<I', len(digest_item)) + digest_item
    digests_block = struct.pack('<I', len(digest_entry)) + digest_entry
    cert_entry = struct.pack('<I', len(cert_der)) + cert_der
    certs_block = struct.pack('<I', len(cert_entry)) + cert_entry
    attrs_block = struct.pack('<I', 0)
    if scheme == 'v3':
        sd_min, sd_max = (28, 30) if v3_sd_sdk_mismatch else (28, 0x7FFFFFFF)
        signed_data = digests_block + certs_block + struct.pack('<II', sd_min, sd_max) + attrs_block
    else:
        signed_data = digests_block + certs_block + attrs_block
    if key_type == 'rsa':
        sig_bytes = key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    else:
        sig_bytes = key.sign(signed_data, ec.ECDSA(hashes.SHA256()))
    sig_item = struct.pack('<I', alg_id) + struct.pack('<I', len(sig_bytes)) + sig_bytes
    sig_entry = struct.pack('<I', len(sig_item)) + sig_item
    sigs_block = struct.pack('<I', len(sig_entry)) + sig_entry
    sdk_outer = struct.pack('<II', 28, 0x7FFFFFFF) if scheme == 'v3' else b''
    signer_prefix = struct.pack('<I', len(signed_data)) + signed_data + sdk_outer
    signer = signer_prefix + sigs_block + struct.pack('<I', len(spki_der)) + spki_der
    signers = struct.pack('<I', len(signer)) + signer
    scheme_id = 0xF05368C0 if scheme == 'v3' else 0x7109871A
    scheme_val = struct.pack('<I', len(signers)) + signers
    pair_body = struct.pack('<I', scheme_id) + scheme_val
    pairs = struct.pack('<Q', len(pair_body)) + pair_body
    if inject_v31:
        v31_body = struct.pack('<I', 0x1B93AD61) + scheme_val
        pairs += struct.pack('<Q', len(v31_body)) + v31_body
    block_size = len(pairs) + 8 + 16
    sig_block = struct.pack('<Q', block_size) + pairs + struct.pack('<Q', block_size) + b'APK Sig Block 42'
    patched_eocd = raw[eocd_pos:eocd_pos + 16] + struct.pack('<I', cd_offset + len(sig_block)) + raw[eocd_pos + 20:]
    apk_bytes = raw[:cd_offset] + sig_block + raw[cd_offset:eocd_pos] + patched_eocd
    cert_sha = hashlib.sha256(cert_der).hexdigest()
    if return_sig_offset:
        # Exact offset of the first byte of raw signature bytes inside apk_bytes
        sig_offset = cd_offset + 8 + 8 + 4 + 4 + 4 + 4 + len(signer_prefix) + 4 + 4 + 8
        return apk_bytes, cert_sha, sig_offset
    return apk_bytes, cert_sha


FAKE_APK_BYTES, EXPECTED_SIGNER_SHA256 = _make_signed_apk()


@pytest.fixture(autouse=True)
def _set_test_ota_signer(monkeypatch):
    monkeypatch.setenv('HERMES_OTA_SIGNER_SHA256', EXPECTED_SIGNER_SHA256)


class StubOtaBackend:
    def __init__(self):
        self._expected_runtime = 'rt-ota'
        self.generation = 1
        self.local_profiles_available = False
        self.local_profiles_write_available = False
        self.local_profiles_pc = 'a' * 64

    async def capabilities(self):
        return {'connected': False}


def _make_paired_client(tmp_path: Path, ota_dir: Path, *, with_full_scope_guard: bool = False):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    invite = store.invite()
    device_id = store.request_pairing(invite, 'Phone-1')
    store.approve_pairing(device_id)
    issued = store.poll_pairing(device_id, invite)
    headers = {'Authorization': f"Bearer {issued['access_token']}"}
    backend = StubOtaBackend()
    app = create_app(store, backend, tmp_path / 'artifacts', ota_dir=ota_dir)
    if with_full_scope_guard:
        state = {'mobile_ready': False, 'generation': 0, 'missing': ['mobile_history_available']}
        install_full_scope_guard(app, store, backend, state)
    return store, app, headers, device_id


def _write_valid_ota(ota_dir: Path, *, version_code: int = 26, version_name: str = '0.2.24',
                     data: bytes = FAKE_APK_BYTES, notes: str = 'OTA test release') -> dict:
    ota_dir.mkdir(parents=True, exist_ok=True)
    apk_name = f'Hermes-Mobile-{version_name}.apk'
    (ota_dir / apk_name).write_bytes(data)
    manifest = {
        'schema_version': 1,
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': version_code,
        'version_name': version_name,
        'apk_filename': apk_name,
        'apk_sha256': hashlib.sha256(data).hexdigest(),
        'apk_size': len(data),
        'signer_sha256': EXPECTED_SIGNER_SHA256,
        'release_notes': notes,
        'published_at': '2026-12-03T13:50:00Z',
    }
    (ota_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


def test_app_update_missing_manifest_and_valid_download(tmp_path: Path, monkeypatch):
    from hermes_mobile_bridge import app_updates as _au

    monkeypatch.setattr(_au, 'DEFAULT_GITHUB_UPDATES_REPO', '')
    monkeypatch.delenv('HERMES_GITHUB_UPDATES_REPO', raising=False)
    async def run():
        ota_dir = tmp_path / 'ota'
        store, app, headers, _ = _make_paired_client(tmp_path, ota_dir)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='https://localhost',
            ) as client:
                # 1. Missing directory -> available=False with explicit NO_SOURCE_CONFIGURED reason, /apk -> 404
                r = await client.get('/mobile/v1/app-update/latest', headers=headers)
                assert r.status_code == 200
                assert r.json() == {
                    'available': False,
                    'package_id': EXPECTED_PACKAGE_ID,
                    'reason': 'NO_SOURCE_CONFIGURED',
                }
                assert r.headers.get('cache-control') == 'no-store'

                r_apk_missing = await client.get('/mobile/v1/app-update/apk', headers=headers)
                assert r_apk_missing.status_code == 404

                # 2. Unauthenticated rejected with 401
                r_unauth = await client.get('/mobile/v1/app-update/latest')
                assert r_unauth.status_code == 401
                r_unauth_apk = await client.get('/mobile/v1/app-update/apk')
                assert r_unauth_apk.status_code == 401

                # 3. Publish valid release hot (no restart) -> /latest + /apk + Range 206
                manifest = _write_valid_ota(ota_dir)
                r2 = await client.get('/mobile/v1/app-update/latest', headers=headers)
                assert r2.status_code == 200
                body = r2.json()
                assert body['available'] is True
                assert body['version_code'] == 26
                assert body['version_name'] == '0.2.24'
                assert body['apk_sha256'] == manifest['apk_sha256']
                assert body['signer_sha256'] == EXPECTED_SIGNER_SHA256
                assert r2.headers.get('cache-control') == 'no-store'

                r_dl = await client.get(
                    f"/mobile/v1/app-update/apk?sha256={manifest['apk_sha256']}",
                    headers=headers,
                )
                assert r_dl.status_code == 200
                assert r_dl.content == FAKE_APK_BYTES
                assert r_dl.headers.get('content-type') == 'application/vnd.android.package-archive'
                assert r_dl.headers.get('x-content-sha256') == manifest['apk_sha256']
                assert r_dl.headers.get('cache-control') == 'no-store'

                # Range download (206)
                r_range = await client.get(
                    f"/mobile/v1/app-update/apk?sha256={manifest['apk_sha256']}",
                    headers={**headers, 'Range': 'bytes=0-15'},
                )
                assert r_range.status_code == 206
                assert r_range.content == FAKE_APK_BYTES[:16]

                # 4. Mismatched ?sha256= -> 409 UPDATE_VERSION_CHANGED
                r_mismatch = await client.get(
                    '/mobile/v1/app-update/apk?sha256=' + ('0' * 64),
                    headers=headers,
                )
                assert r_mismatch.status_code == 409
                assert r_mismatch.json()['detail']['code'] == 'UPDATE_VERSION_CHANGED'
        finally:
            store.close()

    asyncio.run(run())


def test_app_update_fails_closed_on_tampering_and_invalid_manifest(tmp_path: Path):
    ota_dir = tmp_path / 'ota'
    manifest = _write_valid_ota(ota_dir)
    store_obj = AppUpdateStore(ota_dir)
    assert store_obj.latest()['available'] is True

    # Tamper APK bytes after manifest write
    (ota_dir / manifest['apk_filename']).write_bytes(b'PK\x03\x04' + b'TAMPERED' * 10)
    tampered = store_obj.latest()
    assert tampered['available'] is False
    assert tampered['error'] == 'INVALID_RELEASE'

    # Foreign package_id
    bad_pkg = {**manifest, 'package_id': 'com.evil.fake'}
    (ota_dir / manifest['apk_filename']).write_bytes(FAKE_APK_BYTES)
    (ota_dir / 'manifest.json').write_text(json.dumps(bad_pkg), encoding='utf-8')
    assert store_obj.latest()['error'] == 'INVALID_RELEASE'

    # Mismatched signer_sha256
    bad_signer = {**manifest, 'signer_sha256': 'f' * 64}
    (ota_dir / 'manifest.json').write_text(json.dumps(bad_signer), encoding='utf-8')
    assert store_obj.latest()['error'] == 'INVALID_RELEASE'

    # Path traversal apk_filename
    bad_name = {**manifest, 'apk_filename': '../escape.apk'}
    (ota_dir / 'manifest.json').write_text(json.dumps(bad_name), encoding='utf-8')
    assert store_obj.latest()['error'] == 'INVALID_RELEASE'


def test_app_update_allowed_by_full_scope_guard_when_mobile_not_ready(tmp_path: Path):
    async def run():
        ota_dir = tmp_path / 'ota'
        manifest = _write_valid_ota(ota_dir)
        store, app, headers, device_id = _make_paired_client(tmp_path, ota_dir, with_full_scope_guard=True)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='https://localhost',
            ) as client:
                r = await client.get('/mobile/v1/app-update/latest', headers=headers)
                assert r.status_code == 200
                assert r.json()['available'] is True

                r_apk = await client.get(
                    f"/mobile/v1/app-update/apk?sha256={manifest['apk_sha256']}",
                    headers=headers,
                )
                assert r_apk.status_code == 200
                assert r_apk.content == FAKE_APK_BYTES

                # Unauthenticated still 401
                r_no_auth = await client.get('/mobile/v1/app-update/latest')
                assert r_no_auth.status_code == 401

                # Revoked device gets 401
                store.revoke(device_id)
                r_revoked = await client.get('/mobile/v1/app-update/latest', headers=headers)
                assert r_revoked.status_code == 401
        finally:
            store.close()

    asyncio.run(run())


def test_publish_ota_release_write_and_cleanup(tmp_path: Path):
    script = Path(__file__).resolve().parents[2] / 'tools' / 'publish_ota_release.py'
    spec = importlib.util.spec_from_file_location('publish_ota_release', script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    ota_dir = tmp_path / 'ota'
    ota_dir.mkdir()
    stale = ota_dir / 'Hermes-Mobile-0.2.20.apk'
    stale.write_bytes(b'old-apk')
    unrelated = ota_dir / 'Keep-Unrelated.apk'
    unrelated.write_bytes(b'keep-me')
    (ota_dir / 'manifest.json').write_text(
        json.dumps({
            'schema_version': 1,
            'package_id': EXPECTED_PACKAGE_ID,
            'version_code': 20,
            'version_name': '0.2.20',
            'apk_filename': 'Hermes-Mobile-0.2.20.apk',
            'apk_sha256': hashlib.sha256(b'old-apk').hexdigest(),
            'apk_size': len(b'old-apk'),
            'signer_sha256': EXPECTED_SIGNER_SHA256,
        }),
        encoding='utf-8',
    )

    src_apk = tmp_path / 'built.apk'
    src_apk.write_bytes(FAKE_APK_BYTES)
    meta = {
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 26,
        'version_name': '0.2.24',
        'apk_size': len(FAKE_APK_BYTES),
        'apk_sha256': hashlib.sha256(FAKE_APK_BYTES).hexdigest(),
        'signer_sha256': EXPECTED_SIGNER_SHA256,
    }
    manifest_path = mod.write_release(src_apk, meta, ota_dir=ota_dir, notes='Test OTA')
    assert manifest_path.is_file()
    assert not stale.exists()
    assert unrelated.exists()
    expected_managed = f"Hermes-Mobile-0.2.24-vc26-{meta['apk_sha256'][:12]}.apk"
    assert (ota_dir / expected_managed).read_bytes() == FAKE_APK_BYTES
    latest = AppUpdateStore(ota_dir).latest()
    assert latest['available'] is True
    assert latest['release_notes'] == 'Test OTA'


def test_resolve_expected_package_id_scoped_to_ota_parent_and_env(tmp_path: Path, monkeypatch):
    from hermes_mobile_bridge.app_updates import resolve_expected_package_id

    monkeypatch.delenv('HERMES_OTA_PACKAGE_ID', raising=False)
    ota_dir = tmp_path / 'ota'
    ota_dir.mkdir()
    assert resolve_expected_package_id(ota_dir) == EXPECTED_PACKAGE_ID

    pkg_file = tmp_path / 'ota-package-id'
    pkg_file.write_text('org.hermesmobile.app.preview\n', encoding='utf-8')
    assert resolve_expected_package_id(ota_dir) == 'org.hermesmobile.app.preview'
    assert AppUpdateStore(ota_dir).expected_package_id == 'org.hermesmobile.app.preview'

    # Invalid package name or oversized file falls back to EXPECTED_PACKAGE_ID
    pkg_file.write_text('not a valid package!', encoding='utf-8')
    assert resolve_expected_package_id(ota_dir) == EXPECTED_PACKAGE_ID
    pkg_file.write_text('a.' * 200, encoding='utf-8')
    assert resolve_expected_package_id(ota_dir) == EXPECTED_PACKAGE_ID

    # Env override takes precedence when valid
    pkg_file.write_text('org.hermesmobile.app.preview\n', encoding='utf-8')
    monkeypatch.setenv('HERMES_OTA_PACKAGE_ID', 'org.hermesmobile.custom')
    assert resolve_expected_package_id(ota_dir) == 'org.hermesmobile.custom'


def test_resolve_expected_package_id_handles_empty_and_invalid_env_safely(tmp_path: Path, monkeypatch):
    from hermes_mobile_bridge.app_updates import DEFAULT_PACKAGE_ID, resolve_expected_package_id

    assert DEFAULT_PACKAGE_ID == EXPECTED_PACKAGE_ID == 'org.hermesmobile.app'
    ota_dir = tmp_path / 'ota'
    _write_valid_ota(ota_dir)

    # Empty or whitespace env falls back cleanly to ota-package-id or DEFAULT_PACKAGE_ID
    monkeypatch.setenv('HERMES_OTA_PACKAGE_ID', '   ')
    assert resolve_expected_package_id(ota_dir) == DEFAULT_PACKAGE_ID
    assert AppUpdateStore(ota_dir).latest()['available'] is True

    # Non-empty invalid env fails closed instead of leaking invalid value or switching package
    monkeypatch.setenv('HERMES_OTA_PACKAGE_ID', 'not a valid package!')
    assert resolve_expected_package_id(ota_dir) == ''
    bad_store = AppUpdateStore(ota_dir)
    assert bad_store.expected_package_id == ''
    bad_latest = bad_store.latest()
    assert bad_latest['available'] is False
    assert bad_latest['error'] == 'INVALID_RELEASE'

    script = Path(__file__).resolve().parents[2] / 'tools' / 'publish_ota_release.py'
    spec = importlib.util.spec_from_file_location('publish_ota_release_invalid_pkg', script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(ValueError, match='Invalid expected OTA package_id'):
        mod.verify_and_extract(tmp_path / 'missing.apk', ota_dir=ota_dir)


def test_github_releases_manifest_discovery_lazy_download_and_security_guards(tmp_path: Path):
    gh_key_bundle = _make_key_and_cert(b'HERMES_GH_RELEASE_CERT_V2')
    apk_bytes, signer_sha = _make_signed_apk(
        b'HERMES_GH_RELEASE_CERT_V2',
        version_code=100,
        key_bundle=gh_key_bundle,
    )
    apk_name = 'Hermes-Mobile-1.0.0-vc100.apk'
    apk_sha = hashlib.sha256(apk_bytes).hexdigest()
    manifest = {
        'schema_version': 1,
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 100,
        'version_name': '1.0.0',
        'apk_filename': apk_name,
        'apk_sha256': apk_sha,
        'apk_size': len(apk_bytes),
        'signer_sha256': signer_sha,
        'release_notes': 'Public GitHub release 1.0.0',
        'published_at': '2026-12-09T20:00:00Z',
    }
    api_url = 'https://api.github.com/repos/owner/hermes-mobile/releases/latest'
    man_url = 'https://github.com/owner/hermes-mobile/releases/download/v1.0.0/manifest.json'
    apk_url = f'https://github.com/owner/hermes-mobile/releases/download/v1.0.0/{apk_name}'
    release_json = {
        'tag_name': 'v1.0.0',
        'assets': [
            {'name': 'manifest.json', 'browser_download_url': man_url, 'size': len(json.dumps(manifest).encode())},
            {'name': apk_name, 'browser_download_url': apk_url, 'size': len(apk_bytes)},
        ],
    }

    calls: list[str] = []

    def fake_fetch(url: str, max_bytes: int) -> bytes:
        calls.append(url)
        if url == api_url:
            return json.dumps(release_json).encode('utf-8')
        if url == man_url:
            return json.dumps(manifest).encode('utf-8')
        if url == apk_url:
            return apk_bytes
        raise AssertionError(f'Unexpected URL: {url}')

    # 1. Manifest discovery is lazy: latest() checks ONLY release JSON + manifest.json (no APK download yet)
    ota_dir = tmp_path / 'ota_gh'
    store = AppUpdateStore(
        ota_dir,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        check_github_updates=True,
        github_fetcher=fake_fetch,
    )
    meta = store.latest()
    assert meta['available'] is True
    assert meta['version_code'] == 100
    assert meta['version_name'] == '1.0.0'
    assert calls == [api_url, man_url]
    assert not (ota_dir / apk_name).exists()

    # 2. Explicit read_apk() downloads, verifies SHA-256 + v2/v3 signer, and stages locally
    got_meta, got_bytes = store.read_apk(apk_sha)
    assert got_meta['version_code'] == 100
    assert got_bytes == apk_bytes
    assert calls == [api_url, man_url, apk_url]
    staged_name = f'Hermes-Mobile-1.0.0-vc100-{apk_sha[:12]}.apk'
    assert (ota_dir / staged_name).is_file()
    assert (ota_dir / 'manifest.json').is_file()

    # 3. Subsequent read_apk() serves from local staged file without touching GitHub again
    calls.clear()
    got_meta2, got_bytes2 = store.read_apk(apk_sha)
    assert got_bytes2 == apk_bytes
    assert calls == []

    # 4. Tampered APK (different signer cert) is hard-rejected and NEVER staged to disk
    evil_apk, _evil_signer = _make_signed_apk(b'EVIL_CERT_FORGERY', version_code=100)
    evil_manifest = {
        **manifest,
        'apk_sha256': hashlib.sha256(evil_apk).hexdigest(),
        'apk_size': len(evil_apk),
    }
    evil_release = {
        'assets': [
            {'name': 'manifest.json', 'browser_download_url': man_url},
            {'name': apk_name, 'browser_download_url': apk_url, 'size': len(evil_apk)},
        ],
    }
    ota_evil = tmp_path / 'ota_evil'
    evil_store = AppUpdateStore(
        ota_evil,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        github_fetcher=lambda u, _m: (
            json.dumps(evil_release).encode() if u == api_url else (
                json.dumps(evil_manifest).encode() if u == man_url else evil_apk
            )
        ),
    )
    assert evil_store.latest()['available'] is True
    with pytest.raises(ValueError, match='UPDATE_INTEGRITY_FAILED'):
        evil_store.read_apk(evil_manifest['apk_sha256'])
    assert not (ota_evil / apk_name).exists()

    # 5. Disallowed external asset host is rejected
    bad_host_release = {
        'assets': [
            {'name': 'manifest.json', 'browser_download_url': man_url},
            {'name': apk_name, 'browser_download_url': 'https://evil.example.com/Hermes-Mobile-1.0.0.apk', 'size': len(apk_bytes)},
        ],
    }
    bad_host_store = AppUpdateStore(
        tmp_path / 'ota_bad_host',
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        github_fetcher=lambda u, _m: json.dumps(bad_host_release).encode() if u == api_url else json.dumps(manifest).encode(),
    )
    assert bad_host_store.latest()['available'] is False

    # 6. Newer local release always takes precedence over older GitHub release
    ota_local_newer = tmp_path / 'ota_local_newer'
    local_apk, _ = _make_signed_apk(
        b'HERMES_GH_RELEASE_CERT_V2',
        version_code=110,
        key_bundle=gh_key_bundle,
    )
    ota_local_newer.mkdir()
    (ota_local_newer / 'Hermes-Mobile-1.1.0-vc110.apk').write_bytes(local_apk)
    (ota_local_newer / 'manifest.json').write_text(json.dumps({
        **manifest,
        'version_code': 110,
        'version_name': '1.1.0',
        'apk_filename': 'Hermes-Mobile-1.1.0-vc110.apk',
        'apk_sha256': hashlib.sha256(local_apk).hexdigest(),
        'apk_size': len(local_apk),
    }), encoding='utf-8')
    prefer_local = AppUpdateStore(
        ota_local_newer,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        github_fetcher=fake_fetch,
    )
    assert prefer_local.latest()['version_code'] == 110

    # 6b. Local APK bound by expected_sha256 still serves even if GitHub advertises a newer release (Astra R5-07)
    ota_local_older = tmp_path / 'ota_local_older'
    older_apk, _ = _make_signed_apk(
        b'HERMES_GH_RELEASE_CERT_V2',
        version_code=90,
        key_bundle=gh_key_bundle,
    )
    older_sha = hashlib.sha256(older_apk).hexdigest()
    ota_local_older.mkdir()
    (ota_local_older / 'Hermes-Mobile-0.9.0-vc90.apk').write_bytes(older_apk)
    (ota_local_older / 'manifest.json').write_text(json.dumps({
        **manifest,
        'version_code': 90,
        'version_name': '0.9.0',
        'apk_filename': 'Hermes-Mobile-0.9.0-vc90.apk',
        'apk_sha256': older_sha,
        'apk_size': len(older_apk),
    }), encoding='utf-8')
    local_bound_store = AppUpdateStore(
        ota_local_older,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        github_fetcher=fake_fetch,
    )
    assert local_bound_store.latest()['version_code'] == 100
    got_bound_meta, got_bound_bytes = local_bound_store.read_apk(older_sha)
    assert got_bound_meta['version_code'] == 90
    assert got_bound_bytes == older_apk

    # 7. check_github_updates=False makes zero GitHub calls
    disabled_calls: list[str] = []
    disabled_store = AppUpdateStore(
        tmp_path / 'ota_disabled',
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        github_repo='owner/hermes-mobile',
        check_github_updates=False,
        github_fetcher=lambda u, _m: disabled_calls.append(u) or b'',
    )
    assert disabled_store.latest()['available'] is False
    assert disabled_calls == []


def test_apk_v2_crypto_rejects_forged_signature_tampered_payload_and_comment_eocd():
    import struct
    from hermes_mobile_bridge.app_updates import (
        _find_unique_eocd,
        extract_apk_manifest_metadata,
        extract_apk_v2_v3_signer_sha256,
    )

    apk_bytes, expected_sha, sig_offset = _make_signed_apk(
        b'HERMES_CRYPTO_VERIFY_TEST',
        version_code=67,
        return_sig_offset=True,
    )
    assert extract_apk_v2_v3_signer_sha256(apk_bytes) == {expected_sha}
    assert extract_apk_manifest_metadata(apk_bytes) == (EXPECTED_PACKAGE_ID, 67)

    # 1. Tampering 1 byte in section 1 (ZIP entry payload) invalidates Merkle digest
    tampered_payload = bytearray(apk_bytes)
    idx = tampered_payload.find(b'hermes-mobile-apk-payload-')
    assert idx > 0
    tampered_payload[idx] ^= 0xFF
    assert not extract_apk_v2_v3_signer_sha256(bytes(tampered_payload))

    # 2. Corrupting 1 byte inside the actual ECDSA signature bytes (NOT SPKI) invalidates crypto verification
    tampered_sig = bytearray(apk_bytes)
    tampered_sig[sig_offset + 5] ^= 0x01
    assert not extract_apk_v2_v3_signer_sha256(bytes(tampered_sig))

    # 3. Two genuinely qualifying EOCD candidates (outer valid comment_len + inner contiguous EOCD) are rejected
    orig_eocd_pos = apk_bytes.rfind(b'PK\x05\x06')
    second_eocd_pos = len(apk_bytes)
    fake_cd_size = second_eocd_pos - 32
    second_eocd = b'PK\x05\x06' + struct.pack('<HHHHIIH', 0, 0, 1, 1, fake_cd_size, 32, 0)
    patched_outer = bytearray(apk_bytes)
    struct.pack_into('<H', patched_outer, orig_eocd_pos + 20, len(second_eocd))
    ambiguous_eocd = bytes(patched_outer) + second_eocd
    assert _find_unique_eocd(ambiguous_eocd) is None
    assert not extract_apk_v2_v3_signer_sha256(ambiguous_eocd)

    # 4. Valid v3 + RSA-PKCS1v15 signing passes
    v3_rsa_apk, v3_rsa_sha = _make_signed_apk(b'HERMES_V3_RSA', scheme='v3', key_type='rsa', version_code=67)
    assert extract_apk_v2_v3_signer_sha256(v3_rsa_apk) == {v3_rsa_sha}

    # 5. Injected v3.1 (0x1b93ad61) block is rejected fail-closed (Neon R5-01)
    v31_apk, _ = _make_signed_apk(b'HERMES_V31_INJECT', scheme='v2', inject_v31=True)
    assert not extract_apk_v2_v3_signer_sha256(v31_apk)

    # 6. v3 outer vs signed_data SDK range mismatch is rejected (Astra R5-03)
    bad_v3_apk, _ = _make_signed_apk(b'HERMES_V3_MISMATCH', scheme='v3', v3_sd_sdk_mismatch=True)
    assert not extract_apk_v2_v3_signer_sha256(bad_v3_apk)

    # 7. Binary AndroidManifest.xml with foreign package_id or versionCode fails AppUpdateStore verification
    foreign_apk, foreign_signer = _make_signed_apk(b'HERMES_FOREIGN_PKG', package_id='com.evil.other', version_code=999)
    assert extract_apk_manifest_metadata(foreign_apk) == ('com.evil.other', 999)


def test_app_update_store_rejects_mismatched_manifest_malformed_axml_and_bad_v3(tmp_path: Path):
    import io
    import struct
    import zipfile
    from hermes_mobile_bridge.app_updates import (
        extract_apk_manifest_metadata,
        extract_apk_v2_v3_signer_sha256,
    )

    kb = _make_key_and_cert(b'HERMES_R6_STORE_BOUNDARY')
    # 1. Store-level rejection of signed APK with foreign package_id
    foreign_apk, signer_sha = _make_signed_apk(package_id='com.evil.other', version_code=70, key_bundle=kb)
    d1 = tmp_path / 'foreign_pkg'
    d1.mkdir()
    (d1 / 'app.apk').write_bytes(foreign_apk)
    (d1 / 'manifest.json').write_text(json.dumps({
        'schema_version': 1,
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 70,
        'version_name': '0.5.0',
        'apk_filename': 'app.apk',
        'apk_sha256': hashlib.sha256(foreign_apk).hexdigest(),
        'apk_size': len(foreign_apk),
        'signer_sha256': signer_sha,
    }), encoding='utf-8')
    st1 = AppUpdateStore(d1, expected_package_id=EXPECTED_PACKAGE_ID, expected_signer_sha256=signer_sha)
    assert st1.latest()['available'] is False
    assert st1.latest()['error'] == 'INVALID_RELEASE'

    # 2. Store-level rejection of signed APK with mismatched versionCode
    wrong_vc_apk, _ = _make_signed_apk(package_id=EXPECTED_PACKAGE_ID, version_code=71, key_bundle=kb)
    d2 = tmp_path / 'wrong_vc'
    d2.mkdir()
    (d2 / 'app.apk').write_bytes(wrong_vc_apk)
    (d2 / 'manifest.json').write_text(json.dumps({
        'schema_version': 1,
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 70,
        'version_name': '0.5.0',
        'apk_filename': 'app.apk',
        'apk_sha256': hashlib.sha256(wrong_vc_apk).hexdigest(),
        'apk_size': len(wrong_vc_apk),
        'signer_sha256': signer_sha,
    }), encoding='utf-8')
    st2 = AppUpdateStore(d2, expected_package_id=EXPECTED_PACKAGE_ID, expected_signer_sha256=signer_sha)
    assert st2.latest()['available'] is False
    assert st2.latest()['error'] == 'INVALID_RELEASE'

    # 3. Malformed AXML with c_hdr > c_size returns None cleanly (no uncaught struct.error)
    bad_chunk = struct.pack('<HHI', 0x0180, 16, 12) + b'\x00' * 4
    bad_axml = struct.pack('<HHI', 0x0003, 8, 8 + len(bad_chunk)) + bad_chunk
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w') as zf:
        zf.writestr('AndroidManifest.xml', bad_axml)
    assert extract_apk_manifest_metadata(zbuf.getvalue()) is None

    # 4. v3 signer with min_sdk > 31 (does not cover API 31) is rejected
    # Construct v3 with outer & signed_data min_sdk=33, max_sdk=0x7FFFFFFF
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    key, cert_der, spki_der = kb
    z2 = io.BytesIO()
    with zipfile.ZipFile(z2, 'w') as zf:
        zf.writestr('AndroidManifest.xml', _make_binary_manifest(EXPECTED_PACKAGE_ID, 72))
    raw = z2.getvalue()
    eocd_pos = raw.rfind(b'PK\x05\x06')
    cd_offset = struct.unpack_from('<I', raw, eocd_pos + 16)[0]
    from hermes_mobile_bridge.app_updates import _apk_v2_chunked_digest
    digest = _apk_v2_chunked_digest(raw, cd_offset, cd_offset, eocd_pos, 'sha256')
    d_item = struct.pack('<II', 0x0201, len(digest)) + digest
    d_entry = struct.pack('<I', len(d_item)) + d_item
    digests_block = struct.pack('<I', len(d_entry)) + d_entry
    c_entry = struct.pack('<I', len(cert_der)) + cert_der
    certs_block = struct.pack('<I', len(c_entry)) + c_entry
    # Test both bad min_sdk=33 AND valid min_sdk=28 with 4-byte apksigner trailer
    for min_sdk, trailer, expect_ok in ((33, b'', False), (28, b'\x00\x00\x00\x00', True)):
        sd = digests_block + certs_block + struct.pack('<ii', min_sdk, 0x7FFFFFFF) + struct.pack('<I', 0) + trailer
        sig_bytes = key.sign(sd, ec.ECDSA(hashes.SHA256()))
        s_item = struct.pack('<II', 0x0201, len(sig_bytes)) + sig_bytes
        s_entry = struct.pack('<I', len(s_item)) + s_item
        sigs_block = struct.pack('<I', len(s_entry)) + s_entry
        signer = struct.pack('<I', len(sd)) + sd + struct.pack('<ii', min_sdk, 0x7FFFFFFF) + sigs_block + struct.pack('<I', len(spki_der)) + spki_der
        signers = struct.pack('<I', len(signer)) + signer
        pair_body = struct.pack('<I', 0xF05368C0) + struct.pack('<I', len(signers)) + signers
        pairs = struct.pack('<Q', len(pair_body)) + pair_body
        block_size = len(pairs) + 24
        sig_block = struct.pack('<Q', block_size) + pairs + struct.pack('<Q', block_size) + b'APK Sig Block 42'
        patched_eocd = raw[eocd_pos:eocd_pos + 16] + struct.pack('<I', cd_offset + len(sig_block)) + raw[eocd_pos + 20:]
        cand = raw[:cd_offset] + sig_block + raw[cd_offset:eocd_pos] + patched_eocd
        got = extract_apk_v2_v3_signer_sha256(cand)
        if expect_ok:
            assert got == {signer_sha}
        else:
            assert not got


def test_real_apksigner_v3_fixture_and_r7_hardening(tmp_path: Path):
    """Exercise independent Android SDK apksigner 36.1.0 fixture + r7 v3/AXML/staging guards."""
    import base64
    import io
    import struct
    import zipfile
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from hermes_mobile_bridge.app_updates import (
        _apk_v2_chunked_digest,
        extract_apk_manifest_metadata,
        extract_apk_v2_v3_signer_sha256,
        managed_apk_filename,
    )

    # 1. Independent Android SDK build-tools 36.1.0 apksigner fixture
    fixture_path = Path(__file__).resolve().parent / 'fixtures' / 'apksigner_v3_minimal.json'
    fixture = json.loads(fixture_path.read_text(encoding='utf-8'))
    apk_bytes = base64.b64decode(fixture['apk_base64'])
    assert hashlib.sha256(apk_bytes).hexdigest() == fixture['apk_sha256']
    assert extract_apk_v2_v3_signer_sha256(apk_bytes) == {fixture['signer_sha256']}
    assert extract_apk_manifest_metadata(apk_bytes) == (fixture['package_id'], fixture['version_code'])

    ota_real = tmp_path / 'ota_real'
    ota_real.mkdir()
    apk_name = managed_apk_filename(fixture['version_name'], fixture['version_code'], fixture['apk_sha256'])
    (ota_real / apk_name).write_bytes(apk_bytes)
    (ota_real / 'manifest.json').write_text(json.dumps({
        'schema_version': 1,
        'package_id': fixture['package_id'],
        'version_code': fixture['version_code'],
        'version_name': fixture['version_name'],
        'apk_filename': apk_name,
        'apk_sha256': fixture['apk_sha256'],
        'apk_size': len(apk_bytes),
        'signer_sha256': fixture['signer_sha256'],
    }), encoding='utf-8')
    st_real = AppUpdateStore(
        ota_real,
        expected_package_id=fixture['package_id'],
        expected_signer_sha256=fixture['signer_sha256'],
        check_github_updates=False,
    )
    assert st_real.latest()['available'] is True
    rel, payload = st_real.read_apk()
    assert rel['version_code'] == fixture['version_code']
    assert payload == apk_bytes

    # 2. v3 signer with sd_max_sdk=31 (excludes API 32..36) or rotation-min-sdk 0x559F8B02 is rejected
    kb = _make_key_and_cert(b'HERMES_R7_V3_MAXSDK')
    key, cert_der, spki_der = kb
    z2 = io.BytesIO()
    with zipfile.ZipFile(z2, 'w') as zf:
        zf.writestr('AndroidManifest.xml', _make_binary_manifest(EXPECTED_PACKAGE_ID, 75))
    raw = z2.getvalue()
    eocd_pos = raw.rfind(b'PK\x05\x06')
    cd_offset = struct.unpack_from('<I', raw, eocd_pos + 16)[0]
    digest = _apk_v2_chunked_digest(raw, cd_offset, cd_offset, eocd_pos, 'sha256')
    d_item = struct.pack('<II', 0x0201, len(digest)) + digest
    d_entry = struct.pack('<I', len(d_item)) + d_item
    digests_block = struct.pack('<I', len(d_entry)) + d_entry
    c_entry = struct.pack('<I', len(cert_der)) + cert_der
    certs_block = struct.pack('<I', len(c_entry)) + c_entry
    rot_attr_body = struct.pack('<II', 0x559F8B02, 33)
    rot_attrs = struct.pack('<I', len(rot_attr_body)) + rot_attr_body
    for max_sdk, attrs_raw in ((31, b''), (0x7FFFFFFF, rot_attrs)):
        sd = digests_block + certs_block + struct.pack('<ii', 28, max_sdk) + struct.pack('<I', len(attrs_raw)) + attrs_raw
        sig_bytes = key.sign(sd, ec.ECDSA(hashes.SHA256()))
        s_item = struct.pack('<II', 0x0201, len(sig_bytes)) + sig_bytes
        s_entry = struct.pack('<I', len(s_item)) + s_item
        sigs_block = struct.pack('<I', len(s_entry)) + s_entry
        signer = struct.pack('<I', len(sd)) + sd + struct.pack('<ii', 28, max_sdk) + sigs_block + struct.pack('<I', len(spki_der)) + spki_der
        signers = struct.pack('<I', len(signer)) + signer
        pair_body = struct.pack('<I', 0xF05368C0) + struct.pack('<I', len(signers)) + signers
        pairs = struct.pack('<Q', len(pair_body)) + pair_body
        block_size = len(pairs) + 24
        sig_block = struct.pack('<Q', block_size) + pairs + struct.pack('<Q', block_size) + b'APK Sig Block 42'
        patched_eocd = raw[eocd_pos:eocd_pos + 16] + struct.pack('<I', cd_offset + len(sig_block)) + raw[eocd_pos + 20:]
        cand = raw[:cd_offset] + sig_block + raw[cd_offset:eocd_pos] + patched_eocd
        assert not extract_apk_v2_v3_signer_sha256(cand)

    # 3. AXML with a non-manifest first root element followed by a second top-level <manifest> is rejected
    valid_axml = _make_binary_manifest(EXPECTED_PACKAGE_ID, 76)
    # Build minimal AXML where first element is 'other', closed, then 'manifest' at depth 0
    strings = ['versionCode', 'manifest', 'package', EXPECTED_PACKAGE_ID, 'other']
    pool = bytearray()
    offs = []
    for s in strings:
        b = s.encode('utf-8')
        offs.append(len(pool))
        pool.extend([len(b), len(b)])
        pool.extend(b)
        pool.append(0)
    while len(pool) % 4 != 0:
        pool.append(0)
    sp_start = 28 + len(strings) * 4
    sp = struct.pack('<HHI', 0x0001, 28, sp_start + len(pool)) + struct.pack('<IIIII', len(strings), 0, 1 << 8, sp_start, 0) + b''.join(struct.pack('<I', o) for o in offs) + bytes(pool)
    rm = struct.pack('<HHI', 0x0180, 8, 12) + struct.pack('<I', 0x0101021B)
    other_start = struct.pack('<HHI', 0x0102, 16, 36) + struct.pack('<II', 1, 0xFFFFFFFF) + struct.pack('<iiHHH', -1, 4, 20, 20, 0) + struct.pack('<HHH', 0, 0, 0)
    other_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 1, 0xFFFFFFFF) + struct.pack('<ii', -1, 4)
    m_attrs = struct.pack('<iiiHBBI', -1, 2, 3, 8, 0, 0x03, 3) + struct.pack('<iiiHBBI', -1, 0, -1, 8, 0, 0x10, 76)
    m_start = struct.pack('<HHI', 0x0102, 16, 36 + len(m_attrs)) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<iiHHH', -1, 1, 20, 20, 2) + struct.pack('<HHH', 0, 0, 0) + m_attrs
    m_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<ii', -1, 1)
    bad_body = sp + rm + other_start + other_end + m_start + m_end
    bad_two_root = struct.pack('<HHI', 0x0003, 8, 8 + len(bad_body)) + bad_body
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, 'w') as zf:
        zf.writestr('AndroidManifest.xml', bad_two_root)
    assert extract_apk_manifest_metadata(zb.getvalue()) is None
    assert valid_axml  # keep reference clean

    # 4. _stage_verified_apk: handles '+' in version_name, self-heals corrupt target, refuses rollback, preserves unrelated APK
    signer_sha = hashlib.sha256(cert_der).hexdigest()
    apk_v80, _ = _make_signed_apk(package_id=EXPECTED_PACKAGE_ID, version_code=80, key_bundle=kb)
    apk_v79, _ = _make_signed_apk(package_id=EXPECTED_PACKAGE_ID, version_code=79, key_bundle=kb)
    ota_stage = tmp_path / 'ota_stage'
    ota_stage.mkdir()
    unrelated = ota_stage / 'Hermes-Mobile-unrelated-keep.apk'
    unrelated.write_bytes(b'keep-me')
    sha80 = hashlib.sha256(apk_v80).hexdigest()
    fname80 = managed_apk_filename('1.0.0+build1', 80, sha80)
    assert fname80.endswith(f'-vc80-{sha80[:12]}.apk')
    # Pre-seed corrupted file at target filename — _stage_verified_apk must overwrite & self-heal it.
    (ota_stage / fname80).write_bytes(b'corrupted')
    store_stage = AppUpdateStore(
        ota_stage,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=signer_sha,
        check_github_updates=False,
    )
    meta80 = {
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 80,
        'version_name': '1.0.0+build1',
        'apk_sha256': sha80,
        'apk_size': len(apk_v80),
        'signer_sha256': signer_sha,
    }
    store_stage._stage_verified_apk(meta80, apk_v80)
    assert (ota_stage / fname80).read_bytes() == apk_v80
    assert unrelated.is_file()
    assert store_stage.latest()['version_code'] == 80

    # Attempt rollback with older v79 — must NOT overwrite v80!
    sha79 = hashlib.sha256(apk_v79).hexdigest()
    meta79 = {
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 79,
        'version_name': '0.9.9',
        'apk_sha256': sha79,
        'apk_size': len(apk_v79),
        'signer_sha256': signer_sha,
    }
    store_stage._stage_verified_apk(meta79, apk_v79)
    assert store_stage.latest()['version_code'] == 80
    assert (ota_stage / fname80).is_file()
    assert unrelated.is_file()

    # 5. R8-05/R8-18: mismatched AXML END_ELEMENT tag rejected; equal-VC different-SHA & unreadable manifest not clobbered
    bad_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<ii', -1, 4)
    bad_mismatch_body = sp + rm + m_start + bad_end
    bad_mismatch_axml = struct.pack('<HHI', 0x0003, 8, 8 + len(bad_mismatch_body)) + bad_mismatch_body
    z_bad_end = io.BytesIO()
    with zipfile.ZipFile(z_bad_end, 'w') as zf:
        zf.writestr('AndroidManifest.xml', bad_mismatch_axml)
    assert extract_apk_manifest_metadata(z_bad_end.getvalue()) is None

    # Equal versionCode (80) with different SHA must preserve existing local v80
    apk_v80_alt, _ = _make_signed_apk(b'HERMES_ALT_80_LABEL', package_id=EXPECTED_PACKAGE_ID, version_code=80, key_bundle=kb)
    sha80_alt = hashlib.sha256(apk_v80_alt).hexdigest()
    assert sha80_alt != sha80
    meta80_alt = {**meta80, 'apk_sha256': sha80_alt, 'apk_size': len(apk_v80_alt)}
    store_stage._stage_verified_apk(meta80_alt, apk_v80_alt)
    assert store_stage.latest()['apk_sha256'] == sha80

    # Corrupt/unreadable manifest.json on disk must NOT be clobbered by _stage_verified_apk
    (ota_stage / 'manifest.json').write_text('{corrupt json', encoding='utf-8')
    store_stage._stage_verified_apk(meta79, apk_v79)
    assert (ota_stage / 'manifest.json').read_text(encoding='utf-8') == '{corrupt json'


def test_r9_ota_trust_properties_remote_cache_manifest_schema_and_axml_bounds(tmp_path: Path, monkeypatch):
    import io
    import struct
    import zipfile
    from hermes_mobile_bridge.app_updates import (
        extract_apk_manifest_metadata,
        inspect_ota_manifest_state,
        resolve_expected_signer,
        safe_unlink_verified_apk,
    )

    # 1. Isolated ota_dir does NOT inherit repo-root .private/ota-signer.sha256 when env & default signer are unset
    from hermes_mobile_bridge import app_updates as _au

    monkeypatch.delenv('HERMES_OTA_SIGNER_SHA256', raising=False)
    monkeypatch.setattr(_au, 'DEFAULT_RELEASE_SIGNER_SHA256', '')
    iso_ota = tmp_path / 'isolated' / 'ota'
    iso_ota.mkdir(parents=True)
    assert resolve_expected_signer(iso_ota) == ''

    # 2. Post-init assignment to expected_signer_sha256/expected_package_id marks explicit & clears remote cache
    kb1 = _make_key_and_cert(b'HERMES_R9_KEY_1')
    kb2 = _make_key_and_cert(b'HERMES_R9_KEY_2')
    apk1, sig1 = _make_signed_apk(package_id=EXPECTED_PACKAGE_ID, version_code=90, key_bundle=kb1)
    apk2, sig2 = _make_signed_apk(package_id=EXPECTED_PACKAGE_ID, version_code=91, key_bundle=kb2)
    api_url = 'https://api.github.com/repos/owner/repo/releases/latest'
    man_url = 'https://github.com/owner/repo/releases/download/v1/manifest.json'
    apk_url = 'https://github.com/owner/repo/releases/download/v1/Hermes-Mobile-1.0.apk'
    man1 = {
        'schema_version': 1,
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 90,
        'version_name': '1.0.0',
        'apk_filename': 'Hermes-Mobile-1.0.apk',
        'apk_sha256': hashlib.sha256(apk1).hexdigest(),
        'apk_size': len(apk1),
        'signer_sha256': sig1,
    }
    rel1 = {'assets': [
        {'name': 'manifest.json', 'browser_download_url': man_url},
        {'name': 'Hermes-Mobile-1.0.apk', 'browser_download_url': apk_url, 'size': len(apk1)},
    ]}
    fetches = {'n': 0}

    def fetcher(u: str, _m: int) -> bytes:
        fetches['n'] += 1
        return json.dumps(rel1).encode() if u == api_url else json.dumps(man1).encode()

    store = AppUpdateStore(iso_ota, github_repo='owner/repo', check_github_updates=True, github_fetcher=fetcher)
    store.expected_signer_sha256 = sig1
    assert store.expected_signer_sha256 == sig1
    assert store.latest()['available'] is True
    assert store.latest()['version_code'] == 90
    first_fetches = fetches['n']
    # Rotating signer invalidates remote cache so cached sig1 manifest is NOT returned for sig2
    store.expected_signer_sha256 = sig2
    assert store.latest()['available'] is False
    assert fetches['n'] > first_fetches

    # R10-05: Rotating signer MID-FETCH must also discard the in-flight return value (not just cache write)
    store_mid = AppUpdateStore(iso_ota, github_repo='owner/repo', check_github_updates=True)
    store_mid.expected_signer_sha256 = sig1

    def mid_rotate_fetcher(u: str, _m: int) -> bytes:
        if u == man_url:
            store_mid.expected_signer_sha256 = sig2
        return json.dumps(rel1).encode() if u == api_url else json.dumps(man1).encode()

    store_mid._github_fetcher = mid_rotate_fetcher
    assert store_mid.latest()['available'] is False

    # R11-05: Mid-fetch signer rotation with an existing local APK must NOT return stale pre-rotation local offer
    local_mid_dir = tmp_path / 'local_mid_ota'
    local_mid_dir.mkdir()
    (local_mid_dir / 'Hermes-Mobile-1.0.apk').write_bytes(apk1)
    (local_mid_dir / 'manifest.json').write_text(json.dumps(man1), encoding='utf-8')
    store_local_mid = AppUpdateStore(local_mid_dir, github_repo='owner/repo', check_github_updates=True)
    store_local_mid.expected_signer_sha256 = sig1

    def local_mid_rotate_fetcher(u: str, _m: int) -> bytes:
        if u == api_url:
            store_local_mid.expected_signer_sha256 = sig2
        return json.dumps(rel1).encode() if u == api_url else json.dumps(man1).encode()

    store_local_mid._github_fetcher = local_mid_rotate_fetcher
    rotated_res = store_local_mid.latest()
    assert rotated_res['available'] is False
    assert rotated_res['error'] == 'INVALID_RELEASE'

    # IND-09: Remote GitHub fetch failure with empty local dir reports REMOTE_CHECK_FAILED (not up-to-date)
    empty_remote_dir = tmp_path / 'empty_remote_err'
    empty_remote_dir.mkdir()
    err_store = AppUpdateStore(
        empty_remote_dir,
        expected_package_id=EXPECTED_PACKAGE_ID,
        expected_signer_sha256=sig1,
        github_repo='owner/repo',
        check_github_updates=True,
        github_fetcher=lambda _u, _m: (_ for _ in ()).throw(OSError('network down')),
    )
    err_res = err_store.latest()
    assert err_res['available'] is False
    assert err_res['error'] == 'REMOTE_CHECK_FAILED'

    # 3. inspect_ota_manifest_state rejects partial manifests as 'error'
    partial_dir = tmp_path / 'partial_ota'
    partial_dir.mkdir()
    (partial_dir / 'manifest.json').write_text(
        json.dumps({'version_code': 10, 'apk_sha256': 'a' * 64, 'apk_filename': 'Hermes-Mobile-1.apk'}),
        encoding='utf-8',
    )
    assert inspect_ota_manifest_state(partial_dir)[0] == 'error'

    # 4. write_release refuses equal versionCode with different SHA unless --allow-downgrade, and safe_unlink checks bytes
    script = Path(__file__).resolve().parents[2] / 'tools' / 'publish_ota_release.py'
    spec = importlib.util.spec_from_file_location('publish_ota_release_r9', script)
    assert spec is not None and spec.loader is not None
    pub_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub_mod)

    pub_dir = tmp_path / 'pub_ota'
    src1 = tmp_path / 'a1.apk'
    src1.write_bytes(apk1)
    meta1 = {
        'package_id': EXPECTED_PACKAGE_ID,
        'version_code': 90,
        'version_name': '1.0.0',
        'apk_size': len(apk1),
        'apk_sha256': hashlib.sha256(apk1).hexdigest(),
        'signer_sha256': sig1,
    }
    pub_mod.write_release(src1, meta1, ota_dir=pub_dir, notes='v90-a')

    apk1_alt, _ = _make_signed_apk(b'HERMES_R9_ALT_90', package_id=EXPECTED_PACKAGE_ID, version_code=90, key_bundle=kb1)
    src1_alt = tmp_path / 'a1_alt.apk'
    src1_alt.write_bytes(apk1_alt)
    meta1_alt = {**meta1, 'apk_size': len(apk1_alt), 'apk_sha256': hashlib.sha256(apk1_alt).hexdigest()}
    with pytest.raises(ValueError, match='same versionCode'):
        pub_mod.write_release(src1_alt, meta1_alt, ota_dir=pub_dir, notes='v90-b')

    # safe_unlink_verified_apk must NOT delete a file whose bytes don't match expected_sha256
    from hermes_mobile_bridge.app_updates import _restore_without_overwrite

    victim = pub_dir / 'Hermes-Mobile-victim.apk'
    victim.write_bytes(b'real-unrelated-content')
    keep = pub_dir / 'Hermes-Mobile-keep.apk'
    keep.write_bytes(b'keep')
    assert safe_unlink_verified_apk(pub_dir, victim.name, 'b' * 64, keep_path=keep) is False
    assert victim.is_file()
    assert not list(pub_dir.glob('.unlink.*.tmp'))

    # R11-07: Non-clobbering restore must NEVER overwrite a newly created replacement at dst
    iso_src = pub_dir / '.unlink.test.tmp'
    iso_src.write_bytes(b'old-isolated')
    dst_new = pub_dir / 'Hermes-Mobile-occupied.apk'
    dst_new.write_bytes(b'new-successor')
    assert _restore_without_overwrite(iso_src, dst_new) is False
    assert dst_new.read_bytes() == b'new-successor'
    iso_src.unlink(missing_ok=True)
    dst_new.unlink(missing_ok=True)

    assert safe_unlink_verified_apk(pub_dir, victim.name, hashlib.sha256(b'real-unrelated-content').hexdigest(), keep_path=keep) is True
    assert not victim.exists()

    # 5. AXML rejects trailing bytes after root_size and out-of-range element name_idx
    valid_axml = _make_binary_manifest(EXPECTED_PACKAGE_ID, 92)
    z_trail = io.BytesIO()
    with zipfile.ZipFile(z_trail, 'w') as zf:
        zf.writestr('AndroidManifest.xml', valid_axml + b'\x00\x00\x00\x00')
    assert extract_apk_manifest_metadata(z_trail.getvalue()) is None

    # R10-12: Nested child element with out-of-range name_idx (999) INSIDE a valid <manifest> is rejected,
    # while the identical document with valid child name_idx passes (positive control), and truncated chunk inside root_size fails.
    strings = ['versionCode', 'manifest', 'package', EXPECTED_PACKAGE_ID, 'application']
    pool = bytearray()
    offs = []
    for s in strings:
        b = s.encode('utf-8')
        offs.append(len(pool))
        pool.extend([len(b), len(b)])
        pool.extend(b)
        pool.append(0)
    while len(pool) % 4 != 0:
        pool.append(0)
    sp_start = 28 + len(strings) * 4
    sp = struct.pack('<HHI', 0x0001, 28, sp_start + len(pool)) + struct.pack('<IIIII', len(strings), 0, 1 << 8, sp_start, 0) + b''.join(struct.pack('<I', o) for o in offs) + bytes(pool)
    rm = struct.pack('<HHI', 0x0180, 8, 12) + struct.pack('<I', 0x0101021B)
    m_attrs = struct.pack('<iiiHBBI', -1, 2, 3, 8, 0, 0x03, 3) + struct.pack('<iiiHBBI', -1, 0, -1, 8, 0, 0x10, 92)
    m_start = struct.pack('<HHI', 0x0102, 16, 36 + len(m_attrs)) + struct.pack('<II', 1, 0xFFFFFFFF) + struct.pack('<iiHHH', -1, 1, 20, 20, 2) + struct.pack('<HHH', 0, 0, 0) + m_attrs
    m_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 3, 0xFFFFFFFF) + struct.pack('<ii', -1, 1)

    def _pack_apk_axml(body_bytes: bytes, declared_root_size: int | None = None) -> bytes:
        r_size = (8 + len(body_bytes)) if declared_root_size is None else declared_root_size
        ax = struct.pack('<HHI', 0x0003, 8, r_size) + body_bytes
        zb = io.BytesIO()
        with zipfile.ZipFile(zb, 'w') as zf:
            zf.writestr('AndroidManifest.xml', ax)
        return zb.getvalue()

    good_child_start = struct.pack('<HHI', 0x0102, 16, 36) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<iiHHH', -1, 4, 20, 20, 0) + struct.pack('<HHH', 0, 0, 0)
    good_child_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<ii', -1, 4)
    assert extract_apk_manifest_metadata(_pack_apk_axml(sp + rm + m_start + good_child_start + good_child_end + m_end)) == (EXPECTED_PACKAGE_ID, 92)

    bad_child_start = struct.pack('<HHI', 0x0102, 16, 36) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<iiHHH', -1, 999, 20, 20, 0) + struct.pack('<HHH', 0, 0, 0)
    bad_child_end = struct.pack('<HHI', 0x0103, 16, 24) + struct.pack('<II', 2, 0xFFFFFFFF) + struct.pack('<ii', -1, 999)
    assert extract_apk_manifest_metadata(_pack_apk_axml(sp + rm + m_start + bad_child_start + bad_child_end + m_end)) is None

    # Truncated 4-byte trailing record included inside root_size (pos != root_size) must be rejected
    assert extract_apk_manifest_metadata(_pack_apk_axml(sp + rm + m_start + good_child_start + good_child_end + m_end + b'\x00\x00\x00\x00')) is None


def test_r16_31_stock_factory_uses_unique_ota_manifest(tmp_path, monkeypatch):
    from hermes_mobile_bridge import api, cli

    ota_dir = tmp_path / 'local' / 'alternate'
    manifest = _write_valid_ota(ota_dir)
    monkeypatch.setenv('HERMES_OTA_DIR', str(ota_dir))
    monkeypatch.setenv('HERMES_OTA_PACKAGE_ID', EXPECTED_PACKAGE_ID)
    monkeypatch.delenv('HERMES_GITHUB_UPDATES_REPO', raising=False)
    for module in (api, cli):
        monkeypatch.setattr(module, '__file__', str(tmp_path / 'bridge' / 'src' / 'hermes_mobile_bridge' / 'fixture.py'))
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    try:
        app = cli.stock_application(store, tmp_path / 'artifacts', str(tmp_path / 'fixture-home'))
        assert app.state.app_updates._local_latest()['apk_sha256'] == manifest['apk_sha256']
    finally:
        store.close()
