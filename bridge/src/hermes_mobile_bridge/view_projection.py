"""Pure passive view projection from stock Hermes REST messages to mobile_view DTO.

Zero Core imports, zero I/O. Transforms stock ``GET /api/sessions/{id}/messages``
rows into the exact ``owner-passive-display-window-v1`` contract validated by
``mobile_view.parse_session_view_page``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
from typing import Any

from . import local_profiles as lp
from .mobile_view import DISPLAY_FIELDS, SAFE_INT, ViewPageInvalid, parse_session_view_page

_MAX_TOOL_CONTEXT_CHARS = 4000
_MAX_SANITIZED_STR_CHARS = 65_536
_MAX_SANITIZED_COLLECTION_ITEMS = 256
_MAX_PAGE_JSON_BYTES = 2_500_000
_MEDIA_PRODUCING_TOOLS = frozenset({'image_generate', 'video_generate', 'browser_screenshot'})
_INTERNAL_TOOL_MEDIA_KEY = '_tool_media_candidates'
_INTERNAL_BOUNDARY_MEDIA_KEY = '_boundary_tool_media'
_ALLOWED_ROLES = frozenset({'user', 'assistant', 'system', 'tool'})
_SKIP_PROJECTED_FIELDS = frozenset({
    'reasoning_details',
    'codex_reasoning_items',
    'codex_message_items',
})

# Skill-scaffolding markers mirrored byte-for-byte from Stock Hermes
# agent/skill_commands.py and apps/shared/src/skill-scaffold.ts.
_SKILL_INVOCATION_PREFIX = '[IMPORTANT: The user has invoked the '
_SINGLE_SKILL_MARKER = 'The full skill content is loaded below.]'
_SINGLE_SKILL_INSTRUCTION = 'The user has provided the following instruction alongside the skill invocation: '
_RUNTIME_NOTE = '\n\n[Runtime note:'
_BUNDLE_MARKER = ' skill bundle,'
_BUNDLE_USER_INSTRUCTION = '\nUser instruction: '
_BUNDLE_FIRST_SKILL_BLOCK = '\n\n[Loaded as part of the '
_SKILL_NAME_RE = re.compile(re.escape(_SKILL_INVOCATION_PREFIX) + r'"([^"]*)"')
_AUTO_LOAD_PREFIX = '[IMPORTANT: The "'
_AUTO_LOAD_SUFFIX_RE = re.compile(r'" skill is auto-loaded\. Follow its instructions for this session\.\]')
_SKILL_DIR_NOTE_END = 'then run them with the terminal tool using the absolute path.'
_TRAILING_BLOCK_ENDS = (
    ('[Skill config (', '\n]'),
    ('[Skill setup note: ', ']\n\n'),
    ('[This skill has supporting files', '/scripts/foo.js`).'),
)
_SKILL_EXCERPT_JOINT = '\x1e'


def _cut_between(text: str, marker: str, stop_marker: str, *, from_end: bool = False) -> str:
    idx = text.rfind(marker) if from_end else text.find(marker)
    if idx < 0:
        return ''
    tail = text[idx + len(marker):]
    stop = tail.find(stop_marker)
    part = tail[:stop] if stop >= 0 else tail
    part = part.split(_SKILL_EXCERPT_JOINT, 1)[0]
    return ' '.join(part.split())


def project_skill_invocation(text: str) -> str | None:
    """Collapse a Stock Hermes slash-skill or auto-loaded skill prompt to what the user typed."""
    if not isinstance(text, str) or not text:
        return None
    if text.startswith(_AUTO_LOAD_PREFIX):
        first_line = text.split('\n', 1)[0]
        if not _AUTO_LOAD_SUFFIX_RE.search(first_line):
            return None
        name_match = re.match(re.escape(_AUTO_LOAD_PREFIX) + r'([^"]*)"', text)
        name = (name_match.group(1) if name_match else '').strip()
        footer_end = text.rfind(_SKILL_DIR_NOTE_END)
        if footer_end < 0:
            return f'/{name}' if name else None
        tail = text[footer_end + len(_SKILL_DIR_NOTE_END):].lstrip()
        while True:
            block_end = next((end for start, end in _TRAILING_BLOCK_ENDS if tail.startswith(start)), None)
            if block_end is None:
                break
            cut = tail.find(block_end)
            tail = tail[cut + len(block_end):].lstrip() if cut >= 0 else ''
        cleaned = ' '.join(tail.split())
        if cleaned:
            return cleaned
        return f'/{name}' if name else None

    if not text.startswith(_SKILL_INVOCATION_PREFIX):
        return None
    match = _SKILL_NAME_RE.match(text)
    name = (match.group(1) if match else '').strip()
    if not name:
        return None
    label = name if name.startswith('/') else f'/{name}'
    if _BUNDLE_MARKER in text:
        instruction = _cut_between(text, _BUNDLE_USER_INSTRUCTION, _BUNDLE_FIRST_SKILL_BLOCK, from_end=False)
    elif _SINGLE_SKILL_MARKER in text:
        instruction = _cut_between(text, _SINGLE_SKILL_INSTRUCTION, _RUNTIME_NOTE, from_end=True)
    else:
        return None
    return f'{label} {instruction}' if instruction else label


def owner_digest(owner: dict[str, Any]) -> str:
    """Stable short digest binding a cursor to an exact canonical owner tuple."""
    raw = f"{owner.get('instance_id', '')}\n{owner.get('profile_id', '')}\n{owner.get('authority_epoch', '')}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _coerce_text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                kind = item.get('type')
                if kind in ('text', 'output_text', 'input_text') and isinstance(item.get('text'), str):
                    parts.append(item['text'])
                elif kind in ('image', 'image_url', 'input_image'):
                    parts.append('[image]')
                elif isinstance(item.get('text'), str):
                    parts.append(item['text'])
        return '\n'.join(parts)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _extract_raw_tool_media_paths(raw_row: dict[str, Any]) -> list[str]:
    """Extract media paths from full raw tool JSON BEFORE context truncation (R14-70)."""
    if raw_row.get('role') != 'tool':
        return []
    name = str(raw_row.get('tool_name') or raw_row.get('name') or '').strip()
    if name not in _MEDIA_PRODUCING_TOOLS:
        return []
    candidates_text: list[str] = []
    for field in ('content', 'display_content', 'context'):
        val = raw_row.get(field)
        if isinstance(val, str) and val.strip():
            candidates_text.append(val.strip())
        elif isinstance(val, (dict, list)):
            try:
                candidates_text.append(json.dumps(val, ensure_ascii=False))
            except (TypeError, ValueError):
                pass
    found: list[str] = []
    seen: set[str] = set()
    for raw_text in candidates_text:
        text = raw_text
        if text.startswith('<untrusted_tool_result'):
            close_idx = text.rfind('</untrusted_tool_result>')
            gt_idx = text.find('>')
            if 0 < gt_idx < close_idx:
                inner = text[gt_idx + 1:close_idx].strip()
                sep = inner.find('\n\n')
                text = inner[sep + 2:].strip() if sep >= 0 else inner
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        if not isinstance(parsed, dict) or parsed.get('success') is False:
            continue
        for key in ('host_image', 'image', 'video', 'screenshot_path', 'path', 'file_path', 'output_path'):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip() and val.strip() not in seen:
                seen.add(val.strip())
                found.append(val.strip())
        images_list = parsed.get('images')
        if isinstance(images_list, list):
            for item in images_list:
                if isinstance(item, str) and item.strip() and item.strip() not in seen:
                    seen.add(item.strip())
                    found.append(item.strip())
                elif isinstance(item, dict):
                    for sub_key in ('path', 'image', 'host_image', 'file_path'):
                        sub_val = item.get(sub_key)
                        if isinstance(sub_val, str) and sub_val.strip() and sub_val.strip() not in seen:
                            seen.add(sub_val.strip())
                            found.append(sub_val.strip())
                            break
        if found:
            break
    return found


_MAX_FIELD_BUDGET_CHARS = 512 * 1024


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ''
    encoded = text.encode('utf-8')
    if len(encoded) <= max_bytes:
        return text
    ellipsis = '…'
    ellipsis_bytes = len(ellipsis.encode('utf-8'))
    if max_bytes <= ellipsis_bytes:
        return encoded[:max_bytes].decode('utf-8', errors='ignore')
    cut = encoded[: max_bytes - ellipsis_bytes].decode('utf-8', errors='ignore')
    return cut + ellipsis


def _sanitize_json_value(
    value: Any,
    depth: int = 0,
    *,
    max_str_chars: int = _MAX_SANITIZED_STR_CHARS,
    max_items: int = _MAX_SANITIZED_COLLECTION_ITEMS,
    budget: list[int] | None = None,
) -> Any:
    if budget is None:
        budget = [_MAX_FIELD_BUDGET_CHARS]
    if depth > 16 or budget[0] <= 0:
        return None
    if value is None or type(value) in (bool, int):
        budget[0] -= 8
        return value
    if type(value) is str:
        allowed = min(max_str_chars, max(0, budget[0]))
        if len(value) > allowed:
            out_s = (value[:allowed] + '…') if allowed > 0 else '…'
            budget[0] = 0
            return out_s
        budget[0] -= max(1, len(value))
        return value
    if type(value) is float:
        budget[0] -= 8
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        out_list: list[Any] = []
        for item in value[:max_items]:
            if budget[0] <= 0:
                break
            out_list.append(
                _sanitize_json_value(
                    item,
                    depth + 1,
                    max_str_chars=max_str_chars,
                    max_items=max_items,
                    budget=budget,
                )
            )
        return out_list
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= max_items or budget[0] <= 0:
                break
            if isinstance(k, str):
                budget[0] -= max(1, len(k))
                out[k] = _sanitize_json_value(
                    v,
                    depth + 1,
                    max_str_chars=max_str_chars,
                    max_items=max_items,
                    budget=budget,
                )
        return out
    text = str(value)
    allowed = min(max_str_chars, max(0, budget[0]))
    if len(text) > allowed:
        budget[0] = 0
        return (text[:allowed] + '…') if allowed > 0 else '…'
    budget[0] -= max(1, len(text))
    return text


def _preserve_internal_media_dm(dm: Any) -> dict[str, Any] | None:
    if not isinstance(dm, dict):
        return None
    kept: dict[str, Any] = {}
    for k in (_INTERNAL_TOOL_MEDIA_KEY, _INTERNAL_BOUNDARY_MEDIA_KEY):
        if k in dm:
            kept[k] = dm[k]
    return kept or None


def _fit_single_row_to_budget(row: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    def _measure(candidate: dict[str, Any]) -> int:
        return len(json.dumps(candidate, ensure_ascii=False).encode('utf-8'))

    if _measure(row) <= max_bytes:
        return row

    # Pass 1: tighten nested metadata/tool collections while preserving internal media hints.
    trimmed = dict(row)
    orig_dm = trimmed.get('display_metadata')
    preserved_media = _preserve_internal_media_dm(orig_dm)
    for meta_key in ('tool_calls', 'tool_args', 'args', 'display_commentary', 'labels', 'display_metadata'):
        if meta_key in trimmed and trimmed[meta_key] is not None:
            trimmed[meta_key] = _sanitize_json_value(
                trimmed[meta_key],
                max_str_chars=1024,
                max_items=32,
                budget=[64 * 1024],
            )
    if preserved_media:
        dm_now = dict(trimmed['display_metadata']) if isinstance(trimmed.get('display_metadata'), dict) else {}
        dm_now.update(preserved_media)
        trimmed['display_metadata'] = dm_now
    if _measure(trimmed) <= max_bytes:
        return trimmed

    # Pass 2: drop optional heavy metadata; keep a truthy sentinel for non-empty tool_calls.
    for drop_key in ('reasoning', 'reasoning_content', 'display_commentary', 'tool_args', 'args', 'labels'):
        trimmed.pop(drop_key, None)
    orig_tc = row.get('tool_calls')
    if isinstance(orig_tc, list) and orig_tc:
        trimmed['tool_calls'] = [{'truncated': True, 'count': len(orig_tc)}]
    elif orig_tc is not None:
        trimmed.pop('tool_calls', None)
    if preserved_media:
        trimmed['display_metadata'] = dict(preserved_media)
    else:
        trimmed.pop('display_metadata', None)
    if _measure(trimmed) <= max_bytes:
        return trimmed

    # Pass 3: shrink text fields by exact UTF-8 byte budget so final payload is strictly <= max_bytes.
    text_keys = [k for k in ('display_content', 'context', 'text') if isinstance(trimmed.get(k), str)]
    if text_keys:
        shell = dict(trimmed)
        for k in text_keys:
            shell[k] = ''
        overhead = _measure(shell)
        avail = max(0, max_bytes - overhead - 64)
        per_key = avail // len(text_keys)
        for k in text_keys:
            trimmed[k] = _truncate_utf8(trimmed[k], per_key)
    if _measure(trimmed) <= max_bytes:
        return trimmed
    # Final safety guard if JSON escaping expanded multibyte/control chars.
    for k in ('display_content', 'context', 'text'):
        if isinstance(trimmed.get(k), str) and _measure(trimmed) > max_bytes:
            over = _measure(trimmed) - max_bytes
            cur_bytes = len(trimmed[k].encode('utf-8'))
            trimmed[k] = _truncate_utf8(trimmed[k], max(0, cur_bytes - over - 64))
    return trimmed


def needs_boundary_media_lookback(
    visible: list[tuple[int, dict[str, Any]]],
    selected: list[tuple[int, dict[str, Any]]],
    has_more_in_db: bool,
) -> bool:
    """Return True if selected[0] may depend on tool-generated media immediately preceding raw_messages[0]."""
    if not has_more_in_db or not selected:
        return False
    first_role = selected[0][1].get('role')
    if first_role not in ('assistant', 'tool'):
        return False
    boundary_count = len(visible) - len(selected)
    for _, prev_row in reversed(visible[:boundary_count]):
        p_role = prev_row.get('role')
        if p_role == 'tool':
            continue
        if p_role == 'assistant' and not str(prev_row.get('text') or '').strip() and prev_row.get('tool_calls'):
            continue
        # Hit a conversation boundary inside the current slice — no DB lookback needed.
        return False
    return True


def extract_trailing_tool_media(raw_slice: list[dict[str, Any]]) -> tuple[list[str], bool]:
    """Scan a preceding raw slice from newest to oldest for contiguous media-producing tool rows.

    Returns ``(paths_in_chronological_order, hit_stop_boundary)``.
    """
    collected: list[str] = []
    for idx in range(len(raw_slice) - 1, -1, -1):
        proj = project_display_row(raw_slice[idx], fallback_id=f'lb-{idx}')
        if proj is None:
            continue
        p_role = proj.get('role')
        if p_role == 'tool':
            dm = proj.get('display_metadata')
            paths = dm.get(_INTERNAL_TOOL_MEDIA_KEY) if isinstance(dm, dict) else None
            if isinstance(paths, list) and paths:
                collected = [str(p) for p in paths if isinstance(p, str) and p] + collected
            continue
        if p_role == 'assistant' and not str(proj.get('text') or '').strip() and proj.get('tool_calls'):
            continue
        return collected, True
    return collected, False


def _valid_row_id(value: Any) -> int | str | None:
    if type(value) is int and -SAFE_INT <= value <= SAFE_INT:
        return value
    if isinstance(value, str) and value and not any(ord(c) < 32 or ord(c) == 127 for c in value):
        return value
    return None


def compute_head_fingerprint(latest_raw_row: dict[str, Any] | None) -> str:
    """Deterministic fingerprint of the newest raw row in a session."""
    if not isinstance(latest_raw_row, dict):
        return 'empty'
    raw_id = latest_raw_row.get('row_id')
    if raw_id is None:
        raw_id = latest_raw_row.get('id')
    role = str(latest_raw_row.get('role') or '')
    timestamp = latest_raw_row.get('timestamp')
    content_source = (
        latest_raw_row['display_content']
        if isinstance(latest_raw_row.get('display_content'), str)
        else _coerce_text(latest_raw_row.get('content'))
    )
    content_hash = hashlib.sha256(content_source.encode('utf-8')).hexdigest()[:16]
    canonical = json.dumps(
        [raw_id, role, timestamp, content_hash],
        ensure_ascii=False,
        separators=(',', ':'),
        default=str,
    )
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]


def encode_cursor(
    *,
    secret_key: bytes,
    session_id: str,
    owner: dict[str, Any],
    raw_offset: int,
    head_fingerprint: str,
) -> str:
    """Create an opaque HMAC-SHA256 signed cursor bound to session, owner, and head."""
    payload = {
        'v': 1,
        's': session_id,
        'o': owner_digest(owner),
        'off': int(raw_offset),
        'hf': head_fingerprint,
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    ).rstrip(b'=').decode('ascii')
    sig = hmac.new(secret_key, encoded.encode('ascii'), hashlib.sha256).hexdigest()[:32]
    return f'{encoded}.{sig}'


def decode_cursor(
    cursor: str,
    *,
    secret_key: bytes,
    session_id: str,
    owner: dict[str, Any],
) -> dict[str, Any]:
    """Verify and decode a signed older_cursor; raises LocalProfilesError on error or drift."""
    if not isinstance(cursor, str) or '.' not in cursor or len(cursor) > 16384:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    encoded, _, sig = cursor.rpartition('.')
    if not encoded or len(sig) != 32:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    expected_sig = hmac.new(secret_key, encoded.encode('ascii'), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected_sig):
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    try:
        padding = '=' * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded + padding).decode('utf-8'))
    except Exception:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST') from None
    if (
        not isinstance(payload, dict)
        or payload.get('v') != 1
        or payload.get('s') != session_id
        or type(payload.get('off')) is not int
        or payload['off'] < 0
        or not isinstance(payload.get('hf'), str)
        or not payload['hf']
    ):
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    if payload.get('o') != owner_digest(owner):
        raise lp.LocalProfilesError('refresh_required')
    return payload


def project_display_row(raw_row: Any, fallback_id: str) -> dict[str, Any] | None:
    """Project one stock Hermes message dict into a mobile_view display row, or None if hidden."""
    if not isinstance(raw_row, dict):
        return None
    if (
        raw_row.get('display_kind') == 'hidden'
        or raw_row.get('model_only') is True
        or raw_row.get('hidden') is True
    ):
        return None
    raw_dm = raw_row.get('display_metadata')
    if isinstance(raw_dm, str):
        try:
            raw_dm = json.loads(raw_dm)
        except ValueError:
            raw_dm = None
    if isinstance(raw_dm, dict) and (raw_dm.get('hidden') is True or raw_dm.get('model_only') is True):
        return None
    role = raw_row.get('role')
    if role not in _ALLOWED_ROLES:
        return None

    row_id = _valid_row_id(raw_row.get('row_id'))
    if row_id is None:
        row_id = _valid_row_id(raw_row.get('id'))
    if row_id is None:
        row_id = fallback_id

    projected: dict[str, Any] = {'row_id': row_id, 'role': role}

    if role == 'tool':
        raw_name = raw_row.get('tool_name') or raw_row.get('name') or 'tool'
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else 'tool'
        media_paths = _extract_raw_tool_media_paths(raw_row)
        if isinstance(raw_row.get('display_content'), str):
            context = raw_row['display_content']
        elif isinstance(raw_row.get('context'), str):
            context = raw_row['context']
        elif isinstance(raw_row.get('tool_call_labels'), list):
            context = ', '.join(str(x) for x in raw_row['tool_call_labels'] if x is not None)
        else:
            context = _coerce_text(raw_row.get('content'))
        if len(context) > _MAX_TOOL_CONTEXT_CHARS:
            context = context[:_MAX_TOOL_CONTEXT_CHARS] + '…'
        projected['name'] = name
        projected['context'] = context
        if media_paths:
            dm = dict(raw_dm) if isinstance(raw_dm, dict) else {}
            dm[_INTERNAL_TOOL_MEDIA_KEY] = media_paths
            projected['display_metadata'] = _sanitize_json_value(dm)
    else:
        text = (
            raw_row['display_content']
            if isinstance(raw_row.get('display_content'), str)
            else _coerce_text(raw_row.get('content'))
        )
        if role == 'user':
            collapsed = project_skill_invocation(text)
            if collapsed is not None:
                text = collapsed
                projected['display_content'] = collapsed
                projected['display_kind'] = raw_row.get('display_kind') or 'skill_invocation'
        projected['text'] = text

    for key in DISPLAY_FIELDS:
        if key in projected or key not in raw_row or raw_row[key] is None:
            continue
        if key in _SKIP_PROJECTED_FIELDS:
            continue
        if key == 'content':
            continue
        if role == 'tool' and key == 'display_content' and isinstance(raw_row[key], str):
            val = raw_row[key]
            projected[key] = val[:_MAX_TOOL_CONTEXT_CHARS] + '…' if len(val) > _MAX_TOOL_CONTEXT_CHARS else val
            continue
        projected[key] = _sanitize_json_value(raw_row[key])

    return projected


_NON_CONVERSATIONAL_KINDS = frozenset({
    'hidden', 'model_switch', 'auto_continue', 'personality_switch',
    'async_delegation_complete', 'process_complete', 'failed_turn',
})


def _is_visible_conversation_row(raw_row: Any, projected: dict[str, Any] | None) -> bool:
    if projected is None or not isinstance(raw_row, dict):
        return False
    if projected.get('role') not in ('user', 'assistant'):
        return False
    if raw_row.get('display_kind') in _NON_CONVERSATIONAL_KINDS:
        return False
    if projected['role'] == 'assistant' and projected.get('tool_calls') and not projected['text'].strip():
        metadata = projected.get('display_metadata')
        return bool(isinstance(metadata, dict) and metadata.get('reply_media'))
    return True


def project_view_page(
    raw_messages: list[dict[str, Any]],
    *,
    session_id: str,
    owner: dict[str, Any],
    limit: int = 15,
    cursor: str | None = None,
    raw_offset: int = 0,
    fetch_limit: int = 76,
    latest_raw_row: dict[str, Any] | None = None,
    secret_key: bytes,
    execution: dict[str, Any] | None = None,
    stream: dict[str, Any] | None = None,
    is_initial_head: bool = False,
    has_more_in_db: bool | None = None,
    preceding_boundary_media: list[str] | None = None,
) -> dict[str, Any]:
    """Build and strictly validate a ``session.view.page`` payload from stock REST rows."""
    if not isinstance(raw_messages, list) or type(limit) is not int or not 1 <= limit <= 15:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    if type(raw_offset) is not int or raw_offset < 0:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')

    head_row = latest_raw_row if latest_raw_row is not None else (
        raw_messages[-1] if (raw_offset == 0 and raw_messages) else None
    )
    hf = compute_head_fingerprint(head_row)

    if cursor is not None:
        decoded = decode_cursor(cursor, secret_key=secret_key, session_id=session_id, owner=owner)
        if decoded['hf'] != hf:
            raise lp.LocalProfilesError('refresh_required')

    total_in_slice = len(raw_messages)
    visible: list[tuple[int, dict[str, Any]]] = []
    seen_ids: set[tuple[type, Any]] = set()
    for idx, raw_row in enumerate(raw_messages):
        tail_pos = raw_offset + (total_in_slice - 1 - idx)
        row = project_display_row(raw_row, fallback_id=f'raw-{tail_pos}')
        if row is None:
            continue
        rid_key = (type(row['row_id']), row['row_id'])
        if rid_key in seen_ids:
            row = {**row, 'row_id': f"{row['row_id']}-{tail_pos}"}
            rid_key = (type(row['row_id']), row['row_id'])
        seen_ids.add(rid_key)
        visible.append((tail_pos, row))

    selected = visible[-limit:] if len(visible) > limit else list(visible)
    # R14-32 / R15-59: enforce serialized UTF-8 byte budget so a page never exceeds Android's 4 MiB cap.
    byte_trimmed = False
    while len(selected) > 1:
        est = len(json.dumps([row for _, row in selected], ensure_ascii=False).encode('utf-8'))
        if est <= _MAX_PAGE_JSON_BYTES:
            break
        selected = selected[1:]
        byte_trimmed = True
    if len(selected) == 1:
        only_pos, only_row = selected[0]
        fitted = _fit_single_row_to_budget(only_row, _MAX_PAGE_JSON_BYTES)
        if fitted is not only_row:
            selected = [(only_pos, fitted)]

    # R14-31 / R15-24: carry over contiguous preceding media-producing tool paths across page boundary.
    boundary_count = len(visible) - len(selected)
    if selected and (boundary_count > 0 or preceding_boundary_media):
        boundary_media: list[str] = []
        hit_stop = False
        for _, prev_row in reversed(visible[:boundary_count]):
            p_role = prev_row.get('role')
            if p_role == 'tool':
                dm = prev_row.get('display_metadata')
                paths = dm.get(_INTERNAL_TOOL_MEDIA_KEY) if isinstance(dm, dict) else None
                if isinstance(paths, list) and paths:
                    boundary_media = [str(p) for p in paths if isinstance(p, str) and p] + boundary_media
                continue
            if p_role == 'assistant' and not str(prev_row.get('text') or '').strip() and prev_row.get('tool_calls'):
                continue
            hit_stop = True
            break
        if not hit_stop and preceding_boundary_media:
            boundary_media = [str(p) for p in preceding_boundary_media if isinstance(p, str) and p] + boundary_media
        if boundary_media:
            first_pos, first_row = selected[0]
            updated_first = dict(first_row)
            existing_dm = updated_first.get('display_metadata')
            dm_copy = dict(existing_dm) if isinstance(existing_dm, dict) else {}
            dm_copy[_INTERNAL_BOUNDARY_MEDIA_KEY] = boundary_media
            updated_first['display_metadata'] = dm_copy
            selected[0] = (first_pos, updated_first)

    returned_messages = [row for _, row in selected]
    has_more_in_batch = len(visible) > len(selected)
    more_in_db = (total_in_slice >= fetch_limit) if has_more_in_db is None else bool(has_more_in_db)
    if selected:
        has_older = has_more_in_batch or more_in_db
        if has_older and len(visible) < limit and not byte_trimmed:
            source_returned = min(limit, total_in_slice)
        else:
            source_returned = len(returned_messages)
        next_raw_offset = selected[0][0] + 1
    else:
        has_older = more_in_db
        source_returned = min(limit, total_in_slice) if has_older else 0
        next_raw_offset = raw_offset + total_in_slice

    older_cursor: str | None = None
    if has_older:
        older_cursor = encode_cursor(
            secret_key=secret_key,
            session_id=session_id,
            owner=owner,
            raw_offset=next_raw_offset,
            head_fingerprint=hf,
        )

    visible_head: str | None = None
    if raw_offset == 0 or is_initial_head:
        for raw_row in reversed(raw_messages):
            proj = project_display_row(raw_row, fallback_id='vh')
            if _is_visible_conversation_row(raw_row, proj):
                visible_head = f'vis-{compute_head_fingerprint(raw_row)}'
                break
        if visible_head is None and not more_in_db:
            visible_head = 'empty'

    exec_state = (execution or {}).get('state', 'unknown')
    if exec_state not in ('running', 'idle', 'unknown'):
        exec_state = 'unknown'
    exec_gen = (execution or {}).get('execution_generation')
    if type(exec_gen) is not int or exec_gen < 0:
        exec_gen = None

    replay_epoch = (stream or {}).get('replay_epoch')
    if not isinstance(replay_epoch, str) or not replay_epoch:
        replay_epoch = None
    last_seq = (stream or {}).get('last_sequence')
    if type(last_seq) is not int or last_seq < 0:
        last_seq = None

    page = {
        'schema_version': 1,
        'available': True,
        'session_id': session_id,
        'owner': {
            'instance_id': owner['instance_id'],
            'profile_id': owner['profile_id'],
            'authority_epoch': owner['authority_epoch'],
        },
        'coverage': 'owner-passive-display-window-v1',
        'authoritative_display': True,
        'atomic': False,
        'messages': returned_messages,
        'pagination': {
            'limit': limit,
            'returned': len(returned_messages),
            'source_returned': source_returned,
            'has_older': has_older,
            'older_cursor': older_cursor,
        },
        'window': {
            'upper_bound': 'empty' if hf == 'empty' else f'head-{hf}',
            'history_generation': hf,
            'projection_version': 'canonical-display-v1',
            **({'visible_head': visible_head} if visible_head is not None else {}),
        },
        'raw_state': {
            'known': True,
            'is_empty': raw_offset == 0 and total_in_slice == 0,
        },
        'execution': {
            'state': exec_state,
            'execution_generation': exec_gen,
            'inflight': None,
        },
        'stream': {
            'replay_epoch': replay_epoch,
            'last_sequence': last_seq,
        },
    }

    try:
        return parse_session_view_page(page, session_id=session_id, owner=owner, limit=limit, cursor=cursor)
    except ViewPageInvalid as exc:
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY') from exc
