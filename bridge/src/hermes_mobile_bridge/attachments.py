"""Clean attachment validation and staging for Hermes Mobile Bridge (Sprint C, PRD §7, FR-017/FR-019).

- Validates magic bytes and transfer limits strictly.
- NEVER unpacks or parses DOCX, XLSX, or ZIP contents: files are forwarded as clean attachments to Hermes on PC.
- Rejects path traversal, UNC, NUL bytes in text files, spoofed MIME types, and symlinks/reparse points.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import time
from pathlib import Path

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 4 * 1024 * 1024
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
STAGING_TTL_SECONDS = 24 * 60 * 60

IMAGE_MIMES = frozenset({'image/png', 'image/jpeg'})
PDF_MIME = 'application/pdf'
TEXT_MIMES = frozenset({'text/plain', 'text/markdown', 'text/csv', 'application/json'})
DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
ZIP_MIME = 'application/zip'
OFFICE_ZIP_MIMES = frozenset({ZIP_MIME, DOCX_MIME, XLSX_MIME})

SUPPORTED_MIMES = IMAGE_MIMES | {PDF_MIME} | TEXT_MIMES | OFFICE_ZIP_MIMES

_MIME_DEFAULT_EXT = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'application/pdf': '.pdf',
    'text/plain': '.txt',
    'text/markdown': '.md',
    'text/csv': '.csv',
    'application/json': '.json',
    ZIP_MIME: '.zip',
    DOCX_MIME: '.docx',
    XLSX_MIME: '.xlsx',
}

_ZIP_MAGICS = (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')
_WINDOWS_RESERVED_STEMS = frozenset({
    'con', 'prn', 'aux', 'nul',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
})


def normalize_mime(content_type: str | None) -> str:
    if not isinstance(content_type, str):
        return ''
    return content_type.split(';', 1)[0].strip().lower()


def sanitize_attachment_filename(raw: str | None, mime: str) -> str:
    default_ext = _MIME_DEFAULT_EXT.get(mime, '.bin')
    if not isinstance(raw, str) or not raw.strip():
        return 'zalacznik' + default_ext
    # Strip any path separators (Windows or POSIX) and UNC prefixes
    leaf = raw.replace('\\', '/').rsplit('/', 1)[-1].strip()
    leaf = re.sub(r'[\x00-\x1f\x7f]', '', leaf)
    while '..' in leaf:
        leaf = leaf.replace('..', '.')
    leaf = re.sub(r'[^A-Za-z0-9._-]', '_', leaf).strip('._')
    if not leaf:
        return 'zalacznik' + default_ext
    if '.' in leaf:
        stem, ext = leaf.rsplit('.', 1)
        stem = stem[:80].strip('._') or 'zalacznik'
        if stem.lower() in _WINDOWS_RESERVED_STEMS:
            stem = 'file_' + stem
        ext_clean = '.' + ext[:12].lower()
        if ext_clean != default_ext and not (mime == 'image/jpeg' and ext_clean in ('.jpg', '.jpeg')):
            ext_clean = default_ext
        return stem + ext_clean
    stem = leaf[:80]
    if stem.lower() in _WINDOWS_RESERVED_STEMS:
        stem = 'file_' + stem
    return stem + default_ext


MAX_ZIP_ENTRIES = 2000
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024

_OOXML_REQUIRED_PARTS: dict[str, tuple[str, ...]] = {
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ('[content_types].xml', 'word/document.xml'),
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ('[content_types].xml', 'xl/workbook.xml'),
    '.docx': ('[content_types].xml', 'word/document.xml'),
    '.xlsx': ('[content_types].xml', 'xl/workbook.xml'),
    '.pptx': ('[content_types].xml', 'ppt/presentation.xml'),
}


def _validate_zip_structure(data: bytes, *, expected_ooxml: str | None = None) -> None:
    """Validate ZIP/Office archive structure against ZIP bombs, traversal members, and spoofed OOXML."""
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data), 'r') as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ValueError('ZIP_ARCHIVE_LIMIT_EXCEEDED')
            total_uncompressed = 0
            member_names: set[str] = set()
            for info in infos:
                member = info.filename.replace('\\', '/')
                if member.startswith('/') or '..' in member.split('/') or ':' in member:
                    raise ValueError('UNSAFE_ZIP_MEMBER')
                if info.file_size < 0:
                    raise ValueError('ZIP_ARCHIVE_LIMIT_EXCEEDED')
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise ValueError('ZIP_ARCHIVE_LIMIT_EXCEEDED')
                member_names.add(member.lower())
            required = _OOXML_REQUIRED_PARTS.get((expected_ooxml or '').lower())
            if required and not all(part in member_names for part in required):
                raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
    except zipfile.BadZipFile as exc:
        raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE') from exc


def validate_attachment_bytes(
    content_type: str | None,
    data: bytes,
    filename: str | None = None,
) -> tuple[str, str, int]:
    """Validate magic bytes, MIME consistency, transfer limits, and in-memory ZIP central-directory/OOXML entry metadata without extracting files to disk or parsing document contents."""
    mime = normalize_mime(content_type)
    if mime not in SUPPORTED_MIMES:
        raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        raise ValueError('FILE_TOO_LARGE')

    size = len(data)
    if mime in IMAGE_MIMES:
        if size > MAX_IMAGE_BYTES:
            raise ValueError('FILE_TOO_LARGE')
        if mime == 'image/png' and not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
        if mime == 'image/jpeg' and not data.startswith(b'\xff\xd8\xff'):
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
        from .reply_media import validate_image_dimensions
        if not validate_image_dimensions(bytes(data), mime):
            raise ValueError('IMAGE_DIMENSIONS_EXCEEDED')
    elif mime == PDF_MIME:
        if size > MAX_PDF_BYTES:
            raise ValueError('FILE_TOO_LARGE')
        if not data.startswith(b'%PDF-'):
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
    elif mime in TEXT_MIMES:
        if size > MAX_DOCUMENT_BYTES:
            raise ValueError('FILE_TOO_LARGE')
        if b'\x00' in data:
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
        try:
            bytes(data).decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE') from exc
    elif mime in OFFICE_ZIP_MIMES:
        if size > MAX_DOCUMENT_BYTES:
            raise ValueError('FILE_TOO_LARGE')
        if not any(data.startswith(sig) for sig in _ZIP_MAGICS):
            raise ValueError('UNSUPPORTED_OR_MISMATCHED_TYPE')
        _validate_zip_structure(bytes(data), expected_ooxml=mime)

    safe_name = sanitize_attachment_filename(filename, mime)
    return mime, safe_name, size


def _guard_no_link(path: Path) -> None:
    raw = str(path)
    if raw.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')) or '..' in path.parts:
        raise ValueError('UNSAFE_ATTACHMENT_PATH')
    abs_path = path if path.is_absolute() else (Path.cwd() / path)
    for part in (*reversed(abs_path.parents), abs_path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            raise ValueError('UNSAFE_ATTACHMENT_PATH')


def prune_materialized_attachments_with_failures(
    data_dir: Path,
    *,
    now: float | None = None,
    ttl_seconds: int = 7200,
    max_total_bytes: int = 100 * 1024 * 1024,
    reserve_bytes: int = 0,
    force_artifact_ids: set[str] | None = None,
    protected_artifact_ids: set[str] | None = None,
) -> tuple[int, set[str]]:
    """Prune expired, explicitly revoked, or over-quota plaintext files and return (removed_count, failed_force_ids)."""
    raw_dir = Path(data_dir)
    try:
        _guard_no_link(raw_dir)
    except ValueError:
        return 0, set(force_artifact_ids or ())
    base = raw_dir.resolve() / 'mobile-attachments'
    try:
        _guard_no_link(base)
    except ValueError:
        return 0, set(force_artifact_ids or ())
    if not base.is_dir():
        return 0, set()
    ts = time.time() if now is None else now
    removed = 0
    failed_force: set[str] = set()
    survivors: list[tuple[float, int, Path]] = []
    protected_bytes = 0
    force_ids = [aid for aid in (force_artifact_ids or ()) if aid]
    force_prefixes = tuple(f'{aid}_' for aid in force_ids)
    protected_ids = [aid for aid in (protected_artifact_ids or ()) if aid and aid not in force_ids]
    protected_prefixes = tuple(f'{aid}_' for aid in protected_ids)
    for entry in list(base.iterdir()):
        try:
            info = entry.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            is_forced = bool(force_prefixes and entry.name.startswith(force_prefixes))
            is_protected = (not is_forced) and bool(protected_prefixes and entry.name.startswith(protected_prefixes))
            if is_forced or (not is_protected and (ts - info.st_mtime > ttl_seconds)):
                try:
                    entry.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    if is_forced:
                        for aid in force_ids:
                            if entry.name.startswith(f'{aid}_'):
                                failed_force.add(aid)
            elif is_protected:
                protected_bytes += info.st_size
            else:
                survivors.append((info.st_mtime, info.st_size, entry))
        except OSError:
            continue
    budget = max(0, max_total_bytes - max(0, reserve_bytes))
    total = protected_bytes + sum(sz for _, sz, _ in survivors)
    if total > budget:
        survivors.sort(key=lambda item: item[0])
        for _mtime, sz, entry in survivors:
            if total <= budget:
                break
            try:
                entry.unlink(missing_ok=True)
                total -= sz
                removed += 1
            except OSError:
                continue
    if reserve_bytes > 0 and total > budget:
        raise ValueError('MATERIALIZED_QUOTA_EXCEEDED')
    return removed, failed_force


def prune_materialized_attachments(
    data_dir: Path,
    *,
    now: float | None = None,
    ttl_seconds: int = 7200,
    max_total_bytes: int = 100 * 1024 * 1024,
    reserve_bytes: int = 0,
    force_artifact_ids: set[str] | None = None,
    protected_artifact_ids: set[str] | None = None,
) -> int:
    """Prune expired, explicitly revoked, or over-quota plaintext files in <data_dir>/mobile-attachments/."""
    removed, _failed = prune_materialized_attachments_with_failures(
        data_dir,
        now=now,
        ttl_seconds=ttl_seconds,
        max_total_bytes=max_total_bytes,
        reserve_bytes=reserve_bytes,
        force_artifact_ids=force_artifact_ids,
        protected_artifact_ids=protected_artifact_ids,
    )
    return removed


def materialize_clean_attachment(
    data_dir: Path,
    profile_ref: str,
    session_id: str,
    artifact_id: str,
    filename: str,
    mime: str,
    raw_bytes: bytes,
    expected_sha256: str,
    *,
    now: float | None = None,
    protected_artifact_ids: set[str] | None = None,
    max_total_bytes: int = 100 * 1024 * 1024,
) -> Path:
    """Verify SHA-256 and write clean attachment under <data_dir>/mobile-attachments/ for Hermes PC."""
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha.lower() != expected_sha256.lower():
        raise ValueError('ATTACHMENT_INTEGRITY_MISMATCH')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', artifact_id):
        raise ValueError('INVALID_ARTIFACT_ID')

    raw_dir = Path(data_dir)
    _guard_no_link(raw_dir)
    base = raw_dir.resolve() / 'mobile-attachments'
    _guard_no_link(base)
    base.mkdir(parents=True, exist_ok=True)
    _guard_no_link(base)

    prune_materialized_attachments(
        data_dir,
        now=now,
        max_total_bytes=max_total_bytes,
        reserve_bytes=len(raw_bytes),
        protected_artifact_ids=protected_artifact_ids,
    )

    safe_name = sanitize_attachment_filename(filename, mime)
    target = base / f'{artifact_id}_{safe_name}'
    _guard_no_link(target)
    tmp = base / f'.{artifact_id}.{secrets.token_hex(4)}.tmp'
    _guard_no_link(tmp)
    try:
        with tmp.open('xb') as handle:
            handle.write(raw_bytes)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target.resolve()


def format_attachment_prompt_block(filename: str, mime: str, size: int, sha256: str, staged_path: Path) -> str:
    return (
        '\n\n[Załącznik mobilny]\n'
        f'Plik: {filename}\n'
        f'Typ: {mime}\n'
        f'Rozmiar: {size} B\n'
        f'SHA-256: {sha256}\n'
        f'Ścieżka: {staged_path}'
    )
