"""Safe, read-only inline reply image & result-file resolver for Hermes MEDIA: lines.

Never accepts arbitrary host paths from the phone: only authentic assistant
message rows returned by session.view.page are scanned for explicit MEDIA:<path>
lines (and local markdown image links), verified as regular non-symlink files
inside explicit allowlisted directories:
  - Dedicated export roots (~/.hermes/mobile-exports, <data_dir>/exported-media,
    and explicit HERMES_REPLY_MEDIA_ROOTS): full supported formats.
  - Per-profile scoped workspace roots (isolated per profile_ref, never global):
    ONLY presentation/result formats (images + PDF/Office/CSV — NO .json/.txt/.md/.zip),
    strictly fresh (default mtime <= 60 min), zero dotfiles/dot-dirs, zero sensitive
    subdirectories or secret filenames.

Every file is opened via os.open + os.fstat before bounded reads, image headers
fail closed on dimension parsing, and SHA-256 immutability is verified on download.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import struct
import threading
import time
import urllib.parse
from collections import OrderedDict
from pathlib import Path

MEDIA_LINE = re.compile(r'(?m)^\s*MEDIA:\s*(.+?)\s*$')
MARKDOWN_LOCAL_IMAGE = re.compile(r'!\[[^\]]*\]\(([^)\r\n]+)\)')
MARKDOWN_LINK_OR_IMAGE = re.compile(r'(!?)\[[^\]]*\]\(([^)\r\n]+)\)')
BACKTICK_SPAN = re.compile(r'`([^`\r\n]{4,1024})`')

ALLOWED_IMAGE_EXT_MIME = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
}
ALLOWED_VIDEO_EXT_MIME = {
    '.mp4': 'video/mp4',
    '.m4v': 'video/mp4',
    '.webm': 'video/webm',
    '.mov': 'video/quicktime',
}
ALLOWED_MEDIA_EXT_MIME = {**ALLOWED_IMAGE_EXT_MIME, **ALLOWED_VIDEO_EXT_MIME}
ALLOWED_WORKSPACE_FILE_EXT_MIME = {
    '.pdf': 'application/pdf',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    '.xls': 'application/vnd.ms-excel',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    '.csv': 'text/csv',
}
ALLOWED_EXPORT_ONLY_EXT_MIME = {
    '.txt': 'text/plain',
    '.md': 'text/markdown',
    '.json': 'application/json',
    '.zip': 'application/zip',
}
ALLOWED_FILE_EXT_MIME = {**ALLOWED_WORKSPACE_FILE_EXT_MIME, **ALLOWED_EXPORT_ONLY_EXT_MIME}
ALLOWED_EXT_MIME = {**ALLOWED_IMAGE_EXT_MIME, **ALLOWED_VIDEO_EXT_MIME, **ALLOWED_FILE_EXT_MIME}
WORKSPACE_ALLOWED_EXT_MIME = {**ALLOWED_IMAGE_EXT_MIME, **ALLOWED_VIDEO_EXT_MIME, **ALLOWED_WORKSPACE_FILE_EXT_MIME}
_ISO_IMAGE_BRANDS = frozenset({b'heic', b'heix', b'hevc', b'hevx', b'mif1', b'msf1', b'avif', b'avis'})

_ALL_EXT_ALT = '|'.join(sorted((ext.lstrip('.') for ext in ALLOWED_EXT_MIME), key=len, reverse=True))
_MEDIA_EXT_ALT = '|'.join(sorted((ext.lstrip('.') for ext in ALLOWED_MEDIA_EXT_MIME), key=len, reverse=True))
_ANCHORED_ALL_PATH = (
    rf'(?:file://[^\s`"\')<>]+|(?:~/|/|[A-Za-z]:[/\\])\S+?(?:[^\S\n]+\S+?)*?\.(?:{_ALL_EXT_ALT}))'
    r'(?=[\s`"\'*_,;:)\]}!?]|\.(?=[\s"\'`)\]\}>]|MEDIA:|$)|MEDIA:|$)'
)
MEDIA_TAG_RE = re.compile(
    rf'[`"\'*]*MEDIA:\s*(`[^`\r\n]+`|"[^"\r\n]+"|\'[^\'\r\n]+\'|{_ANCHORED_ALL_PATH}|[^\s`"\r\n]+)',
    re.IGNORECASE,
)
PLAIN_MEDIA_PATH_RE = re.compile(
    rf'(?:^|[\s(\[{{<"\'`*|])'
    rf'(?P<path>(?:file://[^\s`"\')<>]+|(?:[A-Za-z]:[/\\]|~/|/)\S+?(?:[^\S\n]+\S+?)*?\.(?:{_MEDIA_EXT_ALT})))'
    r'(?=[\s`"\'*_,;:)\]\}>!?]|\.(?=[\s"\'`)\]\}>]|$)|$)',
    re.IGNORECASE,
)
PLAIN_ALL_PATH_RE = re.compile(
    rf'(?:^|[\s(\[{{<"\'`*|])'
    rf'(?P<path>(?:file://[^\s`"\')<>]+|(?:[A-Za-z]:[/\\]|~/|/)\S+?(?:[^\S\n]+\S+?)*?\.(?:{_ALL_EXT_ALT})))'
    r'(?=[\s`"\'*_,;:)\]\}>!?]|\.(?=[\s"\'`)\]\}>]|$)|$)',
    re.IGNORECASE,
)


class ReplyMediaError(KeyError):
    """Structured fail-closed media error (subclasses KeyError for backward compatibility)."""

    STATUS_FOR_CODE = {
        'MEDIA_NOT_FOUND': 404,
        'MEDIA_EXPIRED': 410,
        'MEDIA_MODIFIED': 409,
        'MEDIA_TOO_LARGE': 413,
        'MEDIA_BLOCKED': 403,
    }

    def __init__(self, code: str, media_id: str = '') -> None:
        self.code = code if code in self.STATUS_FOR_CODE else 'MEDIA_NOT_FOUND'
        self.status_code = self.STATUS_FOR_CODE[self.code]
        super().__init__(media_id or self.code)

DENIED_PATH_SEGMENTS = frozenset({
    '.private',
    '.ssh',
    '.gnupg',
    '.aws',
    '.kube',
    '.git',
    '.env',
    '.hermes',
    '.vscode',
    'secrets',
    'credentials',
    'keystores',
    'signing-backup',
    'sessions',
    'memories',
    'logs',
    'profiles',
    'keys',
    'certs',
    'backups',
})
DENIED_FILENAMES = frozenset({
    'state.db',
    'state.db-wal',
    'state.db-shm',
    'auth.json',
    '.env',
    'metadata.sqlite3',
    'desktop-app.json',
    'config.yaml',
    'signing.properties',
    'audit-local-patterns.txt',
    'elevenlabs.key',
    'elevenlabs.dpapi',
    'voice-providers.json',
    'ota-signer.sha256',
    'pc-identity.json',
    'id_rsa',
    'id_ed25519',
    'id_ecdsa',
    'known_hosts',
})
DENIED_FILENAME_SUBSTRINGS = (
    'secret',
    'credential',
    'token',
    'password',
    'passwd',
    'private',
    'service-account',
    'appsettings',
    'kubeconfig',
    'id_rsa',
    'id_ed25519',
)
_WIN_RESERVED_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})
DENIED_FILE_SUFFIXES = frozenset({'.key', '.pem', '.keystore', '.p12', '.pfx', '.jks', '.dpapi', '.env'})

MAX_REPLY_IMAGE_BYTES = 25 * 1024 * 1024
MAX_REPLY_VIDEO_BYTES = 64 * 1024 * 1024
MAX_REPLY_FILE_BYTES = 25 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 10
MAX_IMAGE_DIMENSION = 12000
MAX_IMAGE_PIXELS = 64_000_000
DEFAULT_WORKSPACE_MAX_AGE_SECONDS = 30 * 86400
DEFAULT_WORKSPACE_MEDIA_MAX_AGE_SECONDS = 30 * 86400
MAX_FUTURE_MTIME_SKEW_SECONDS = 300


def _is_unc_or_device_path(raw: str) -> bool:
    return raw.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\'))


def _is_valid_allowed_root(path: Path, *, is_workspace: bool = False) -> Path | None:
    raw_str = str(path)
    if _is_unc_or_device_path(raw_str) or '..' in path.parts or not path.is_absolute():
        return None
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
            return None
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if resolved == Path(resolved.anchor):
        return None
    if is_workspace:
        if any(part.lower() in DENIED_PATH_SEGMENTS for part in resolved.parts):
            return None
    elif resolved.name.lower() in DENIED_PATH_SEGMENTS:
        return None
    return resolved


def default_allowed_roots(extra_roots=None) -> tuple[Path, ...]:
    """Build dedicated export allowlist (never %TEMP%, top-level ~/.hermes, or %LOCALAPPDATA%\\hermes)."""
    candidates: list[Path] = []
    env_roots = os.environ.get('HERMES_REPLY_MEDIA_ROOTS', '').strip()
    if env_roots:
        for raw in env_roots.split(os.pathsep):
            entry = raw.strip()
            if entry:
                candidates.append(Path(entry))
    hermes_home = os.environ.get('HERMES_HOME', '').strip()
    if hermes_home:
        candidates.append(Path(hermes_home) / 'mobile-exports')
    home = Path.home()
    candidates.append(home / '.hermes' / 'mobile-exports')
    if extra_roots is not None:
        for item in extra_roots:
            if item is not None:
                candidates.append(Path(item))
    resolved: list[Path] = []
    seen: set[Path] = set()
    for root in candidates:
        valid = _is_valid_allowed_root(root)
        if valid is not None and valid not in seen:
            seen.add(valid)
            resolved.append(valid)
    return tuple(resolved)


def detect_image_mime(data: bytes) -> str | None:
    if len(data) >= 8 and data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if len(data) >= 3 and data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if len(data) >= 6 and data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    return None


def detect_video_mime(data: bytes, ext: str) -> str | None:
    """Fail-closed magic-byte container validator for MP4/M4V/MOV and WebM videos."""
    if ext in ('.mp4', '.m4v', '.mov'):
        if len(data) < 12 or data[4:8] != b'ftyp':
            return None
        box_size = struct.unpack('>I', data[:4])[0]
        if box_size < 12 or box_size > min(len(data), 4096):
            return None
        brand = data[8:12]
        if not all(32 <= b < 127 for b in brand) or brand.lower() in _ISO_IMAGE_BRANDS:
            return None
        return ALLOWED_VIDEO_EXT_MIME[ext]
    if ext == '.webm':
        if len(data) >= 16 and data[:4] == b'\x1a\x45\xdf\xa3' and b'webm' in data[:64]:
            return 'video/webm'
        return None
    return None


def parse_image_dimensions(data: bytes, mime: str) -> tuple[int, int] | None:
    """Pure-stdlib binary header dimension parser (PNG IHDR, JPEG SOF, WebP RIFF chunks, GIF)."""
    if mime == 'image/png':
        if len(data) >= 24 and data[12:16] == b'IHDR':
            w, h = struct.unpack('>II', data[16:24])
            return w, h
        return None
    if mime == 'image/gif':
        if len(data) >= 10 and data[:6] in (b'GIF87a', b'GIF89a'):
            w, h = struct.unpack('<HH', data[6:10])
            return w, h
        return None
    if mime == 'image/jpeg':
        if len(data) < 4 or data[:2] != b'\xff\xd8':
            return None
        i = 2
        n = len(data)
        while i + 1 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0x00, 0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack('>H', data[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if seg_len >= 7 and i + 7 <= n:
                    h, w = struct.unpack('>HH', data[i + 3:i + 7])
                    return w, h
                return None
            i += seg_len
        return None
    if mime == 'image/webp':
        if len(data) < 16 or data[:4] != b'RIFF' or data[8:12] != b'WEBP':
            return None
        pos = 12
        chunks_seen = 0
        while pos + 8 <= len(data) and chunks_seen < 64:
            chunks_seen += 1
            fourcc = data[pos:pos + 4]
            clen = struct.unpack('<I', data[pos + 4:pos + 8])[0]
            payload_start = pos + 8
            if fourcc == b'VP8X' and payload_start + 10 <= len(data):
                w = 1 + int.from_bytes(data[payload_start + 4:payload_start + 7], 'little')
                h = 1 + int.from_bytes(data[payload_start + 7:payload_start + 10], 'little')
                return w, h
            if fourcc == b'VP8 ' and payload_start + 10 <= len(data) and data[payload_start + 3:payload_start + 6] == b'\x9d\x01\x2a':
                w, h = struct.unpack('<HH', data[payload_start + 6:payload_start + 10])
                return w & 0x3FFF, h & 0x3FFF
            if fourcc == b'VP8L' and payload_start + 5 <= len(data) and data[payload_start] == 0x2F:
                bits = struct.unpack('<I', data[payload_start + 1:payload_start + 5])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            step = clen + (clen & 1)
            if step < 0 or payload_start + step <= pos:
                break
            pos = payload_start + step
        return None
    return None


def validate_image_dimensions(data: bytes, mime: str) -> bool:
    """Fail-closed decompression-bomb guard: reject images whose dimensions cannot be parsed or exceed limits."""
    dims = parse_image_dimensions(data, mime)
    if dims is None:
        return False
    w, h = dims
    return 1 <= w <= MAX_IMAGE_DIMENSION and 1 <= h <= MAX_IMAGE_DIMENSION and w * h <= MAX_IMAGE_PIXELS


def _validate_file_bytes(data: bytes, ext: str) -> bool:
    """Magic-byte / structural validation for non-image result files."""
    if ext == '.pdf':
        return len(data) >= 5 and data[:5] == b'%PDF-'
    if ext in ('.xlsx', '.docx', '.pptx', '.zip'):
        if len(data) < 4 or data[:4] not in (b'PK\x03\x04', b'PK\x05\x06'):
            return False
        from .attachments import _validate_zip_structure
        try:
            _validate_zip_structure(data, expected_ooxml=ext if ext in ('.xlsx', '.docx', '.pptx') else None)
        except ValueError:
            return False
        return True
    if ext == '.xls':
        return len(data) >= 8 and data[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
    if ext in ('.txt', '.md', '.csv', '.json'):
        return b'\x00' not in data
    return False


def _normalize_candidate(raw: str) -> Path | None:
    s = raw.strip()
    if not s:
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'", '`'):
        s = s[1:-1].strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        return None
    low = s.lower()
    if low.startswith(('http://', 'https://', 'data:', 'javascript:', 'blob:')):
        return None
    if low.startswith('file://'):
        parsed = urllib.parse.urlsplit(s)
        if parsed.netloc and parsed.netloc.lower() not in ('localhost', ''):
            return None
        path_part = urllib.parse.unquote(parsed.path)
        if any(ord(c) < 32 or ord(c) == 127 for c in path_part):
            return None
        if path_part.startswith(('//', '\\\\', '/\\', '\\/')):
            return None
        if os.name == 'nt' and re.match(r'^/[A-Za-z]:', path_part):
            path_part = path_part[1:]
        s = path_part
    if s.startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\', '//?/', '//./')):
        return None
    if os.name == 'nt':
        if re.match(r'^[A-Za-z]:[/\\]', s):
            s = re.sub(r'\\{2,}', r'\\', s)
        rest = s[2:] if len(s) >= 2 and s[1] == ':' else s
        if ':' in rest:
            return None
    p = Path(s).expanduser()
    if not p.is_absolute():
        return None
    if str(p).startswith(('\\\\', '//')):
        return None
    return p


def _check_path_safety(
    path: Path,
    allowed_roots: tuple[Path, ...],
    *,
    is_workspace: bool = False,
) -> Path | None:
    if not allowed_roots:
        return None
    # Lexical containment pre-check BEFORE any filesystem I/O (blocks UNC / off-drive resolve).
    abs_norm = os.path.normcase(os.path.abspath(str(path)))
    if abs_norm.startswith(('\\\\', '//')):
        return None
    lex_root: Path | None = None
    for root in allowed_roots:
        root_norm = os.path.normcase(os.path.abspath(str(root)))
        if abs_norm == root_norm or abs_norm.startswith(root_norm.rstrip('\\/') + os.sep):
            lex_root = root
            break
    if lex_root is None:
        return None

    # Walk EVERY unresolved segment from lex_root down to path BEFORE calling resolve(),
    # so symlinks/junctions inside the workspace cannot bypass extension or root checks.
    try:
        orig_abs = Path(os.path.abspath(str(path)))
        root_abs = Path(os.path.abspath(str(lex_root)))
        if os.path.normcase(str(orig_abs)) != os.path.normcase(str(root_abs)):
            rel_orig_str = os.path.relpath(str(orig_abs), str(root_abs))
            rel_orig_parts = Path(rel_orig_str).parts
            if any(part == '..' for part in rel_orig_parts):
                return None
        else:
            rel_orig_parts = ()
        cur = root_abs
        for item in (root_abs, *(root_abs.joinpath(*rel_orig_parts[:i]) for i in range(1, len(rel_orig_parts) + 1))):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                return None
    except (OSError, ValueError):
        return None

    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None

    matched_root: Path | None = None
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            matched_root = root
            break
        except ValueError:
            continue
    if matched_root is None:
        return None

    rel = resolved.relative_to(matched_root)
    rel_parts = rel.parts
    if any(part.lower() in DENIED_PATH_SEGMENTS for part in rel_parts):
        return None
    if is_workspace and any(part.startswith('.') for part in rel_parts):
        return None

    fname_low = resolved.name.lower()
    if fname_low in DENIED_FILENAMES or resolved.suffix.lower() in DENIED_FILE_SUFFIXES:
        return None
    if is_workspace and any(sub in fname_low for sub in DENIED_FILENAME_SUBSTRINGS):
        return None
    stem_upper = resolved.stem.upper().rstrip('. ')
    if stem_upper in _WIN_RESERVED_NAMES:
        return None

    # Walk from matched_root down to target ensuring no symlink or NTFS reparse point.
    try:
        check_chain = [matched_root]
        cur = matched_root
        for part in rel_parts:
            cur = cur / part
            check_chain.append(cur)
        for item in check_chain:
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                return None
    except OSError:
        return None
    return resolved


def _read_bounded_regular_file(path: Path, max_bytes: int) -> tuple[bytes, os.stat_result] | None:
    res, _reason = _read_bounded_regular_file_detailed(path, max_bytes)
    return res


def _read_bounded_regular_file_detailed(
    path: Path, max_bytes: int,
) -> tuple[tuple[bytes, os.stat_result] | None, str | None]:
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None, 'MEDIA_NOT_FOUND'
    except OSError:
        return None, 'MEDIA_BLOCKED'
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None, 'MEDIA_BLOCKED'
        if st.st_size <= 0:
            return None, 'MEDIA_NOT_FOUND'
        if st.st_size > max_bytes:
            return None, 'MEDIA_TOO_LARGE'
        chunks = bytearray()
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.extend(chunk)
            remaining -= len(chunk)
        if len(chunks) == 0:
            return None, 'MEDIA_NOT_FOUND'
        if len(chunks) > max_bytes:
            return None, 'MEDIA_TOO_LARGE'
        return (bytes(chunks), st), None
    except OSError:
        return None, 'MEDIA_NOT_FOUND'
    finally:
        os.close(fd)


def _clean_media_token(raw: str) -> str:
    s = raw.strip()
    for _ in range(3):
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'", '`', '*'):
            s = s[1:-1].strip()
        elif s.startswith('**') and s.endswith('**') and len(s) > 4:
            s = s[2:-2].strip()
        else:
            break
    return s.rstrip('`*')


def _extract_candidates_from_text(text: str) -> list[tuple[str, bool, bool]]:
    """Extract (raw_path, images_only, media_only) candidates from assistant prose."""
    candidates: list[tuple[str, bool, bool]] = []
    seen_raw: set[str] = set()

    def _add(raw_val: str, *, images_only: bool = False, media_only: bool = False) -> None:
        cleaned = _clean_media_token(raw_val)
        if not cleaned:
            return
        if cleaned.lower().startswith('#media:'):
            cleaned = urllib.parse.unquote(cleaned[7:]).strip()
            if not cleaned:
                return
        key = f'{cleaned}\0{int(images_only)}\0{int(media_only)}'
        if key not in seen_raw:
            seen_raw.add(key)
            candidates.append((cleaned, images_only, media_only))

    if 'MEDIA:' in text or 'media:' in text.lower():
        for match in MEDIA_TAG_RE.finditer(text):
            val = match.group(1)
            quoted = len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'", '`')
            cleaned = _clean_media_token(val)
            if not quoted:
                cleaned = cleaned.rstrip('.,;:!?)')
            _add(cleaned, images_only=False, media_only=False)

    if '](' in text:
        for bang, target in MARKDOWN_LINK_OR_IMAGE.findall(text):
            t = target.strip()
            if t.lower().startswith('#media:'):
                _add(t, images_only=False, media_only=False)
            elif bang == '!':
                _add(t, images_only=False, media_only=True)
            else:
                _add(t, images_only=False, media_only=False)

    if '`' in text:
        for span in BACKTICK_SPAN.findall(text):
            s = span.strip()
            low = s.lower()
            if (
                low.startswith(('file://', '~/', '/'))
                or (len(s) >= 3 and s[0].isalpha() and s[1] == ':' and s[2] in ('\\', '/'))
            ) and any(low.endswith(ext) for ext in ALLOWED_EXT_MIME):
                _add(s, images_only=False, media_only=False)

    for match in PLAIN_ALL_PATH_RE.finditer(text):
        _add(match.group('path'), images_only=False, media_only=False)

    return candidates


_INTERNAL_META_KEYS = ('_tool_media_candidates', '_boundary_tool_media')


def strip_internal_media_metadata(page: dict) -> dict:
    """Unconditionally strip internal projection-only media hints so raw PC paths never hit the wire."""
    if not isinstance(page, dict) or not isinstance(page.get('messages'), list):
        return page
    changed = False
    cleaned = []
    for row in page['messages']:
        if isinstance(row, dict) and isinstance(row.get('display_metadata'), dict):
            dm = row['display_metadata']
            if any(k in dm for k in _INTERNAL_META_KEYS):
                changed = True
                new_dm = {k: v for k, v in dm.items() if k not in _INTERNAL_META_KEYS}
                new_row = dict(row)
                if new_dm:
                    new_row['display_metadata'] = new_dm
                else:
                    new_row.pop('display_metadata', None)
                cleaned.append(new_row)
                continue
        cleaned.append(row)
    return {**page, 'messages': cleaned} if changed else page


def _extract_tool_media_candidates(row: dict) -> list[str]:
    """Extract generated image/video/screenshot and result-file paths from file-producing tool rows (M3)."""
    if row.get('role') != 'tool':
        return []
    from .view_projection import _MEDIA_PRODUCING_TOOLS

    dm = row.get('display_metadata')
    if row.get('display_kind') == 'operation_group' and isinstance(dm, dict):
        pre = dm.get('_tool_media_candidates')
        if isinstance(pre, list) and pre:
            return [str(p).strip() for p in pre if isinstance(p, str) and p.strip()]
    tool_name = str(row.get('tool_name') or row.get('name') or '').strip()
    if tool_name not in _MEDIA_PRODUCING_TOOLS:
        return []
    if isinstance(dm, dict):
        pre = dm.get('_tool_media_candidates')
        if isinstance(pre, list) and pre:
            return [str(p).strip() for p in pre if isinstance(p, str) and p.strip()]
    raw_ctx = row.get('context')
    if not isinstance(raw_ctx, str) or not raw_ctx.strip():
        return []
    text = raw_ctx.strip()
    if text.startswith('<untrusted_tool_result'):
        close_idx = text.rfind('</untrusted_tool_result>')
        gt_idx = text.find('>')
        if 0 < gt_idx < close_idx:
            inner = text[gt_idx + 1:close_idx].strip()
            sep = inner.find('\n\n')
            text = inner[sep + 2:].strip() if sep >= 0 else inner
    found: list[str] = []
    seen: set[str] = set()

    def _push(val: str) -> None:
        s = val.strip()
        if s and s not in seen:
            seen.add(s)
            found.append(s)

    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get('success') is not False:
        for key in (
            'host_image', 'image', 'video', 'screenshot_path',
            'path', 'file_path', 'output_path', 'saved_to', 'output_file',
        ):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                _push(val)
        for list_key in ('images', 'files', 'outputs', 'artifacts'):
            items = parsed.get(list_key)
            if isinstance(items, list):
                for item in items[:20]:
                    if isinstance(item, str) and item.strip():
                        _push(item)
                    elif isinstance(item, dict):
                        for sub_key in ('path', 'image', 'host_image', 'file_path', 'output_path'):
                            sub_val = item.get(sub_key)
                            if isinstance(sub_val, str) and sub_val.strip():
                                _push(sub_val)
                                break
    if not found and ('MEDIA:' in text or 'media:' in text.lower()):
        for match in MEDIA_TAG_RE.finditer(text):
            cleaned = _clean_media_token(match.group(1)).rstrip('.,;:!?)')
            if cleaned:
                _push(cleaned)
    return found


def _inspect_media(raw: str, allowed_roots: tuple[Path, ...], *, images_only: bool = False):
    """Compatibility helper inspecting a single MEDIA: candidate against explicit export roots."""
    res = ReplyMediaRegistry(allowed_roots=allowed_roots, allow_workspace=False)._inspect_candidate(
        raw, allowed_roots, (), images_only=images_only,
    )
    if res is None:
        return None
    path, mime, kind, size, sha, _is_ws, _is_pm = res
    return path, mime, kind, size, sha


class ReplyMediaRegistry:
    """In-memory bounded LRU map of opaque media_id -> verified local media/result file."""

    def __init__(
        self,
        allowed_roots=None,
        *,
        max_entries: int = 512,
        allow_workspace: bool = True,
        workspace_max_age_seconds: int = DEFAULT_WORKSPACE_MAX_AGE_SECONDS,
        workspace_media_max_age_seconds: int = DEFAULT_WORKSPACE_MEDIA_MAX_AGE_SECONDS,
    ):
        self._lock = threading.Lock()
        self._allowed_roots = tuple(allowed_roots) if allowed_roots is not None else default_allowed_roots()
        self._profile_media_roots: dict[str, tuple[Path, ...]] = {}
        self._profile_workspace_roots: dict[str, tuple[Path, ...]] = {}
        self._allow_workspace = bool(allow_workspace)
        self._workspace_max_age_seconds = max(60, int(workspace_max_age_seconds))
        self._workspace_media_max_age_seconds = max(60, int(workspace_media_max_age_seconds))
        self._max_entries = max_entries
        self._entries: OrderedDict[str, dict] = OrderedDict()
        self._hash_cache: OrderedDict[tuple[str, int, int, int], str] = OrderedDict()
        self._inspect_cache: OrderedDict[tuple[str, int, int, int, int, str], tuple[str, str, str]] = OrderedDict()

    def add_allowed_roots(self, paths) -> None:
        """Dynamically register verified dedicated export directories."""
        if not paths:
            return
        with self._lock:
            existing = list(self._allowed_roots)
            seen = set(existing)
            changed = False
            for raw in paths:
                if raw is None:
                    continue
                valid = _is_valid_allowed_root(Path(raw))
                if valid is not None and valid not in seen:
                    seen.add(valid)
                    existing.append(valid)
                    changed = True
            if changed:
                self._allowed_roots = tuple(existing)

    def set_profile_workspace_roots(self, profile_ref: str, paths) -> None:
        """Register (or clear) workspace roots strictly scoped to one profile_ref (never shared across profiles)."""
        if not profile_ref:
            return
        valid_roots: list[Path] = []
        seen: set[Path] = set()
        for raw in (paths or ()):
            if raw is None:
                continue
            valid = _is_valid_allowed_root(Path(raw), is_workspace=True)
            if valid is not None and valid not in seen:
                seen.add(valid)
                valid_roots.append(valid)
        with self._lock:
            self._profile_workspace_roots[profile_ref] = tuple(valid_roots)

    def sync_profile_workspace_roots(self, roots_by_profile: dict) -> None:
        """Atomically replace workspace roots for all active profiles and evict entries of removed profiles."""
        normalized: dict[str, tuple[Path, ...]] = {}
        for pref, paths in (roots_by_profile or {}).items():
            if not pref:
                continue
            valid_roots: list[Path] = []
            seen: set[Path] = set()
            for raw in (paths or ()):
                if raw is None:
                    continue
                valid = _is_valid_allowed_root(Path(raw), is_workspace=True)
                if valid is not None and valid not in seen:
                    seen.add(valid)
                    valid_roots.append(valid)
            normalized[pref] = tuple(valid_roots)
        with self._lock:
            self._profile_workspace_roots = normalized
            active_refs = set(normalized)
            for mid in list(self._entries):
                entry = self._entries[mid]
                if entry.get('is_workspace') and entry.get('profile_ref') not in active_refs:
                    self._entries.pop(mid, None)

    def set_profile_media_roots(self, profile_ref: str, paths) -> None:
        """Register dedicated per-profile generated media roots (images/videos only, never shared across profiles)."""
        if not profile_ref:
            return
        valid_roots: list[Path] = []
        seen: set[Path] = set()
        for raw in (paths or ()):
            if raw is None:
                continue
            valid = _is_valid_allowed_root(Path(raw), is_workspace=False)
            if valid is not None and valid not in seen:
                seen.add(valid)
                valid_roots.append(valid)
        with self._lock:
            self._profile_media_roots[profile_ref] = tuple(valid_roots)

    def sync_profile_media_roots(self, roots_by_profile: dict) -> None:
        """Atomically replace per-profile generated media roots and evict entries of removed profiles."""
        normalized: dict[str, tuple[Path, ...]] = {}
        for pref, paths in (roots_by_profile or {}).items():
            if not pref:
                continue
            valid_roots: list[Path] = []
            seen: set[Path] = set()
            for raw in (paths or ()):
                if raw is None:
                    continue
                valid = _is_valid_allowed_root(Path(raw), is_workspace=False)
                if valid is not None and valid not in seen:
                    seen.add(valid)
                    valid_roots.append(valid)
            normalized[pref] = tuple(valid_roots)
        with self._lock:
            self._profile_media_roots = normalized
            active_refs = set(normalized)
            for mid in list(self._entries):
                entry = self._entries[mid]
                if entry.get('is_profile_media') and entry.get('profile_ref') not in active_refs:
                    self._entries.pop(mid, None)

    def _snapshot_roots(self, profile_ref: str) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
        with self._lock:
            export_roots = self._allowed_roots
            profile_media_roots = self._profile_media_roots.get(profile_ref, ())
            ws_roots = self._profile_workspace_roots.get(profile_ref, ()) if self._allow_workspace else ()
            return export_roots, profile_media_roots, ws_roots

    def _cached_sha256(self, path: Path, st: os.stat_result, data: bytes) -> str:
        cache_key = (str(path), int(getattr(st, 'st_ino', 0)), int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            hit = self._hash_cache.get(cache_key)
            if hit is not None:
                self._hash_cache.move_to_end(cache_key)
                return hit
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            self._hash_cache[cache_key] = digest
            self._hash_cache.move_to_end(cache_key)
            while len(self._hash_cache) > 1024:
                self._hash_cache.popitem(last=False)
        return digest

    def _stream_inspect_fd(
        self,
        fd: int,
        max_bytes: int,
        *,
        ext: str,
        is_video: bool,
    ) -> tuple[str, str, int, str] | None:
        """Validate header/NUL and compute SHA-256 in 64 KiB chunks without loading full file into RAM."""
        hasher = hashlib.sha256()
        head = bytearray()
        total = 0
        is_text = (not is_video) and ext in ('.txt', '.md', '.csv', '.json')
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            if len(head) < 64:
                head.extend(chunk[: 64 - len(head)])
            if is_text and b'\x00' in chunk:
                return None
            hasher.update(chunk)
        if total <= 0:
            return None
        header = bytes(head)
        if is_video:
            detected = detect_video_mime(header, ext)
            if detected is None:
                return None
            return detected, 'video', total, hasher.hexdigest()
        if ext == '.pdf':
            if len(header) < 5 or header[:5] != b'%PDF-':
                return None
            return ALLOWED_FILE_EXT_MIME[ext], 'file', total, hasher.hexdigest()
        if ext == '.xls':
            if len(header) < 8 or header[:8] != b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
                return None
            return ALLOWED_FILE_EXT_MIME[ext], 'file', total, hasher.hexdigest()
        if is_text:
            return ALLOWED_FILE_EXT_MIME[ext], 'file', total, hasher.hexdigest()
        return None

    def _read_fd_bounded(self, fd: int, max_bytes: int) -> bytes | None:
        chunks = bytearray()
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.extend(chunk)
            remaining -= len(chunk)
        if len(chunks) == 0 or len(chunks) > max_bytes:
            return None
        return bytes(chunks)

    def _inspect_candidate(
        self,
        raw: str,
        export_roots: tuple[Path, ...],
        ws_roots: tuple[Path, ...],
        *,
        profile_media_roots: tuple[Path, ...] = (),
        images_only: bool = False,
        media_only: bool = False,
        now: float | None = None,
    ) -> tuple[Path, str, str, int, str, bool, bool] | None:
        candidate = _normalize_candidate(raw)
        if candidate is None:
            return None
        ext = candidate.suffix.lower()
        if images_only and ext not in ALLOWED_IMAGE_EXT_MIME:
            return None
        if media_only and ext not in ALLOWED_MEDIA_EXT_MIME:
            return None
        if ext not in ALLOWED_EXT_MIME:
            return None

        is_workspace = False
        is_profile_media = False
        resolved = _check_path_safety(candidate, export_roots, is_workspace=False)
        if resolved is None and profile_media_roots and ext in ALLOWED_MEDIA_EXT_MIME:
            resolved = _check_path_safety(candidate, profile_media_roots, is_workspace=False)
            if resolved is not None:
                is_profile_media = True
        if resolved is None and ws_roots:
            if ext not in WORKSPACE_ALLOWED_EXT_MIME:
                return None
            resolved = _check_path_safety(candidate, ws_roots, is_workspace=True)
            if resolved is None:
                return None
            is_workspace = True
        if resolved is None:
            return None
        res_ext = resolved.suffix.lower()
        if res_ext != ext:
            return None
        if is_profile_media and res_ext not in ALLOWED_MEDIA_EXT_MIME:
            return None
        if is_workspace and res_ext not in WORKSPACE_ALLOWED_EXT_MIME:
            return None

        is_image = ext in ALLOWED_IMAGE_EXT_MIME
        is_video = ext in ALLOWED_VIDEO_EXT_MIME
        if is_image:
            max_bytes = MAX_REPLY_IMAGE_BYTES
        elif is_video:
            max_bytes = MAX_REPLY_VIDEO_BYTES
        else:
            max_bytes = MAX_REPLY_FILE_BYTES

        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
        try:
            fd = os.open(str(resolved), flags)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return None
            if st.st_size <= 0 or st.st_size > max_bytes:
                return None

            # Always evaluate workspace mtime freshness fresh, even on inspection cache hits.
            if is_workspace:
                current_ts = time.time() if now is None else now
                max_age = (
                    self._workspace_media_max_age_seconds
                    if (is_image or is_video)
                    else self._workspace_max_age_seconds
                )
                if (
                    current_ts - st.st_mtime > max_age
                    or st.st_mtime - current_ts > MAX_FUTURE_MTIME_SKEW_SECONDS
                ):
                    return None

            st_ino = int(getattr(st, 'st_ino', 0))
            st_dev = int(getattr(st, 'st_dev', 0))
            cache_key = (str(resolved), st_dev, st_ino, int(st.st_mtime_ns), int(st.st_size), ext)
            if st_ino != 0:
                with self._lock:
                    cached = self._inspect_cache.get(cache_key)
                    if cached is not None:
                        self._inspect_cache.move_to_end(cache_key)
                        c_mime, c_kind, c_sha = cached
                        return resolved, c_mime, c_kind, int(st.st_size), c_sha, is_workspace, is_profile_media

            can_stream = is_video or ext in ('.pdf', '.xls', '.txt', '.md', '.csv', '.json')
            if can_stream:
                streamed = self._stream_inspect_fd(fd, max_bytes, ext=ext, is_video=is_video)
                if streamed is None:
                    return None
                mime, kind, actual_size, sha = streamed
            else:
                data = self._read_fd_bounded(fd, max_bytes)
                if data is None:
                    return None
                if is_image:
                    detected = detect_image_mime(data)
                    if detected is None or not validate_image_dimensions(data, detected):
                        return None
                    mime = detected
                    kind = 'image'
                else:
                    if not _validate_file_bytes(data, ext):
                        return None
                    mime = ALLOWED_FILE_EXT_MIME[ext]
                    kind = 'file'
                actual_size = len(data)
                sha = self._cached_sha256(resolved, st, data)
        except OSError:
            return None
        finally:
            os.close(fd)

        if st_ino != 0 and actual_size == int(st.st_size):
            with self._lock:
                self._inspect_cache[cache_key] = (mime, kind, sha)
                self._inspect_cache.move_to_end(cache_key)
                while len(self._inspect_cache) > 1024:
                    self._inspect_cache.popitem(last=False)
        return resolved, mime, kind, actual_size, sha, is_workspace, is_profile_media

    def _register(
        self,
        *,
        profile_ref: str,
        session_id: str,
        row_id,
        path: Path,
        mime: str,
        kind: str,
        size: int,
        sha256: str,
        is_workspace: bool,
        is_profile_media: bool = False,
        device_id: str | None = None,
    ) -> dict:
        key_material = (
            f'{device_id or ""}\0{profile_ref}\0{session_id}\0{row_id}\0{path}\0{sha256}'
        ).encode('utf-8', errors='replace')
        media_id = 'rm_' + hashlib.sha256(key_material).hexdigest()[:32]
        entry = {
            'media_id': media_id,
            'device_id': device_id,
            'profile_ref': profile_ref,
            'session_id': session_id,
            'path': path,
            'filename': path.name,
            'mime': mime,
            'kind': kind,
            'size': size,
            'sha256': sha256,
            'is_workspace': is_workspace,
            'is_profile_media': is_profile_media,
        }
        with self._lock:
            existing = self._entries.get(media_id)
            if existing is None or existing.get('sha256') == sha256:
                self._entries[media_id] = entry
                self._entries.move_to_end(media_id)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return {
            'media_id': media_id,
            'filename': path.name,
            'mime': mime,
            'kind': kind,
            'size': size,
            'sha256': sha256,
        }

    def enrich_view_page(self, page: dict, *, profile_ref: str, device_id: str | None = None, now: float | None = None) -> dict:
        if not isinstance(page, dict) or not isinstance(page.get('messages'), list):
            return page
        session_id = str(page.get('session_id') or '')
        export_roots, profile_media_roots, ws_roots = self._snapshot_roots(profile_ref)
        changed = False
        new_messages = []
        pending_tool_media: list[str] = []
        for idx, row in enumerate(page['messages']):
            if not isinstance(row, dict):
                new_messages.append(row)
                continue
            row_clean = row
            dm_raw = row.get('display_metadata')
            if isinstance(dm_raw, dict) and any(k in dm_raw for k in _INTERNAL_META_KEYS):
                if idx == 0:
                    boundary = dm_raw.get('_boundary_tool_media')
                    if isinstance(boundary, list):
                        for p in boundary:
                            if isinstance(p, str) and p.strip():
                                pending_tool_media.append(p.strip())
                changed = True
                new_dm = {k: v for k, v in dm_raw.items() if k not in _INTERNAL_META_KEYS}
                row_clean = dict(row)
                if new_dm:
                    row_clean['display_metadata'] = new_dm
                else:
                    row_clean.pop('display_metadata', None)
            role = row.get('role')
            if role == 'tool':
                pending_tool_media.extend(_extract_tool_media_candidates(row))
                new_messages.append(row_clean)
                continue
            if role != 'assistant' or not isinstance(row.get('text'), str):
                pending_tool_media.clear()
                new_messages.append(row_clean)
                continue
            text = row['text']
            if not text.strip() and row.get('tool_calls'):
                new_messages.append(row_clean)
                continue
            candidates = _extract_candidates_from_text(text)
            if pending_tool_media:
                for tool_path in pending_tool_media:
                    candidates.append((tool_path, False, False))
                pending_tool_media.clear()
            if not candidates:
                new_messages.append(row_clean)
                continue
            refs = []
            seen_ids = set()
            deduped_candidates = []
            seen_cand_keys = set()
            for cand in candidates:
                if cand not in seen_cand_keys:
                    seen_cand_keys.add(cand)
                    deduped_candidates.append(cand)
            for raw, images_only, media_only in deduped_candidates[:MAX_IMAGES_PER_MESSAGE * 2]:
                if len(refs) >= MAX_IMAGES_PER_MESSAGE:
                    break
                inspected = self._inspect_candidate(
                    raw,
                    export_roots,
                    ws_roots,
                    profile_media_roots=profile_media_roots,
                    images_only=images_only,
                    media_only=media_only,
                    now=now,
                )
                if inspected is None:
                    continue
                path, mime, kind, size, sha, is_workspace, is_profile_media = inspected
                ref = self._register(
                    profile_ref=profile_ref,
                    session_id=session_id,
                    row_id=row.get('row_id'),
                    path=path,
                    mime=mime,
                    kind=kind,
                    size=size,
                    sha256=sha,
                    is_workspace=is_workspace,
                    is_profile_media=is_profile_media,
                    device_id=device_id,
                )
                if ref['media_id'] not in seen_ids:
                    seen_ids.add(ref['media_id'])
                    refs.append(ref)
            if not refs:
                new_messages.append(row_clean)
                continue
            changed = True
            updated_row = dict(row_clean)
            existing_meta = updated_row.get('display_metadata')
            if isinstance(existing_meta, dict):
                meta = dict(existing_meta)
            elif isinstance(existing_meta, str):
                try:
                    parsed = json.loads(existing_meta)
                    meta = dict(parsed) if isinstance(parsed, dict) else {}
                except ValueError:
                    meta = {}
            else:
                meta = {}
            meta['reply_media'] = refs
            updated_row['display_metadata'] = meta
            new_messages.append(updated_row)
        if not changed:
            return page
        return {**page, 'messages': new_messages}

    def list_session_files(
        self,
        profile_ref: str,
        session_id: str,
        *,
        device_id: str | None = None,
    ) -> list[dict]:
        """Return registered media/file refs for one session (newest first, deduplicated)."""
        results: list[dict] = []
        seen_keys: set[tuple[str, str]] = set()
        with self._lock:
            items = list(reversed(self._entries.values()))
        for entry in items:
            if entry.get('profile_ref') != profile_ref or entry.get('session_id') != session_id:
                continue
            if entry.get('device_id') is not None and entry.get('device_id') != device_id:
                continue
            dedup_key = (str(entry.get('sha256') or ''), str(entry.get('filename') or ''))
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            results.append({
                'media_id': entry['media_id'],
                'filename': entry['filename'],
                'mime': entry['mime'],
                'kind': entry['kind'],
                'size': entry['size'],
                'sha256': entry['sha256'],
            })
        return results

    def read(
        self,
        media_id: str,
        *,
        profile_ref: str,
        device_id: str | None = None,
        now: float | None = None,
    ) -> tuple[dict, bytes]:
        with self._lock:
            entry = self._entries.get(media_id)
            if entry is None or entry['profile_ref'] != profile_ref:
                raise ReplyMediaError('MEDIA_NOT_FOUND', media_id)
            if entry.get('device_id') is not None and entry['device_id'] != device_id:
                raise ReplyMediaError('MEDIA_NOT_FOUND', media_id)
            self._entries.move_to_end(media_id)
            entry_copy = dict(entry)
            export_roots = self._allowed_roots
            profile_media_roots = self._profile_media_roots.get(profile_ref, ())
            ws_roots = self._profile_workspace_roots.get(profile_ref, ()) if self._allow_workspace else ()

        path: Path = entry_copy['path']
        is_workspace = bool(entry_copy.get('is_workspace', False))
        is_profile_media = bool(entry_copy.get('is_profile_media', False))
        ext = path.suffix.lower()
        if is_profile_media and ext not in ALLOWED_MEDIA_EXT_MIME:
            raise ReplyMediaError('MEDIA_BLOCKED', media_id)
        if is_workspace and ext not in WORKSPACE_ALLOWED_EXT_MIME:
            raise ReplyMediaError('MEDIA_BLOCKED', media_id)
        roots = ws_roots if is_workspace else (profile_media_roots if is_profile_media else export_roots)
        if _check_path_safety(path, roots, is_workspace=is_workspace) is None:
            if not path.exists() and not path.is_symlink():
                raise ReplyMediaError('MEDIA_NOT_FOUND', media_id)
            raise ReplyMediaError('MEDIA_BLOCKED', media_id)

        kind = entry_copy.get('kind') or (
            'image' if str(entry_copy['mime']).startswith('image/')
            else ('video' if str(entry_copy['mime']).startswith('video/') else 'file')
        )
        if kind == 'image':
            max_bytes = MAX_REPLY_IMAGE_BYTES
        elif kind == 'video':
            max_bytes = MAX_REPLY_VIDEO_BYTES
        else:
            max_bytes = MAX_REPLY_FILE_BYTES
        loaded, fail_reason = _read_bounded_regular_file_detailed(path, max_bytes)
        if loaded is None:
            raise ReplyMediaError(fail_reason or 'MEDIA_NOT_FOUND', media_id)
        data, st = loaded

        if is_workspace:
            current_ts = time.time() if now is None else now
            max_age = (
                self._workspace_media_max_age_seconds
                if kind in ('image', 'video')
                else self._workspace_max_age_seconds
            )
            if (
                current_ts - st.st_mtime > max_age
                or st.st_mtime - current_ts > MAX_FUTURE_MTIME_SKEW_SECONDS
            ):
                raise ReplyMediaError('MEDIA_EXPIRED', media_id)

        if kind == 'image':
            if detect_image_mime(data) != entry_copy['mime'] or not validate_image_dimensions(data, entry_copy['mime']):
                raise ReplyMediaError('MEDIA_MODIFIED', media_id)
        elif kind == 'video':
            if detect_video_mime(data, ext) != entry_copy['mime']:
                raise ReplyMediaError('MEDIA_MODIFIED', media_id)
        else:
            if not _validate_file_bytes(data, ext):
                raise ReplyMediaError('MEDIA_MODIFIED', media_id)

        # Enforce immutability against the original registered SHA-256 (never overwrite on mutation).
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != entry_copy['sha256']:
            raise ReplyMediaError('MEDIA_MODIFIED', media_id)
        return entry_copy, data
