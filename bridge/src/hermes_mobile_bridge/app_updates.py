"""Private Tailscale HTTPS OTA release store for Hermes Mobile APK updates.

Serves ONLY a single verified release from a closed local directory
(default: <repo>/.private/ota/) containing an atomic manifest.json and
matching APK file. Rejects symlinks, Windows reparse points, hardlinks,
traversal names, foreign package IDs, mismatched signing certificates,
invalid ZIP/APK headers, and SHA-256 or size tampering.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from .installation_options import SAFE_GITHUB_REPO

DEFAULT_PACKAGE_ID = 'org.hermesmobile.app'
EXPECTED_PACKAGE_ID = DEFAULT_PACKAGE_ID
EXPECTED_SIGNER_SHA256 = ''
DEFAULT_OTA_DIR = Path(__file__).resolve().parents[3] / '.private' / 'ota'
# Set these two constants right before public GitHub release so out-of-the-box PC Bridge
# checks your official GitHub Releases and pins your permanent release APK signing key.
DEFAULT_GITHUB_UPDATES_REPO = 'Lignari/hermes-mobile'
DEFAULT_RELEASE_SIGNER_SHA256 = '8152bfdda04cd3ca196a3b75ed2077ec3183b0c233a42d64f4c1b8c167ab0399'
MAX_APK_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024
MAX_GITHUB_API_BYTES = 256 * 1024
GITHUB_POLL_TTL_SECONDS = 6 * 3600
GITHUB_ERROR_BACKOFF_SECONDS = 15 * 60
SAFE_APK_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.apk$')
ALLOWED_GITHUB_HOSTS = frozenset({
    'api.github.com',
    'github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
})
HEX64 = re.compile(r'^[0-9a-f]{64}$')
SAFE_PACKAGE_ID = re.compile(r'^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$')
ZIP_MAGIC = b'PK\x03\x04'
_APK_SIG_BLOCK_MAGIC = b'APK Sig Block 42'
_APK_SIG_SCHEME_V2_ID = 0x7109871A
_APK_SIG_SCHEME_V3_ID = 0xF05368C0
_APK_SIG_SCHEME_V31_ID = 0x1B93AD61
_APK_STRIPPING_ATTR_ID = 0xBEEFF00D
_APK_V3_PROOF_OF_ROTATION_ATTR_ID = 0x3BA06F8C
_APK_V3_ROTATION_MIN_SDK_ATTR_ID = 0x559F8B02
_MAX_MANIFEST_XML_BYTES = 4 * 1024 * 1024
_MAX_AXML_DECODED_BYTES = 256 * 1024
_MANAGED_APK_PREFIX = 'Hermes-Mobile-'


def managed_apk_filename(version_name: str, version_code: int, apk_sha256: str) -> str:
    """Return a digest-addressed, immutable filename for staged local OTA APKs."""
    digest_prefix = str(apk_sha256).strip().lower()[:12]
    if not re.fullmatch(r'[0-9a-f]{12}', digest_prefix):
        raise ValueError('Invalid apk_sha256 for managed APK filename')
    raw_ver = str(version_name).strip()
    safe_ver = re.sub(r'[^A-Za-z0-9._-]+', '-', raw_ver).strip('._-')[:48]
    if not safe_ver:
        safe_ver = 'rel'
    candidate = f'{_MANAGED_APK_PREFIX}{safe_ver}-vc{int(version_code)}-{digest_prefix}.apk'
    if not SAFE_APK_NAME.fullmatch(candidate):
        raise ValueError(f'Unsafe managed APK filename: {candidate}')
    return candidate


@contextlib.contextmanager
def ota_publish_lock(ota_dir: Path):
    """Cross-process blocking OS lock serializing OTA APK staging, manifest swap, and old-APK cleanup."""
    raw_dir = Path(ota_dir)
    if not _no_reparse_chain(raw_dir):
        raise ValueError(f'Refused symlink/reparse OTA dir: {raw_dir}')
    raw_dir.mkdir(parents=True, exist_ok=True)
    resolved_dir = raw_dir.resolve()
    lock_path = resolved_dir / '.ota-publish.lock'
    try:
        pre_st = lock_path.lstat()
    except FileNotFoundError:
        pre_st = None
    if pre_st is not None and (_is_reparse_or_link(pre_st) or not stat.S_ISREG(pre_st.st_mode) or pre_st.st_nlink != 1):
        raise ValueError(f'Refused unsafe OTA lock file: {lock_path}')
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(lock_path), flags, 0o600)
    handle = os.fdopen(fd, 'r+b')
    try:
        f_st = os.fstat(handle.fileno())
        p_st = lock_path.lstat()
        if (
            not stat.S_ISREG(f_st.st_mode)
            or f_st.st_nlink != 1
            or _is_reparse_or_link(p_st)
            or f_st.st_dev != p_st.st_dev
            or f_st.st_ino != p_st.st_ino
        ):
            raise ValueError(f'Refused replaced OTA lock file: {lock_path}')
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield resolved_dir
            finally:
                with contextlib.suppress(OSError):
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield resolved_dir
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        with contextlib.suppress(OSError):
            handle.close()


def _find_unique_eocd(apk_bytes: bytes) -> tuple[int, int, int] | None:
    """Locate the single valid ZIP End-of-Central-Directory record matching comment_len and CD bounds."""
    import struct

    total_len = len(apk_bytes)
    if total_len < 22:
        return None
    search_start = max(0, total_len - 65557)
    matches: list[tuple[int, int, int]] = []
    pos = search_start
    while True:
        idx = apk_bytes.find(b'PK\x05\x06', pos)
        if idx < 0 or idx + 22 > total_len:
            break
        comment_len = struct.unpack_from('<H', apk_bytes, idx + 20)[0]
        if idx + 22 + comment_len == total_len:
            if idx >= 20 and apk_bytes[idx - 20:idx - 16] == b'PK\x06\x07':
                return None
            cd_size = struct.unpack_from('<I', apk_bytes, idx + 12)[0]
            cd_offset = struct.unpack_from('<I', apk_bytes, idx + 16)[0]
            if cd_offset >= 32 and cd_offset + cd_size == idx:
                matches.append((idx, cd_offset, cd_size))
        pos = idx + 1
    if len(matches) != 1:
        return None
    return matches[0]


def _decode_axml_string_pool(chunk: bytes) -> list[str] | None:
    import struct

    if len(chunk) < 28:
        return None
    header_size = struct.unpack_from('<H', chunk, 2)[0]
    string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from('<IIIII', chunk, 8)
    if string_count > 65536 or header_size < 28 or header_size + string_count * 4 > len(chunk):
        return None
    if strings_start > len(chunk):
        return None
    is_utf8 = bool(flags & 0x100)
    out: list[str] = []
    decoded_cache: dict[int, str] = {}
    decoded_bytes = 0
    for i in range(string_count):
        rel_off = struct.unpack_from('<I', chunk, header_size + i * 4)[0]
        cached = decoded_cache.get(rel_off)
        if cached is not None:
            out.append(cached)
            continue
        pos = strings_start + rel_off
        if pos >= len(chunk):
            return None
        if is_utf8:
            # Skip UTF-16 char length (1 or 2 bytes)
            b0 = chunk[pos]
            pos += 2 if (b0 & 0x80) else 1
            if pos >= len(chunk):
                return None
            b1 = chunk[pos]
            if b1 & 0x80:
                if pos + 1 >= len(chunk):
                    return None
                byte_len = ((b1 & 0x7F) << 8) | chunk[pos + 1]
                pos += 2
            else:
                byte_len = b1
                pos += 1
            if pos + byte_len > len(chunk):
                return None
            decoded_bytes += byte_len
            if decoded_bytes > _MAX_AXML_DECODED_BYTES:
                return None
            val = chunk[pos:pos + byte_len].decode('utf-8', errors='replace')
        else:
            if pos + 2 > len(chunk):
                return None
            w0 = struct.unpack_from('<H', chunk, pos)[0]
            if w0 & 0x8000:
                if pos + 4 > len(chunk):
                    return None
                w1 = struct.unpack_from('<H', chunk, pos + 2)[0]
                char_len = ((w0 & 0x7FFF) << 16) | w1
                pos += 4
            else:
                char_len = w0
                pos += 2
            byte_len = char_len * 2
            if pos + byte_len > len(chunk):
                return None
            decoded_bytes += byte_len
            if decoded_bytes > _MAX_AXML_DECODED_BYTES:
                return None
            val = chunk[pos:pos + byte_len].decode('utf-16-le', errors='replace')
        decoded_cache[rel_off] = val
        out.append(val)
    return out


def extract_apk_manifest_metadata(apk_bytes: bytes) -> tuple[str, int] | None:
    """Parse binary AndroidManifest.xml (AXML) inside an APK and return ``(package_id, version_code)``."""
    import io
    import struct
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(apk_bytes), 'r') as zf:
            info = zf.getinfo('AndroidManifest.xml')
            if info.file_size <= 0 or info.file_size > _MAX_MANIFEST_XML_BYTES:
                return None
            with zf.open(info, 'r') as mf:
                axml = mf.read(_MAX_MANIFEST_XML_BYTES + 1)
    except (KeyError, zipfile.BadZipFile, OSError, ValueError):
        return None

    if len(axml) < 8 or len(axml) > _MAX_MANIFEST_XML_BYTES:
        return None
    try:
        root_type, root_hdr, root_size = struct.unpack_from('<HHI', axml, 0)
        if root_type != 0x0003 or root_hdr < 8 or root_hdr > root_size or root_size != len(axml):
            return None

        strings: list[str] | None = None
        res_map: list[int] = []
        pos = root_hdr
        tag_stack: list[tuple[int, str]] = []
        seen_root = False
        result: tuple[str, int] | None = None
        while pos + 8 <= root_size:
            c_type, c_hdr, c_size = struct.unpack_from('<HHI', axml, pos)
            if c_size < 8 or c_hdr < 8 or c_hdr > c_size or pos + c_size > root_size:
                return None
            chunk = axml[pos:pos + c_size]
            pos += c_size
            if c_type == 0x0001 and strings is None:
                strings = _decode_axml_string_pool(chunk)
                if strings is None:
                    return None
            elif c_type == 0x0180:
                if (c_size - c_hdr) % 4 != 0:
                    return None
                count = (c_size - c_hdr) // 4
                res_map = list(struct.unpack_from(f'<{count}I', chunk, c_hdr))
            elif c_type == 0x0103:
                if strings is None or c_hdr + 8 > c_size or not tag_stack:
                    return None
                end_ns_idx, end_name_idx = struct.unpack_from('<ii', chunk, c_hdr)
                if not (end_ns_idx == -1 or 0 <= end_ns_idx < len(strings)) or not (0 <= end_name_idx < len(strings)):
                    return None
                end_name = strings[end_name_idx]
                if tag_stack.pop() != (end_ns_idx, end_name):
                    return None
            elif c_type == 0x0102:
                if strings is None or c_hdr + 20 > c_size:
                    return None
                if seen_root and not tag_stack:
                    return None
                elem_ns_idx, name_idx = struct.unpack_from('<ii', chunk, c_hdr)
                if not (elem_ns_idx == -1 or 0 <= elem_ns_idx < len(strings)) or not (0 <= name_idx < len(strings)):
                    return None
                attr_start, attr_size, attr_count = struct.unpack_from('<HHH', chunk, c_hdr + 8)
                elem_name = strings[name_idx]
                is_top_level = not tag_stack
                tag_stack.append((elem_ns_idx, elem_name))
                if not is_top_level:
                    continue
                if seen_root or elem_ns_idx != -1 or elem_name != 'manifest':
                    return None
                seen_root = True
                if attr_size < 20 or c_hdr + attr_start + attr_count * attr_size > c_size:
                    return None
                pkg_id: str | None = None
                ver_low: int | None = None
                ver_high: int | None = None
                for i in range(attr_count):
                    a_off = c_hdr + attr_start + i * attr_size
                    a_ns, a_name, a_raw, _v_size, _v_res0, v_type, v_data = struct.unpack_from('<iiiHBBI', chunk, a_off)
                    attr_name = strings[a_name] if 0 <= a_name < len(strings) else ''
                    res_id = res_map[a_name] if 0 <= a_name < len(res_map) else 0
                    if a_ns == -1 and attr_name == 'package':
                        if pkg_id is not None:
                            return None
                        if v_type == 0x03 and 0 <= v_data < len(strings):
                            pkg_id = strings[v_data].strip()
                        elif 0 <= a_raw < len(strings):
                            pkg_id = strings[a_raw].strip()
                        else:
                            return None
                    elif res_id == 0x0101021B:
                        if ver_low is not None or v_type not in (0x10, 0x11):
                            return None
                        ver_low = v_data
                    elif res_id == 0x01010576:
                        if ver_high is not None or v_type not in (0x10, 0x11):
                            return None
                        ver_high = v_data
                if not pkg_id or ver_low is None:
                    return None
                result = (pkg_id, ((ver_high or 0) << 32) | ver_low)
        if pos != root_size or tag_stack or result is None:
            return None
        return result
    except struct.error:
        return None


def _apk_v2_chunked_digest(
    apk_bytes: bytes,
    sig_block_start: int,
    cd_offset: int,
    eocd_pos: int,
    hash_name: str,
) -> bytes:
    """Compute APK Signature Scheme v2/v3 1 MiB chunked Merkle content digest over ZIP sections 1, 3, and 4."""
    import struct

    chunk_size = 1024 * 1024
    eocd_patched = (
        apk_bytes[eocd_pos:eocd_pos + 16]
        + struct.pack('<I', sig_block_start)
        + apk_bytes[eocd_pos + 20:]
    )
    sections = (
        memoryview(apk_bytes)[0:sig_block_start],
        memoryview(apk_bytes)[cd_offset:eocd_pos],
        memoryview(eocd_patched),
    )
    chunk_digests: list[bytes] = []
    for sec in sections:
        offset = 0
        sec_len = len(sec)
        while offset < sec_len:
            chunk = sec[offset:offset + chunk_size]
            h = hashlib.new(hash_name)
            h.update(b'\xa5')
            h.update(struct.pack('<I', len(chunk)))
            h.update(chunk)
            chunk_digests.append(h.digest())
            offset += len(chunk)
    top = hashlib.new(hash_name)
    top.update(b'\x5a')
    top.update(struct.pack('<I', len(chunk_digests)))
    for cd in chunk_digests:
        top.update(cd)
    return top.digest()


def _verify_v2_v3_signature(pub_key, alg_id: int, sig_bytes: bytes, signed_data: bytes) -> str | None:
    """Cryptographically verify one APK v2/v3 signature; return digest hash name ('sha256'/'sha512') or None."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

    try:
        if alg_id == 0x0101 and isinstance(pub_key, rsa.RSAPublicKey):
            pub_key.verify(sig_bytes, signed_data, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32), hashes.SHA256())
            return 'sha256'
        if alg_id == 0x0102 and isinstance(pub_key, rsa.RSAPublicKey):
            pub_key.verify(sig_bytes, signed_data, padding.PSS(mgf=padding.MGF1(hashes.SHA512()), salt_length=64), hashes.SHA512())
            return 'sha512'
        if alg_id == 0x0103 and isinstance(pub_key, rsa.RSAPublicKey):
            pub_key.verify(sig_bytes, signed_data, padding.PKCS1v15(), hashes.SHA256())
            return 'sha256'
        if alg_id == 0x0104 and isinstance(pub_key, rsa.RSAPublicKey):
            pub_key.verify(sig_bytes, signed_data, padding.PKCS1v15(), hashes.SHA512())
            return 'sha512'
        if alg_id == 0x0201 and isinstance(pub_key, ec.EllipticCurvePublicKey):
            pub_key.verify(sig_bytes, signed_data, ec.ECDSA(hashes.SHA256()))
            return 'sha256'
        if alg_id == 0x0202 and isinstance(pub_key, ec.EllipticCurvePublicKey):
            pub_key.verify(sig_bytes, signed_data, ec.ECDSA(hashes.SHA512()))
            return 'sha512'
    except (InvalidSignature, ValueError, TypeError):
        return None
    return None


def _parse_len_prefixed_pairs(buf: bytes) -> list[tuple[int, bytes]] | None:
    import struct

    out: list[tuple[int, bytes]] = []
    pos = 0
    end = len(buf)
    while pos < end:
        if pos + 4 > end:
            return None
        item_len = struct.unpack_from('<I', buf, pos)[0]
        pos += 4
        if item_len < 8 or pos + item_len > end:
            return None
        item = buf[pos:pos + item_len]
        pos += item_len
        alg_id = struct.unpack_from('<I', item, 0)[0]
        val_len = struct.unpack_from('<I', item, 4)[0]
        if 8 + val_len != len(item):
            return None
        out.append((alg_id, item[8:8 + val_len]))
    return out


_V2_ALG_RANK = {
    0x0202: 6,  # ECDSA-SHA512
    0x0102: 5,  # RSA-PSS-SHA512
    0x0104: 4,  # RSA-PKCS1v15-SHA512
    0x0201: 3,  # ECDSA-SHA256
    0x0101: 2,  # RSA-PSS-SHA256
    0x0103: 1,  # RSA-PKCS1v15-SHA256
}
_V2_ALG_HASH = {
    0x0101: 'sha256',
    0x0103: 'sha256',
    0x0201: 'sha256',
    0x0102: 'sha512',
    0x0104: 'sha512',
    0x0202: 'sha512',
}


def extract_apk_v2_v3_signer_sha256(apk_bytes: bytes) -> set[str] | None:
    """Cryptographically verify APK Signature Scheme v2/v3 signatures & content digests and return signer cert SHA-256 hex set.

    Returns ``None`` if no APK Signing Block exists, or an empty set if verification fails.
    """
    import struct
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    eocd_info = _find_unique_eocd(apk_bytes)
    if eocd_info is None:
        return set()
    eocd_pos, cd_offset, _cd_size = eocd_info
    if apk_bytes[cd_offset - 16:cd_offset] != _APK_SIG_BLOCK_MAGIC:
        return None
    block_size_footer = struct.unpack_from('<Q', apk_bytes, cd_offset - 24)[0]
    block_start = cd_offset - block_size_footer - 8
    if block_start < 0 or block_start + 8 > cd_offset - 24:
        return set()
    block_size_header = struct.unpack_from('<Q', apk_bytes, block_start)[0]
    if block_size_header != block_size_footer:
        return set()

    certs: set[str] = set()
    seen_scheme_ids: set[int] = set()
    expected_stripping_versions: set[int] = set()
    computed_digests: dict[str, bytes] = {}
    pos = block_start + 8
    pairs_end = cd_offset - 24
    saw_v2_v3 = False
    while pos < pairs_end:
        if pos + 12 > pairs_end:
            return set()
        pair_len = struct.unpack_from('<Q', apk_bytes, pos)[0]
        pos += 8
        if pair_len < 4 or pos + pair_len > pairs_end:
            return set()
        pair_id = struct.unpack_from('<I', apk_bytes, pos)[0]
        val = apk_bytes[pos + 4:pos + pair_len]
        pos += pair_len
        if pair_id == _APK_SIG_SCHEME_V31_ID:
            # Fail closed on v3.1 blocks so an attacker cannot inject a v3.1 signer that Android 13+ prefers over v2/v3.
            return set()
        if pair_id not in (_APK_SIG_SCHEME_V2_ID, _APK_SIG_SCHEME_V3_ID):
            continue
        if pair_id in seen_scheme_ids:
            return set()
        seen_scheme_ids.add(pair_id)
        saw_v2_v3 = True
        if len(val) < 4:
            return set()
        signers_len = struct.unpack_from('<I', val, 0)[0]
        if signers_len == 0 or 4 + signers_len != len(val):
            return set()
        s_pos = 4
        s_end = 4 + signers_len
        signer_block_count = 0
        while s_pos < s_end:
            signer_block_count += 1
            if signer_block_count > 1:
                return set()
            if s_pos + 4 > s_end:
                return set()
            signer_len = struct.unpack_from('<I', val, s_pos)[0]
            s_pos += 4
            if signer_len < 12 or s_pos + signer_len > s_end:
                return set()
            signer = val[s_pos:s_pos + signer_len]
            s_pos += signer_len

            # signer = signed_data || [v3: min_sdk || max_sdk] || signatures || public_key
            off = 0
            signed_data_len = struct.unpack_from('<I', signer, off)[0]
            off += 4
            if signed_data_len < 8 or off + signed_data_len > len(signer):
                return set()
            sd = signer[off:off + signed_data_len]
            off += signed_data_len
            outer_min_sdk = outer_max_sdk = None
            if pair_id == _APK_SIG_SCHEME_V3_ID:
                if off + 8 > len(signer):
                    return set()
                outer_min_sdk, outer_max_sdk = struct.unpack_from('<ii', signer, off)
                off += 8
            if off + 4 > len(signer):
                return set()
            sigs_len = struct.unpack_from('<I', signer, off)[0]
            off += 4
            if sigs_len == 0 or off + sigs_len > len(signer):
                return set()
            sigs_raw = signer[off:off + sigs_len]
            off += sigs_len
            if off + 4 > len(signer):
                return set()
            pk_len = struct.unpack_from('<I', signer, off)[0]
            off += 4
            if pk_len == 0 or off + pk_len != len(signer):
                return set()
            spki_der = signer[off:off + pk_len]

            # Parse signed_data: digests || certificates || [v3: min_sdk || max_sdk] || additional_attributes
            digests_len = struct.unpack_from('<I', sd, 0)[0]
            if 4 + digests_len + 4 > len(sd):
                return set()
            digests_raw = sd[4:4 + digests_len]
            c_off = 4 + digests_len
            certs_len = struct.unpack_from('<I', sd, c_off)[0]
            c_pos = c_off + 4
            if certs_len == 0 or c_pos + certs_len > len(sd):
                return set()
            c_end = c_pos + certs_len
            signer_certs: list[bytes] = []
            while c_pos < c_end:
                if c_pos + 4 > c_end:
                    return set()
                cert_len = struct.unpack_from('<I', sd, c_pos)[0]
                c_pos += 4
                if cert_len <= 0 or c_pos + cert_len > c_end:
                    return set()
                signer_certs.append(sd[c_pos:c_pos + cert_len])
                c_pos += cert_len
            if not signer_certs:
                return set()

            attr_off = c_end
            if pair_id == _APK_SIG_SCHEME_V3_ID:
                if attr_off + 8 > len(sd):
                    return set()
                sd_min_sdk, sd_max_sdk = struct.unpack_from('<ii', sd, attr_off)
                attr_off += 8
                if (
                    sd_min_sdk != outer_min_sdk
                    or sd_max_sdk != outer_max_sdk
                    or sd_min_sdk < 1
                    or sd_min_sdk > 31
                    or sd_max_sdk != 0x7FFFFFFF
                ):
                    return set()
            if attr_off + 4 > len(sd):
                return set()
            attrs_len = struct.unpack_from('<I', sd, attr_off)[0]
            a_pos = attr_off + 4
            a_end = a_pos + attrs_len
            if a_end > len(sd) or (a_end != len(sd) and not (a_end + 4 == len(sd) and sd[a_end:] == b'\x00\x00\x00\x00')):
                return set()
            while a_pos < a_end:
                if a_pos + 4 > a_end:
                    return set()
                a_item_len = struct.unpack_from('<I', sd, a_pos)[0]
                a_pos += 4
                if a_item_len < 4 or a_pos + a_item_len > a_end:
                    return set()
                attr_id = struct.unpack_from('<I', sd, a_pos)[0]
                attr_val = sd[a_pos + 4:a_pos + a_item_len]
                a_pos += a_item_len
                if attr_id == _APK_STRIPPING_ATTR_ID:
                    if len(attr_val) != 4:
                        return set()
                    strip_ver = struct.unpack_from('<I', attr_val, 0)[0]
                    if pair_id == _APK_SIG_SCHEME_V2_ID:
                        expected_stripping_versions.add(strip_ver)
                    elif pair_id == _APK_SIG_SCHEME_V3_ID and strip_ver > 3:
                        return set()
                elif pair_id == _APK_SIG_SCHEME_V3_ID and attr_id in (
                    _APK_V3_PROOF_OF_ROTATION_ATTR_ID,
                    _APK_V3_ROTATION_MIN_SDK_ATTR_ID,
                ):
                    return set()

            # Load X.509 cert[0] and verify its SubjectPublicKeyInfo matches signer.public_key
            try:
                cert_obj = x509.load_der_x509_certificate(signer_certs[0])
                pub_key = cert_obj.public_key()
                cert_spki = pub_key.public_bytes(
                    encoding=serialization.Encoding.DER,
                    format=serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            except Exception:
                return set()
            if cert_spki != spki_der:
                return set()

            sig_pairs = _parse_len_prefixed_pairs(sigs_raw)
            digest_pairs = _parse_len_prefixed_pairs(digests_raw)
            if not sig_pairs or not digest_pairs:
                return set()
            sig_algs = [alg for alg, _ in sig_pairs]
            digest_algs = [alg for alg, _ in digest_pairs]
            if sig_algs != digest_algs or len(set(sig_algs)) != len(sig_algs):
                return set()

            supported_sigs = [p for p in sig_pairs if p[0] in _V2_ALG_RANK]
            if not supported_sigs:
                return set()
            best_alg, best_sig = max(supported_sigs, key=lambda p: _V2_ALG_RANK[p[0]])
            verified_hash_name = _verify_v2_v3_signature(pub_key, best_alg, best_sig, sd)
            if verified_hash_name is None:
                return set()

            # Verify content digest over ZIP sections 1, 3, and 4 matches signed_data.digests
            matching_digests = [d for alg, d in digest_pairs if alg == best_alg]
            if len(matching_digests) != 1:
                return set()
            if verified_hash_name not in computed_digests:
                computed_digests[verified_hash_name] = _apk_v2_chunked_digest(
                    apk_bytes, block_start, cd_offset, eocd_pos, verified_hash_name,
                )
            if matching_digests[0] != computed_digests[verified_hash_name]:
                return set()

            certs.add(hashlib.sha256(signer_certs[0]).hexdigest())
    if not saw_v2_v3:
        return None
    if 3 in expected_stripping_versions and _APK_SIG_SCHEME_V3_ID not in seen_scheme_ids:
        return set()
    if any(v > 3 for v in expected_stripping_versions):
        return set()
    return certs


def _no_reparse_chain(path: Path) -> bool:
    raw = str(path)
    if raw.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')):
        return False
    p = path if path.is_absolute() else (Path.cwd() / path)
    if '..' in p.parts:
        return False
    for cur in (*reversed(p.parents), p):
        try:
            info = cur.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if _is_reparse_or_link(info):
            return False
    return True


def resolve_expected_signer(ota_dir: Path | None = None) -> str:
    """Resolve expected OTA signer SHA-256 from env or gitignored .private/ota-signer.sha256."""
    env_val = os.environ.get('HERMES_OTA_SIGNER_SHA256', '').strip().lower()
    if HEX64.fullmatch(env_val):
        return env_val
    candidates: list[Path] = []
    default_ota_resolved = DEFAULT_OTA_DIR.resolve()
    allow_repo_default = ota_dir is None
    if ota_dir is not None:
        raw_ota = Path(ota_dir)
        if _no_reparse_chain(raw_ota):
            resolved = raw_ota.resolve()
            candidates.append(resolved.parent / 'ota-signer.sha256')
            if resolved == default_ota_resolved:
                allow_repo_default = True
                if len(resolved.parents) >= 2:
                    candidates.append(resolved.parents[1] / '.private' / 'ota-signer.sha256')
    if allow_repo_default:
        candidates.append(Path(__file__).resolve().parents[3] / '.private' / 'ota-signer.sha256')
    for candidate in candidates:
        try:
            if not _no_reparse_chain(candidate):
                continue
            if candidate.is_file() and not candidate.is_symlink():
                with candidate.open('rb') as stream:
                    st = os.fstat(stream.fileno())
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 256:
                        continue
                    raw_bytes = stream.read(257)
                if len(raw_bytes) > 256:
                    continue
                raw = raw_bytes.decode('utf-8').strip().lower()
                if HEX64.fullmatch(raw):
                    return raw
        except (OSError, UnicodeError):
            continue
    default_signer = DEFAULT_RELEASE_SIGNER_SHA256.strip().lower()
    if HEX64.fullmatch(default_signer):
        return default_signer
    return ''


def resolve_github_updates_repo(configured: str | None = None) -> str:
    """Resolve optional GitHub Releases owner/repo slug (empty before public release)."""
    for raw in (configured, os.environ.get('HERMES_GITHUB_UPDATES_REPO', ''), DEFAULT_GITHUB_UPDATES_REPO):
        if isinstance(raw, str):
            cand = raw.strip()
            if cand and SAFE_GITHUB_REPO.fullmatch(cand):
                return cand
    return ''


def _is_allowed_github_url(url: str) -> bool:
    if not isinstance(url, str) or not url or len(url) > 2048:
        return False
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https':
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        if parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    host = (parsed.hostname or '').lower()
    return host in ALLOWED_GITHUB_HOSTS


def _https_get_bounded(url: str, max_bytes: int, *, timeout: float = 15.0) -> bytes:
    """Strict HTTPS GET restricted to official GitHub release hosts with bounded size and redirect checks."""
    import httpx

    current = url
    headers = {
        'User-Agent': 'HermesMobileBridge/0.5',
        'Accept': 'application/vnd.github+json' if urllib.parse.urlsplit(url).hostname == 'api.github.com' else 'application/octet-stream',
    }
    with httpx.Client(timeout=timeout, follow_redirects=False, verify=True) as client:
        for _ in range(5):
            if not _is_allowed_github_url(current):
                raise ValueError('disallowed github update url')
            with client.stream('GET', current, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get('location', '').strip()
                    if not loc:
                        raise ValueError('empty redirect location')
                    next_url = urllib.parse.urljoin(current, loc)
                    if not _is_allowed_github_url(next_url):
                        raise ValueError('disallowed github redirect host')
                    current = next_url
                    headers = {'User-Agent': 'HermesMobileBridge/0.5', 'Accept': '*/*'}
                    continue
                if resp.status_code != 200:
                    raise ValueError(f'github http {resp.status_code}')
                buf = bytearray()
                for chunk in resp.iter_bytes(65536):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError('github response exceeds maximum size')
                return bytes(buf)
    raise ValueError('too many redirects')


def _validate_manifest_dict(
    raw: object,
    *,
    expected_package_id: str,
    expected_signer_sha256: str,
) -> dict | None:
    if not isinstance(raw, dict):
        return None
    schema_version = raw.get('schema_version')
    package_id = raw.get('package_id')
    version_code = raw.get('version_code')
    version_name = raw.get('version_name')
    apk_filename = raw.get('apk_filename')
    apk_sha256 = raw.get('apk_sha256')
    apk_size = raw.get('apk_size')
    signer_sha256 = raw.get('signer_sha256')
    release_notes = raw.get('release_notes', '')
    published_at = raw.get('published_at', '')

    if (
        not expected_signer_sha256
        or type(schema_version) is not int
        or schema_version != 1
        or package_id != expected_package_id
        or type(version_code) is not int
        or version_code < 1
        or not isinstance(version_name, str)
        or not 1 <= len(version_name) <= 64
        or not isinstance(apk_filename, str)
        or not SAFE_APK_NAME.fullmatch(apk_filename)
        or not isinstance(apk_sha256, str)
        or not HEX64.fullmatch(apk_sha256.lower())
        or type(apk_size) is not int
        or not 1 <= apk_size <= MAX_APK_BYTES
        or not isinstance(signer_sha256, str)
        or signer_sha256.lower() != expected_signer_sha256
        or not isinstance(release_notes, str)
        or len(release_notes) > 2000
        or not isinstance(published_at, str)
        or len(published_at) > 64
    ):
        return None
    return {
        'available': True,
        'schema_version': 1,
        'package_id': package_id,
        'version_code': version_code,
        'version_name': version_name,
        'apk_filename': apk_filename,
        'apk_sha256': apk_sha256.lower(),
        'apk_size': apk_size,
        'signer_sha256': expected_signer_sha256,
        'release_notes': release_notes,
        'published_at': published_at,
    }


def resolve_expected_package_id(ota_dir: Path | None = None) -> str:
    """Resolve expected OTA package ID from env, ota_dir.parent/ota-package-id, or default."""
    env_val = os.environ.get('HERMES_OTA_PACKAGE_ID', '').strip()
    if env_val:
        return env_val if SAFE_PACKAGE_ID.fullmatch(env_val) else ''
    if ota_dir is not None:
        raw_ota = Path(ota_dir)
        if _no_reparse_chain(raw_ota):
            candidate = raw_ota.resolve().parent / 'ota-package-id'
            try:
                if _no_reparse_chain(candidate) and candidate.is_file() and not candidate.is_symlink():
                    with candidate.open('rb') as stream:
                        st = os.fstat(stream.fileno())
                        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= 256:
                            raw_bytes = stream.read(257)
                            if len(raw_bytes) <= 256:
                                raw = raw_bytes.decode('utf-8').strip()
                                if SAFE_PACKAGE_ID.fullmatch(raw):
                                    return raw
            except (OSError, UnicodeError):
                pass
    return DEFAULT_PACKAGE_ID


def _is_reparse_or_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _is_safe_regular_file(path: Path, root: Path) -> bool:
    try:
        resolved_root = root.resolve()
        if '..' in path.parts:
            return False
        abs_path = path if path.is_absolute() else (resolved_root / path)
        if not abs_path.resolve().is_relative_to(resolved_root):
            return False
        # Walk every component from root down to the target file.
        rel = abs_path.relative_to(resolved_root)
        cur = resolved_root
        for part in (None, *rel.parts):
            if part is not None:
                cur = cur / part
            info = cur.lstat()
            if _is_reparse_or_link(info):
                return False
        info = abs_path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    except (OSError, ValueError):
        return False


def _pairs_no_duplicates(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate manifest key')
        result[key] = value
    return result


def inspect_ota_manifest_state(ota_dir: Path) -> tuple[str, int | None, str | None, str | None]:
    """Inspect existing manifest.json under ota_publish_lock without trusting unverified remote data.

    Returns ('missing', None, None, None) when absent,
    ('valid', version_code, apk_sha256, apk_filename) when readable and structurally valid,
    or ('error', None, None, None) on any IO/reparse/parse/schema error.
    """
    manifest_path = ota_dir / 'manifest.json'
    try:
        m_info = manifest_path.lstat()
    except FileNotFoundError:
        return 'missing', None, None, None
    except OSError:
        return 'error', None, None, None
    if _is_reparse_or_link(m_info) or not _is_safe_regular_file(manifest_path, ota_dir):
        return 'error', None, None, None
    try:
        with manifest_path.open('rb') as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_MANIFEST_BYTES:
                return 'error', None, None, None
            raw_bytes = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw_bytes) > MAX_MANIFEST_BYTES:
            return 'error', None, None, None
        raw = json.loads(raw_bytes.decode('utf-8'), object_pairs_hook=_pairs_no_duplicates)
    except (OSError, UnicodeError, ValueError):
        return 'error', None, None, None
    if not isinstance(raw, dict):
        return 'error', None, None, None
    schema_version = raw.get('schema_version')
    package_id = raw.get('package_id')
    vc = raw.get('version_code')
    version_name = raw.get('version_name')
    fname = raw.get('apk_filename')
    sha = raw.get('apk_sha256')
    apk_size = raw.get('apk_size')
    signer = raw.get('signer_sha256')
    release_notes = raw.get('release_notes', '')
    published_at = raw.get('published_at', '')
    if (
        type(schema_version) is not int
        or schema_version != 1
        or not isinstance(package_id, str)
        or not SAFE_PACKAGE_ID.fullmatch(package_id)
        or type(vc) is not int
        or vc < 1
        or not isinstance(version_name, str)
        or not 1 <= len(version_name) <= 64
        or not isinstance(fname, str)
        or not SAFE_APK_NAME.fullmatch(fname)
        or not isinstance(sha, str)
        or not HEX64.fullmatch(sha.lower())
        or type(apk_size) is not int
        or not 1 <= apk_size <= MAX_APK_BYTES
        or not isinstance(signer, str)
        or not HEX64.fullmatch(signer.lower())
        or not isinstance(release_notes, str)
        or len(release_notes) > 2000
        or not isinstance(published_at, str)
        or len(published_at) > 64
    ):
        return 'error', None, None, None
    return 'valid', vc, sha.lower(), fname


def _restore_without_overwrite(src: Path, dst: Path) -> bool:
    """Restore isolated file back to dst without overwriting any replacement created at dst."""
    try:
        if os.name == 'nt':
            # On Windows os.rename raises FileExistsError when dst already exists (never overwrites).
            os.rename(src, dst)
        else:
            # On POSIX os.link raises FileExistsError when dst already exists (never overwrites).
            os.link(src, dst)
            src.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def safe_unlink_verified_apk(ota_dir: Path, filename: str, expected_sha256: str, *, keep_path: Path) -> bool:
    """Unlink a superseded managed APK ONLY after isolating it under a unique name and verifying identity + SHA-256."""
    if not isinstance(filename, str) or not SAFE_APK_NAME.fullmatch(filename):
        return False
    if not isinstance(expected_sha256, str) or not HEX64.fullmatch(expected_sha256.lower()):
        return False
    prev_path = ota_dir / filename
    if not _is_safe_regular_file(prev_path, ota_dir):
        return False
    isolated: Path | None = None
    deleted = False
    try:
        prev_st = prev_path.lstat()
        keep_st = keep_path.lstat()
        orig_id = (prev_st.st_dev, prev_st.st_ino)
        keep_id = (keep_st.st_dev, keep_st.st_ino)
        if orig_id == keep_id:
            return False
        isolated = ota_dir / f'.unlink.{os.getpid()}.{secrets.token_hex(4)}.tmp'
        os.replace(prev_path, isolated)
        iso_st = isolated.lstat()
        if (
            _is_reparse_or_link(iso_st)
            or not stat.S_ISREG(iso_st.st_mode)
            or iso_st.st_nlink != 1
            or iso_st.st_size > MAX_APK_BYTES
            or (iso_st.st_dev, iso_st.st_ino) != orig_id
            or (iso_st.st_dev, iso_st.st_ino) == keep_id
        ):
            return False
        hasher = hashlib.sha256()
        total = 0
        with isolated.open('rb') as stream:
            f_st = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(f_st.st_mode)
                or f_st.st_nlink != 1
                or f_st.st_size > MAX_APK_BYTES
                or (f_st.st_dev, f_st.st_ino) != orig_id
            ):
                return False
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_APK_BYTES:
                    return False
                hasher.update(chunk)
        if hasher.hexdigest() != expected_sha256.lower():
            return False
        isolated.unlink(missing_ok=True)
        deleted = True
        return True
    except OSError:
        return False
    finally:
        if isolated is not None and not deleted and isolated.exists():
            _restore_without_overwrite(isolated, prev_path)


class AppUpdateStore:
    """Fail-closed OTA release verifier backed by .private/ota/ with optional GitHub Releases sync."""

    def __init__(
        self,
        ota_dir: Path,
        *,
        expected_package_id: str | None = None,
        expected_signer_sha256: str | None = None,
        github_repo: str | None = None,
        check_github_updates: bool = True,
        github_fetcher: Callable[[str, int], bytes] | None = None,
    ):
        self._ota_dir_raw = Path(ota_dir)
        self._ota_dir = self._ota_dir_raw.resolve() if _no_reparse_chain(self._ota_dir_raw) else None
        self._explicit_package = isinstance(expected_package_id, str) and bool(expected_package_id.strip())
        self._explicit_signer = isinstance(expected_signer_sha256, str)
        resolved_package = (
            expected_package_id.strip()
            if self._explicit_package
            else resolve_expected_package_id(self._ota_dir_raw)
        )
        self._expected_package_id = resolved_package if SAFE_PACKAGE_ID.fullmatch(resolved_package) else ''
        resolved_signer = (
            expected_signer_sha256.strip().lower()
            if self._explicit_signer
            else resolve_expected_signer(self._ota_dir_raw)
        )
        self._expected_signer_sha256 = resolved_signer if HEX64.fullmatch(resolved_signer) else ''
        self._check_github_updates = bool(check_github_updates)
        self.github_repo = resolve_github_updates_repo(github_repo) if self._check_github_updates else ''
        self._github_fetcher = github_fetcher
        self._lock = threading.Lock()
        self._github_fetch_lock = threading.Lock()
        self._stage_lock = threading.Lock()
        self._hash_cache: tuple[str, int, int, int, str, str] | None = None
        self._remote_checked_at: float = 0.0
        self._remote_ttl: float = 0.0
        self._remote_meta: dict | None = None
        self._remote_apk_url: str | None = None
        self._remote_trust_key: tuple[str, str] | None = None
        self._remote_error: str | None = None

    def _clear_trust_caches_locked(self) -> None:
        self._hash_cache = None
        self._remote_checked_at = 0.0
        self._remote_ttl = 0.0
        self._remote_meta = None
        self._remote_apk_url = None
        self._remote_trust_key = None
        self._remote_error = None

    @property
    def expected_package_id(self) -> str:
        with self._lock:
            return self._expected_package_id

    @expected_package_id.setter
    def expected_package_id(self, value: str) -> None:
        raw = value.strip() if isinstance(value, str) else ''
        normalized = raw if SAFE_PACKAGE_ID.fullmatch(raw) else ''
        with self._lock:
            self._explicit_package = True
            if normalized != self._expected_package_id:
                self._expected_package_id = normalized
                self._clear_trust_caches_locked()

    @property
    def expected_signer_sha256(self) -> str:
        with self._lock:
            return self._expected_signer_sha256

    @expected_signer_sha256.setter
    def expected_signer_sha256(self, value: str) -> None:
        raw = value.strip().lower() if isinstance(value, str) else ''
        normalized = raw if HEX64.fullmatch(raw) else ''
        with self._lock:
            self._explicit_signer = True
            if normalized != self._expected_signer_sha256:
                self._expected_signer_sha256 = normalized
                self._clear_trust_caches_locked()

    def _refresh_dynamic_trust(self) -> None:
        with self._lock:
            exp_pkg = self._explicit_package
            exp_sig = self._explicit_signer
        if exp_pkg and exp_sig:
            return
        next_pkg = None
        next_sig = None
        if not exp_pkg:
            pkg = resolve_expected_package_id(self._ota_dir_raw)
            next_pkg = pkg if SAFE_PACKAGE_ID.fullmatch(pkg) else ''
        if not exp_sig:
            sig = resolve_expected_signer(self._ota_dir_raw)
            next_sig = sig if HEX64.fullmatch(sig) else ''
        with self._lock:
            changed = False
            if not self._explicit_package and next_pkg is not None and next_pkg != self._expected_package_id:
                self._expected_package_id = next_pkg
                changed = True
            if not self._explicit_signer and next_sig is not None and next_sig != self._expected_signer_sha256:
                self._expected_signer_sha256 = next_sig
                changed = True
            if changed:
                self._clear_trust_caches_locked()

    def configure_github(self, *, repo: str | None = None, enabled: bool = True) -> None:
        with self._lock:
            self._check_github_updates = bool(enabled)
            self.github_repo = resolve_github_updates_repo(repo) if self._check_github_updates else ''
            self._remote_checked_at = 0.0
            self._remote_ttl = 0.0
            self._remote_meta = None
            self._remote_apk_url = None
            self._remote_trust_key = None
            self._remote_error = None

    def _fetch_github_bytes(self, url: str, max_bytes: int) -> bytes:
        if not _is_allowed_github_url(url):
            raise ValueError('disallowed github update url')
        if self._github_fetcher is not None:
            data = self._github_fetcher(url, max_bytes)
            if not isinstance(data, (bytes, bytearray)) or len(data) > max_bytes:
                raise ValueError('github response exceeds maximum size')
            return bytes(data)
        return _https_get_bounded(url, max_bytes)

    def _invalid(self) -> dict:
        return {
            'available': False,
            'package_id': self.expected_package_id,
            'error': 'INVALID_RELEASE',
        }

    def _sha256_for_apk(self, apk_path: Path, filename: str) -> tuple[int, str, str, str, int]:
        st = apk_path.stat()
        key = (filename, st.st_ino, st.st_size, st.st_mtime_ns)
        with self._lock:
            cached = self._hash_cache
            if cached is not None and cached[:4] == key:
                return st.st_size, cached[4], cached[5], cached[6], cached[7]
        with apk_path.open('rb') as stream:
            data = stream.read(MAX_APK_BYTES + 1)
        if len(data) > MAX_APK_BYTES:
            raise ValueError('apk exceeds maximum size')
        if len(data) < 4 or data[:4] != ZIP_MAGIC or len(data) != st.st_size:
            raise ValueError('invalid apk binary')
        embedded_signers = extract_apk_v2_v3_signer_sha256(data)
        if not embedded_signers or len(embedded_signers) != 1:
            raise ValueError('invalid apk signing block')
        single_signer = next(iter(embedded_signers))
        if self.expected_signer_sha256 and single_signer != self.expected_signer_sha256:
            raise ValueError('apk signer mismatch')
        axml_meta = extract_apk_manifest_metadata(data)
        if axml_meta is None:
            raise ValueError('invalid apk binary manifest')
        apk_pkg, apk_vc = axml_meta
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            self._hash_cache = (*key, digest, single_signer, apk_pkg, apk_vc)
        return len(data), digest, single_signer, apk_pkg, apk_vc

    def _local_latest(self) -> dict:
        self._refresh_dynamic_trust()
        if not self.expected_package_id or not SAFE_PACKAGE_ID.fullmatch(self.expected_package_id):
            return self._invalid()
        if not _no_reparse_chain(self._ota_dir_raw):
            return self._invalid()
        ota_dir = self._ota_dir if self._ota_dir is not None else self._ota_dir_raw.resolve()
        self._ota_dir = ota_dir
        if not ota_dir.is_dir():
            return {'available': False, 'package_id': self.expected_package_id}
        manifest_path = ota_dir / 'manifest.json'
        try:
            m_info = manifest_path.lstat()
        except FileNotFoundError:
            return {'available': False, 'package_id': self.expected_package_id}
        except OSError:
            return self._invalid()
        if _is_reparse_or_link(m_info) or not _is_safe_regular_file(manifest_path, ota_dir):
            return self._invalid()
        try:
            with manifest_path.open('rb') as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_MANIFEST_BYTES:
                    return self._invalid()
                raw_bytes = stream.read(MAX_MANIFEST_BYTES + 1)
            if len(raw_bytes) > MAX_MANIFEST_BYTES:
                return self._invalid()
            raw = json.loads(
                raw_bytes.decode('utf-8'),
                object_pairs_hook=_pairs_no_duplicates,
            )
        except (OSError, UnicodeError, ValueError):
            return self._invalid()

        validated = _validate_manifest_dict(
            raw,
            expected_package_id=self.expected_package_id,
            expected_signer_sha256=self.expected_signer_sha256,
        )
        if validated is None:
            return self._invalid()

        apk_path = self._ota_dir / validated['apk_filename']
        if not _is_safe_regular_file(apk_path, self._ota_dir):
            return self._invalid()
        try:
            actual_size, actual_sha, actual_signer, actual_pkg, actual_vc = self._sha256_for_apk(apk_path, validated['apk_filename'])
        except (OSError, ValueError):
            return self._invalid()

        if (
            actual_size != validated['apk_size']
            or actual_sha != validated['apk_sha256']
            or actual_signer != self.expected_signer_sha256
            or actual_pkg != self.expected_package_id
            or actual_vc != validated['version_code']
        ):
            return self._invalid()
        return validated

    def _github_latest(self) -> tuple[dict | None, str | None]:
        self._refresh_dynamic_trust()
        with self._lock:
            repo = self.github_repo
            enabled = self._check_github_updates
            exp_pkg = self._expected_package_id
            exp_sig = self._expected_signer_sha256
            trust_key = (exp_pkg, exp_sig)
            if not enabled or not repo or not exp_sig or not exp_pkg:
                return None, None
            now = time.monotonic()
            if (
                self._remote_checked_at > 0.0
                and now - self._remote_checked_at < self._remote_ttl
                and self._remote_trust_key == trust_key
            ):
                return (dict(self._remote_meta) if self._remote_meta is not None else None), self._remote_apk_url

        with self._github_fetch_lock:
            with self._lock:
                repo = self.github_repo
                enabled = self._check_github_updates
                exp_pkg = self._expected_package_id
                exp_sig = self._expected_signer_sha256
                trust_key = (exp_pkg, exp_sig)
                if not enabled or not repo or not exp_sig or not exp_pkg:
                    return None, None
                now = time.monotonic()
                if (
                    self._remote_checked_at > 0.0
                    and now - self._remote_checked_at < self._remote_ttl
                    and self._remote_trust_key == trust_key
                ):
                    return (dict(self._remote_meta) if self._remote_meta is not None else None), self._remote_apk_url

            meta: dict | None = None
            apk_url: str | None = None
            ttl = GITHUB_ERROR_BACKOFF_SECONDS
            try:
                rel_raw = self._fetch_github_bytes(
                    f'https://api.github.com/repos/{repo}/releases/latest',
                    MAX_GITHUB_API_BYTES,
                )
                rel_obj = json.loads(rel_raw.decode('utf-8'))
                assets = rel_obj.get('assets') if isinstance(rel_obj, dict) else None
                if isinstance(assets, list):
                    manifest_url = None
                    assets_by_name: dict[str, dict] = {}
                    for asset in assets:
                        if not isinstance(asset, dict):
                            continue
                        name = asset.get('name')
                        dl = asset.get('browser_download_url')
                        if isinstance(name, str) and isinstance(dl, str) and _is_allowed_github_url(dl):
                            assets_by_name[name] = asset
                            if name == 'manifest.json':
                                manifest_url = dl
                    if manifest_url is not None:
                        man_bytes = self._fetch_github_bytes(manifest_url, MAX_MANIFEST_BYTES)
                        man_obj = json.loads(man_bytes.decode('utf-8'), object_pairs_hook=_pairs_no_duplicates)
                        validated = _validate_manifest_dict(
                            man_obj,
                            expected_package_id=exp_pkg,
                            expected_signer_sha256=exp_sig,
                        )
                        if validated is not None:
                            apk_asset = assets_by_name.get(validated['apk_filename'])
                            if apk_asset is not None:
                                asset_size = apk_asset.get('size')
                                if asset_size is None or asset_size == validated['apk_size']:
                                    meta = validated
                                    apk_url = str(apk_asset['browser_download_url'])
                ttl = GITHUB_POLL_TTL_SECONDS
                remote_err = None
            except Exception:
                meta = None
                apk_url = None
                ttl = GITHUB_ERROR_BACKOFF_SECONDS
                remote_err = 'REMOTE_CHECK_FAILED'

            with self._lock:
                still_matching = (
                    self._check_github_updates
                    and self.github_repo == repo
                    and (self._expected_package_id, self._expected_signer_sha256) == trust_key
                )
                if still_matching:
                    self._remote_checked_at = time.monotonic()
                    self._remote_ttl = ttl
                    self._remote_meta = dict(meta) if meta is not None else None
                    self._remote_apk_url = apk_url
                    self._remote_trust_key = trust_key
                    self._remote_error = remote_err
            if not still_matching:
                return None, None
            return (dict(meta) if meta is not None else None), apk_url

    def _stage_verified_apk(self, meta: dict, data: bytes) -> None:
        if not _no_reparse_chain(self._ota_dir_raw):
            return
        with ota_publish_lock(self._ota_dir_raw) as ota_dir:
            self._ota_dir = ota_dir
            cur_state, cur_vc, cur_sha, cur_fname = inspect_ota_manifest_state(ota_dir)
            prev_apk_name: str | None = None
            prev_apk_sha: str | None = None
            if cur_state == 'error':
                return
            if cur_state == 'valid' and cur_vc is not None:
                cand_vc = int(meta['version_code'])
                cand_sha = str(meta['apk_sha256']).lower()
                if cur_vc > cand_vc:
                    return
                if cur_vc == cand_vc and cur_sha != cand_sha:
                    return
                if isinstance(cur_fname, str) and SAFE_APK_NAME.fullmatch(cur_fname) and isinstance(cur_sha, str):
                    prev_apk_name = cur_fname
                    prev_apk_sha = cur_sha

            staged_name = managed_apk_filename(meta['version_name'], int(meta['version_code']), meta['apk_sha256'])
            apk_target = ota_dir / staged_name
            man_target = ota_dir / 'manifest.json'
            suffix = f'.{os.getpid()}.{secrets.token_hex(4)}.tmp'
            apk_tmp = ota_dir / f'.{staged_name}{suffix}'
            man_tmp = ota_dir / f'.manifest.json{suffix}'
            manifest_payload = {
                'schema_version': 1,
                'package_id': meta['package_id'],
                'version_code': meta['version_code'],
                'version_name': meta['version_name'],
                'apk_filename': staged_name,
                'apk_sha256': meta['apk_sha256'],
                'apk_size': meta['apk_size'],
                'signer_sha256': meta['signer_sha256'],
                'release_notes': meta.get('release_notes', ''),
                'published_at': meta.get('published_at', ''),
            }
            try:
                target_valid = False
                if _is_safe_regular_file(apk_target, ota_dir):
                    try:
                        if apk_target.stat().st_size == len(data):
                            with apk_target.open('rb') as existing_h:
                                existing_bytes = existing_h.read(len(data) + 1)
                            if (
                                len(existing_bytes) == len(data)
                                and hashlib.sha256(existing_bytes).hexdigest() == meta['apk_sha256']
                            ):
                                target_valid = True
                    except OSError:
                        target_valid = False
                if not target_valid:
                    with apk_tmp.open('xb') as h:
                        h.write(data)
                        h.flush()
                        os.fsync(h.fileno())
                    os.replace(apk_tmp, apk_target)
                with man_tmp.open('xb') as h:
                    h.write(json.dumps(manifest_payload, ensure_ascii=False, indent=2).encode('utf-8'))
                    h.flush()
                    os.fsync(h.fileno())
                os.replace(man_tmp, man_target)
                if prev_apk_name and prev_apk_sha:
                    safe_unlink_verified_apk(ota_dir, prev_apk_name, prev_apk_sha, keep_path=apk_target)
            finally:
                apk_tmp.unlink(missing_ok=True)
                man_tmp.unlink(missing_ok=True)

    def latest(self) -> dict:
        local = self._local_latest()
        if local.get('error'):
            return local
        trust_before = (self.expected_package_id, self.expected_signer_sha256)
        remote, _apk_url = self._github_latest()
        if (self.expected_package_id, self.expected_signer_sha256) != trust_before:
            local = self._local_latest()
            if local.get('error'):
                return local
        if remote is not None:
            if local.get('available') and local['version_code'] >= remote['version_code']:
                return local
            return remote
        with self._lock:
            remote_configured = bool(
                self._check_github_updates
                and self.github_repo
                and self._expected_signer_sha256
                and self._expected_package_id
            )
            remote_err = self._remote_error if remote_configured else None
        if local.get('available'):
            # A verified local package is still usable, but proves nothing about remote freshness.
            return {**local, 'remote_check_failed': True} if remote_err else local
        if remote_err:
            return {
                'available': False,
                'package_id': self.expected_package_id,
                'error': remote_err,
            }
        return {
            'available': False,
            'package_id': self.expected_package_id,
            'reason': 'NO_PACKAGE_PUBLISHED' if remote_configured else 'NO_SOURCE_CONFIGURED',
        }

    def read_apk(self, expected_sha256: str | None = None) -> tuple[dict, bytes]:
        local = self._local_latest()
        if local.get('error'):
            raise ValueError('UPDATE_INTEGRITY_FAILED')
        normalized: str | None = None
        if expected_sha256 is not None:
            normalized = expected_sha256.strip().lower()
            if not HEX64.fullmatch(normalized):
                raise ValueError('VERSION_MISMATCH')
        if normalized is not None and local.get('available') and local.get('apk_sha256') == normalized:
            meta = local
            use_local = True
            remote_url = None
        else:
            remote, remote_url = self._github_latest()
            if local.get('available') and (remote is None or local['version_code'] >= remote['version_code']):
                meta = local
                use_local = True
            elif remote is not None:
                meta = remote
                use_local = bool(local.get('available') and local.get('apk_sha256') == remote['apk_sha256'])
            else:
                raise FileNotFoundError('UPDATE_NOT_AVAILABLE')
            if normalized is not None and normalized != meta['apk_sha256']:
                raise ValueError('VERSION_MISMATCH')

        if use_local:
            apk_path = self._ota_dir / meta['apk_filename']
            if not _is_safe_regular_file(apk_path, self._ota_dir):
                raise ValueError('UPDATE_INTEGRITY_FAILED')
            with apk_path.open('rb') as handle:
                data = handle.read(MAX_APK_BYTES + 1)
        else:
            if not remote_url:
                raise FileNotFoundError('UPDATE_NOT_AVAILABLE')
            with self._stage_lock:
                # Re-check local in case another concurrent request already staged this exact release.
                local_now = self._local_latest()
                if local_now.get('available') and local_now.get('apk_sha256') == meta['apk_sha256']:
                    apk_path = self._ota_dir / local_now['apk_filename']
                    if not _is_safe_regular_file(apk_path, self._ota_dir):
                        raise ValueError('UPDATE_INTEGRITY_FAILED')
                    with apk_path.open('rb') as handle:
                        data = handle.read(MAX_APK_BYTES + 1)
                    use_local = True
                else:
                    try:
                        data = self._fetch_github_bytes(remote_url, MAX_APK_BYTES)
                    except Exception as exc:
                        raise ValueError('UPDATE_INTEGRITY_FAILED') from exc
                    if (
                        len(data) != meta['apk_size']
                        or len(data) > MAX_APK_BYTES
                        or data[:4] != ZIP_MAGIC
                        or hashlib.sha256(data).hexdigest() != meta['apk_sha256']
                    ):
                        raise ValueError('UPDATE_INTEGRITY_FAILED')
                    embedded_signers = extract_apk_v2_v3_signer_sha256(data)
                    if not embedded_signers or len(embedded_signers) != 1 or next(iter(embedded_signers)) != self.expected_signer_sha256:
                        raise ValueError('UPDATE_INTEGRITY_FAILED')
                    if extract_apk_manifest_metadata(data) != (self.expected_package_id, meta['version_code']):
                        raise ValueError('UPDATE_INTEGRITY_FAILED')
                    try:
                        self._stage_verified_apk(meta, data)
                    except OSError:
                        pass
                    return meta, data

        if (
            len(data) != meta['apk_size']
            or len(data) > MAX_APK_BYTES
            or data[:4] != ZIP_MAGIC
            or hashlib.sha256(data).hexdigest() != meta['apk_sha256']
        ):
            raise ValueError('UPDATE_INTEGRITY_FAILED')
        embedded_signers = extract_apk_v2_v3_signer_sha256(data)
        if not embedded_signers or len(embedded_signers) != 1 or next(iter(embedded_signers)) != self.expected_signer_sha256:
            raise ValueError('UPDATE_INTEGRITY_FAILED')
        if extract_apk_manifest_metadata(data) != (self.expected_package_id, meta['version_code']):
            raise ValueError('UPDATE_INTEGRITY_FAILED')
        return meta, data
