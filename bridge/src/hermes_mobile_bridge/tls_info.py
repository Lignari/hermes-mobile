"""Pure-stdlib, symlink-safe X.509 PEM/DER certificate expiry reader for Bridge PC health."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

_MAX_CERT_BYTES = 262_144
_PEM_CERT_RE = re.compile(
    r'-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END CERTIFICATE-----'
)


def _is_reparse_or_link(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _has_reparse_in_chain(path: Path) -> bool:
    raw = str(path)
    if raw.replace('/', '\\').startswith(('\\\\', '\\\\?\\', '\\\\.\\')):
        return True
    for part in (*reversed(path.parents), path):
        if part == Path(part.anchor):
            continue
        if _is_reparse_or_link(part):
            return True
    return False


def _der_read_tlv(data: bytes, offset: int) -> tuple[int, int, int, int]:
    if offset >= len(data):
        raise ValueError('Truncated DER tag')
    tag = data[offset]
    pos = offset + 1
    if pos >= len(data):
        raise ValueError('Truncated DER length')
    first_len = data[pos]
    pos += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or pos + num_octets > len(data):
            raise ValueError('Invalid DER length')
        length = int.from_bytes(data[pos:pos + num_octets], 'big')
        pos += num_octets
    val_end = pos + length
    if val_end > len(data):
        raise ValueError('DER value exceeds buffer')
    return tag, pos, val_end, val_end


def _der_parse_time(tag: int, raw: bytes) -> dt.datetime:
    text = raw.decode('ascii')
    if tag == 0x17:  # UTCTime: YYMMDDHHMMSSZ
        if not text.endswith('Z') or len(text) != 13:
            raise ValueError('Invalid UTCTime')
        yy = int(text[0:2])
        year = 2000 + yy if yy < 50 else 1900 + yy
        return dt.datetime(
            year, int(text[2:4]), int(text[4:6]),
            int(text[6:8]), int(text[8:10]), int(text[10:12]),
            tzinfo=dt.UTC,
        )
    if tag == 0x18:  # GeneralizedTime: YYYYMMDDHHMMSSZ
        if not text.endswith('Z') or len(text) < 15:
            raise ValueError('Invalid GeneralizedTime')
        return dt.datetime(
            int(text[0:4]), int(text[4:6]), int(text[6:8]),
            int(text[8:10]), int(text[10:12]), int(text[12:14]),
            tzinfo=dt.UTC,
        )
    raise ValueError(f'Unexpected ASN.1 time tag: {tag:#x}')


def _read_regular_cert_bytes(cert_path: Path) -> bytes | None:
    if _has_reparse_in_chain(cert_path):
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(str(cert_path), flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size <= 0 or st.st_size > _MAX_CERT_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_CERT_BYTES:
                return None
            chunks.append(chunk)
        return b''.join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def inspect_tls_cert_detailed(
    cert_path: Path | str | None,
    *,
    warn_days: int = 30,
    now: dt.datetime | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Return ``(public_tls_meta, leaf_der_sha256)`` (fail-closed on any error)."""
    empty: dict[str, Any] = {
        'tls_cert_expires_at': None,
        'tls_cert_days_remaining': None,
        'tls_cert_warning': False,
    }
    if not cert_path:
        return empty, None
    try:
        path = Path(cert_path)
        if not path.is_absolute() or '..' in path.parts:
            return empty, None
        raw = _read_regular_cert_bytes(path)
        if not raw:
            return empty, None
        pem_text = raw.decode('ascii', errors='ignore')
        match = _PEM_CERT_RE.search(pem_text)
        if not match:
            return empty, None
        der = base64.b64decode(match.group(1), validate=False)
        leaf_sha = hashlib.sha256(der).hexdigest()
        tag, cert_start, _, _ = _der_read_tlv(der, 0)
        if tag != 0x30:
            return empty, None
        tbs_tag, tbs_start, _, _ = _der_read_tlv(der, cert_start)
        if tbs_tag != 0x30:
            return empty, None
        pos = tbs_start
        # Optional [0] EXPLICIT version
        t, _, _, nxt = _der_read_tlv(der, pos)
        if t == 0xA0:
            pos = nxt
        # serialNumber, signature, issuer
        for _ in range(3):
            _, _, _, pos = _der_read_tlv(der, pos)
        # validity ::= SEQUENCE { notBefore, notAfter }
        v_tag, v_start, _, _ = _der_read_tlv(der, pos)
        if v_tag != 0x30:
            return empty, None
        _, _, _, na_off = _der_read_tlv(der, v_start)
        na_tag, na_start, na_end, _ = _der_read_tlv(der, na_off)
        not_after = _der_parse_time(na_tag, der[na_start:na_end])
        ref_now = now if now is not None else dt.datetime.now(dt.UTC)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=dt.UTC)
        days_left = (not_after - ref_now).days
        return {
            'tls_cert_expires_at': not_after.isoformat(),
            'tls_cert_days_remaining': days_left,
            'tls_cert_warning': days_left < int(warn_days),
        }, leaf_sha
    except Exception:
        return empty, None


def inspect_tls_cert(
    cert_path: Path | str | None,
    *,
    warn_days: int = 30,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Return safe TLS certificate expiry fields (fail-closed to None/False on any error)."""
    meta, _ = inspect_tls_cert_detailed(cert_path, warn_days=warn_days, now=now)
    return meta


def reconcile_loaded_tls_cert(
    cert_path: Path | str | None,
    loaded_meta: dict[str, Any] | None,
    loaded_sha256: str | None,
    *,
    warn_days: int = 30,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Report expiry of the certificate actually served in memory, flagging disk renewals (M6)."""
    disk_meta, disk_sha = inspect_tls_cert_detailed(cert_path, warn_days=warn_days, now=now)
    if (
        isinstance(loaded_meta, dict)
        and isinstance(loaded_meta.get('tls_cert_expires_at'), str)
        and loaded_meta['tls_cert_expires_at']
        and isinstance(loaded_sha256, str)
        and loaded_sha256
    ):
        try:
            not_after = dt.datetime.fromisoformat(loaded_meta['tls_cert_expires_at'])
            if not_after.tzinfo is None:
                not_after = not_after.replace(tzinfo=dt.UTC)
            ref_now = now if now is not None else dt.datetime.now(dt.UTC)
            if ref_now.tzinfo is None:
                ref_now = ref_now.replace(tzinfo=dt.UTC)
            days_left = (not_after - ref_now).days
            return {
                'tls_cert_expires_at': not_after.isoformat(),
                'tls_cert_days_remaining': days_left,
                'tls_cert_warning': days_left < int(warn_days),
                'tls_cert_restart_required': bool(disk_sha and disk_sha != loaded_sha256),
            }
        except ValueError:
            pass
    return {
        **disk_meta,
        'tls_cert_restart_required': False,
    }
