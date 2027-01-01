"""Pure passive view projection from stock Hermes REST messages to mobile_view DTO.

Zero Core imports, zero I/O. Transforms stock ``GET /api/sessions/{id}/messages``
rows into the exact ``owner-passive-display-window-v1`` contract validated by
``mobile_view.parse_session_view_page``.
"""
from __future__ import annotations

import base64
import contextlib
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
_MEDIA_PRODUCING_TOOLS = frozenset({
    'image_generate', 'video_generate', 'browser_screenshot',
    'write_file', 'create_file', 'save_file',
    'export_file', 'generate_pdf', 'generate_document', 'render_chart',
})
# Secret names that the plain words below miss: SECRET_KEY, ENCRYPTION_KEY, DB_PASS, MYSQL_PWD, "...;Pwd=".
# A bare "pass" or "pwd" stays readable, because it usually means a test count or the working directory.
_OP_EXTRA_KEY = (
    r'secret[_-]?key(?:[_-]?base)?'
    r'|(?:encryption|encrypt|decryption|signing|master|account|role|hmac|jwt|aes|fernet)[_-]?key'
    r'|passphrase|(?<=[_;])pwd'
    r'|(?:db|database|pg|postgres|mysql|mariadb|mongo|redis|smtp|imap|mail|ftp|ssh|admin|root|user|proxy|ldap'
    r'|auth|login|store|key)[_-]?pass'
    r'|(?-i:(?<=[A-Z0-9]_)PASS)'
)
_SECRET_OP_KEY_RE = re.compile(
    r'(?:token|secret|password|passwd|api[_-]?key|\bauth\b|auth[_-]?key|authorization|cookie|credential|private[_-]?key|bearer|access[_-]?key'
    rf'|^pass$|(?:{_OP_EXTRA_KEY})(?![A-Za-z0-9]))',
    re.IGNORECASE,
)
# Tool results are usually JSON inside JSON, so quotes arrive escaped (\", \\\") and a token can follow a
# literal \n, where \b does not match. Keep these patterns in step with redactOperationText on Android.
_OP_QUOTE = r"""\\{0,8}["']"""
_OP_START = r'(?:\b|(?<=\\[nrt]))'
_OP_JWT_START = r'(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt]))'
_OP_USER_COLON_GUARD = rf'(?=(?:{_OP_QUOTE})?[^\s"\':]{{1,128}}:)(?!(?:{_OP_QUOTE})?\d{{1,10}}:\d{{1,10}}\b)'
_SECRET_OP_INLINE_RE = re.compile(
    r'(?:'
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)'
    rf'|{_OP_START}Bearer\s+[A-Za-z0-9._~+/=-]{{8,}}'
    rf'|{_OP_JWT_START}eyJ[A-Za-z0-9_-]{{8,}}\.eyJ[A-Za-z0-9_-]{{8,}}\.[A-Za-z0-9_-]{{8,}}(?![A-Za-z0-9_-])'
    rf'|{_OP_START}(?:sk-proj-|sk-ant-|sk-[A-Za-z0-9_-]{{12,}}|sk_[0-9a-f]{{16,}}|gh[pousr]_[A-Za-z0-9]{{12,}}|github_pat_[A-Za-z0-9_]{{12,}}|wk1_[A-Za-z0-9._-]{{8,}}|AIza[0-9A-Za-z_-]{{35}}|AKIA[0-9A-Z]{{16}}|tskey-[A-Za-z0-9_-]{{8,}}|xox[baprs]-[A-Za-z0-9-]{{8,}})\b'
    r')',
    re.IGNORECASE,
)
_SECRET_OP_AUTH_RE = re.compile(
    rf"""(Authorization(?:{_OP_QUOTE})?\s*[:=]\s*(?:{_OP_QUOTE})?(?:Bearer|Basic|Token)\s+)(?!\[redacted\])[^\s"',;}}\]\\]+""",
    re.IGNORECASE,
)
# Any scheme (postgres://, redis://, ...). The user may be empty and the password may hold a raw "@".
_SECRET_OP_URL_CRED_RE = re.compile(r'(:(?:\\{0,8}/){2}[^/\s:@"\'?#;,()\]}>]{0,256}:)[^/\s"\'?#;,()\]}>]+(@)')
_SECRET_OP_CLI_FLAG_RE = re.compile(
    rf'(?:--?(?:password|passwd|token|api[-_]?key|secret|auth|{_OP_EXTRA_KEY})\s+'
    # curl -u / --user name:password, but not git push -u, python -u, docker --user 1000:1000 or pip --user.
    rf'|-u\s+{_OP_USER_COLON_GUARD}'
    rf'|--(?:proxy-)?user(?:\s+|=){_OP_USER_COLON_GUARD}'
    r'|\bsshpass\s+(?-i:-p)(?:\s+|(?=\S))'
    r'|\b(?:mysql|mysqldump|mysqladmin)\b(?:[^\r\n;&|]{0,120}?)\s(?-i:-p)(?!\s))',
    re.IGNORECASE,
)
_SECRET_OP_KV_RE = re.compile(
    r'(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|cookie|auth[_-]?key'
    rf'|{_OP_EXTRA_KEY}|(?<=["\'])pass(?={_OP_QUOTE}\s*:\s*{_OP_QUOTE}))\b'
    rf'(?:{_OP_QUOTE})?\s*[:=]\s*',
    re.IGNORECASE,
)


def _operation_quote_length(text: str, at: int) -> int:
    """Length of an optionally escaped quote (", \", \\\") at ``at``, or 0 when there is none."""
    i = at
    n = len(text)
    while i < n and i - at < 8 and text[i] == '\\':
        i += 1
    return (i - at + 1) if (i < n and text[i] in ('"', "'")) else 0


def _is_unquoted_escape_stop(text: str, at: int) -> bool:
    """True when ``at`` starts an escaped quote or JSON line/tab escape (\\n, \\r, \\t)."""
    i = at
    n = len(text)
    while i < n and i - at < 8 and text[i] == '\\':
        i += 1
    return i > at and i < n and text[i] in ('"', "'", 'n', 'r', 't')


def _is_closing_operation_quote(text: str, end: int, quote: str, quote_backslashes: int, step: int) -> bool:
    """True when ``quote`` at ``end`` closes a string at the same JSON escape level (handles trailing \\\\)."""
    if not text.startswith(quote, end):
        return False
    qchar_pos = end + quote_backslashes
    bs = 0
    k = qchar_pos - 1
    while k >= 0 and text[k] == '\\':
        bs += 1
        k -= 1
    return bs >= quote_backslashes and (bs - quote_backslashes) % step == 0


def _mask_operation_values(text: str, prefix: re.Pattern[str], unquoted_stops: str, mask: str = '[redacted]') -> str:
    """Mirror Android's hand-written value scanner so Bridge and mobile stay 1:1 aligned."""
    out: list[str] = []
    copied = 0
    n = len(text)
    mask_len = len(mask)
    mask_lower = mask.lower()
    match = prefix.search(text)
    while match is not None:
        value_at = match.end()
        quote_len = _operation_quote_length(text, value_at)
        start = value_at + quote_len
        end = start
        if quote_len > 0:
            quote = text[value_at:start]
            quote_bs = quote_len - 1
            step = 2 * (quote_bs + 1)
            while (
                end < n
                and text[end] not in ('\n', '\r')
                and not _is_closing_operation_quote(text, end, quote, quote_bs, step)
            ):
                end += 1
        elif text[start:start + mask_len].lower() != mask_lower:
            while (
                end < n
                and not text[end].isspace()
                and text[end] not in unquoted_stops
                and (text[end] != '\\' or not _is_unquoted_escape_stop(text, end))
            ):
                end += 1
        if end - start >= (1 if quote_len > 0 else 3):
            out.append(text[copied:start])
            out.append(mask)
            copied = end
        match = prefix.search(text, max(end, value_at))
    if copied == 0:
        return text
    out.append(text[copied:])
    return ''.join(out)


_SECRET_OP_INLINE_TOKS = (
    '-----begin ', 'bearer', 'eyj', 'sk-', 'sk_', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_',
    'github_pat_', 'wk1_', 'aiza', 'akia', 'tskey-', 'xoxb-', 'xoxa-', 'xoxp-', 'xoxr-', 'xoxs-',
)
_SECRET_OP_CLI_TOKS = ('pass', 'token', 'key', 'secret', 'auth', 'pwd', '-u', 'user', 'mysql')
_SECRET_OP_KV_TOKS = ('token', 'secret', 'pass', 'key', 'cookie', 'pwd')
_SECRET_OP_CLI_FLAG_CHECK_RE = re.compile(r'(?:-[A-Za-z]|sshpass|mysql)', re.IGNORECASE)
_SECRET_OP_KV_SUFFIX_CHECK_RE = re.compile(
    r'(?:token|secret|pass(?:word|wd|phrase)?|key(?:[_-]?base)?|cookie|pwd)\b(?:\\{0,8}["\'])?\s*[:=]',
    re.IGNORECASE,
)


def redact_operation_text(text: str) -> str:
    """Mask inline tokens, JWTs, JSON/env/URL secrets, CLI flags, and private keys (M1, N4)."""
    if not isinstance(text, str) or not text:
        return ''
    masked = text
    low = masked.lower()
    if 'authorization' in low:
        next_masked = _SECRET_OP_AUTH_RE.sub(r'\1[redacted]', masked)
        if next_masked != masked:
            masked = next_masked
            low = masked.lower()
    if any(tok in low for tok in _SECRET_OP_INLINE_TOKS):
        next_masked = _SECRET_OP_INLINE_RE.sub('[redacted]', masked)
        if next_masked != masked:
            masked = next_masked
            low = masked.lower()
    if '@' in masked and ':' in masked:
        next_masked = _SECRET_OP_URL_CRED_RE.sub(r'\1[redacted]\2', masked)
        if next_masked != masked:
            masked = next_masked
            low = masked.lower()
    if '-' in masked and any(tok in low for tok in _SECRET_OP_CLI_TOKS) and _SECRET_OP_CLI_FLAG_CHECK_RE.search(masked):
        next_masked = _mask_operation_values(masked, _SECRET_OP_CLI_FLAG_RE, "'\"")
        if next_masked != masked:
            masked = next_masked
            low = masked.lower()
    if (':' in masked or '=' in masked) and any(tok in low for tok in _SECRET_OP_KV_TOKS) and _SECRET_OP_KV_SUFFIX_CHECK_RE.search(masked):
        masked = _mask_operation_values(masked, _SECRET_OP_KV_RE, "'\",;&}{)]")
    return masked


def _redact_tool_calls_list(tool_calls: Any) -> Any:
    """Redact secrets inside assistant tool_calls function.arguments / args before sending to mobile (N4)."""
    if not isinstance(tool_calls, list):
        return _redact_projected_arg_value(tool_calls)
    out: list[Any] = []
    for tc in tool_calls[:_MAX_SANITIZED_COLLECTION_ITEMS]:
        if not isinstance(tc, dict):
            out.append(_redact_projected_arg_value(tc))
            continue
        tc_copy = dict(tc)
        fn = tc_copy.get('function')
        if isinstance(fn, dict):
            fn_copy = dict(fn)
            if 'arguments' in fn_copy:
                raw_args = fn_copy['arguments']
                if isinstance(raw_args, str):
                    s = raw_args.strip()
                    if s.startswith('{'):
                        parsed = None
                        with contextlib.suppress(ValueError):
                            parsed = json.loads(s)
                        if isinstance(parsed, dict):
                            fn_copy['arguments'] = json.dumps(_redact_projected_arg_value(parsed), ensure_ascii=False)
                        else:
                            fn_copy['arguments'] = redact_operation_text(raw_args)
                    else:
                        fn_copy['arguments'] = redact_operation_text(raw_args)
                else:
                    fn_copy['arguments'] = _redact_projected_arg_value(raw_args)
            tc_copy['function'] = fn_copy
        for ak in ('arguments', 'args', 'tool_args'):
            if ak in tc_copy:
                tc_copy[ak] = _redact_projected_arg_value(tc_copy[ak])
        out.append(tc_copy)
    return out


def _redact_display_metadata(dm: Any) -> Any:
    """Redact every operation field inside display_metadata, also when it is stored as a JSON string (N4)."""
    if isinstance(dm, str):
        try:
            parsed = json.loads(dm)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            return json.dumps(_redact_display_metadata(parsed), ensure_ascii=False)
        return redact_operation_text(dm)
    if not isinstance(dm, dict):
        return dm
    out: dict[Any, Any] = {}
    for k, v in dm.items():
        if k in ('arguments', 'args', 'tool_args'):
            out[k] = _redact_projected_arg_value(v)
        elif k == 'display_text':
            out[k] = v  # The user's own message, shown as they wrote it.
        else:
            out[k] = _redact_metadata_value(k, v)
    return out


def _redact_metadata_value(key: Any, val: Any, depth: int = 0) -> Any:
    """Mask secrets but keep the shape, numbers and full length, which the client may rely on."""
    if isinstance(val, str):
        return '[redacted]' if val and _SECRET_OP_KEY_RE.search(str(key)) else redact_operation_text(val)
    if depth > 8:
        return '…' if isinstance(val, (dict, list)) else val
    if isinstance(val, dict):
        return {k: _redact_metadata_value(k, v, depth + 1) for k, v in val.items()}
    if isinstance(val, list):
        return [_redact_metadata_value(key, v, depth + 1) for v in val]
    return val


def _redact_projected_arg_value(val: Any, depth: int = 0) -> Any:
    if depth > 4:
        return '…'
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in list(val.items())[:12]:
            ks = str(k)
            if _SECRET_OP_KEY_RE.search(ks):
                out[ks] = '[redacted]'
            else:
                out[ks] = _redact_projected_arg_value(v, depth + 1)
        return out
    if isinstance(val, list):
        return [_redact_projected_arg_value(x, depth + 1) for x in val[:8]]
    if isinstance(val, str):
        cleaned = redact_operation_text(' '.join(val.split()))
        if len(cleaned) > 160:
            cleaned = cleaned[:159] + '…'
        return cleaned
    return val


def _unwrap_tool_result_text(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith('<untrusted_tool_result'):
        close_idx = text.rfind('</untrusted_tool_result>')
        gt_idx = text.find('>')
        if 0 < gt_idx < close_idx:
            inner = text[gt_idx + 1:close_idx].strip()
            sep = inner.find('\n\n')
            text = inner[sep + 2:].strip() if sep >= 0 else inner
    return text


def _detect_tool_error(raw_row: dict[str, Any], raw_text: str) -> bool:
    if raw_row.get('is_error') is True:
        return True
    raw_dm = raw_row.get('display_metadata')
    if isinstance(raw_dm, dict) and raw_dm.get('is_error') is True:
        return True
    status_str = str(raw_row.get('status') or (raw_dm.get('status') if isinstance(raw_dm, dict) else '') or '').strip().lower()
    if status_str in ('failed', 'error'):
        return True
    if raw_row.get('success') is False:
        return True
    unwrapped = _unwrap_tool_result_text(raw_text)
    if unwrapped.startswith('{'):
        try:
            parsed = json.loads(unwrapped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            if parsed.get('success') is False or parsed.get('is_error') is True:
                return True
            err_val = parsed.get('error')
            if isinstance(err_val, str) and err_val.strip():
                return True
            if isinstance(err_val, dict) and err_val:
                return True
            for code_key in ('exit_code', 'returncode', 'return_code'):
                code_val = parsed.get(code_key)
                if type(code_val) is int and code_val != 0:
                    return True
    return False


def _summarize_projected_tool_args(
    raw_row: dict[str, Any],
    tool_call_args_by_id: dict[str, Any] | None = None,
) -> str | None:
    raw_args: Any = None
    for key in ('tool_args', 'args', 'arguments'):
        if raw_row.get(key) is not None:
            raw_args = raw_row[key]
            break
    if raw_args is None and tool_call_args_by_id:
        tcid = raw_row.get('tool_call_id')
        if isinstance(tcid, str) and tcid in tool_call_args_by_id:
            raw_args = tool_call_args_by_id[tcid]
    if raw_args is None:
        raw_dm = raw_row.get('display_metadata')
        if isinstance(raw_dm, dict):
            raw_args = raw_dm.get('args_summary') or raw_dm.get('arguments') or raw_dm.get('args')
    if raw_args is None:
        return None
    if isinstance(raw_args, str):
        s = raw_args.strip()
        if s.startswith('{'):
            with contextlib.suppress(ValueError):
                raw_args = json.loads(s)
    if isinstance(raw_args, dict):
        redacted = _redact_projected_arg_value(raw_args)
        summary = ', '.join(f'{k}={v}' for k, v in redacted.items())
    else:
        summary = str(_redact_projected_arg_value(raw_args))
    summary = redact_operation_text(' '.join(summary.split())).strip()
    return summary[:240] if summary else None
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
    """Extract media paths from full raw tool JSON BEFORE context truncation (R14-70, M3)."""
    if raw_row.get('role') != 'tool':
        return []
    tool_name = str(raw_row.get('tool_name') or raw_row.get('name') or '').strip()
    if tool_name not in _MEDIA_PRODUCING_TOOLS:
        return []
    candidates_text: list[str] = []
    for field in ('content', 'display_content', 'context'):
        val = raw_row.get(field)
        if isinstance(val, str) and val.strip():
            candidates_text.append(val.strip())
        elif isinstance(val, (dict, list)):
            with contextlib.suppress(TypeError, ValueError):
                candidates_text.append(json.dumps(val, ensure_ascii=False))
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
        for key in (
            'host_image', 'image', 'video', 'screenshot_path',
            'path', 'file_path', 'output_path', 'saved_to', 'output_file',
        ):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip() and val.strip() not in seen:
                seen.add(val.strip())
                found.append(val.strip())
        for list_key in ('images', 'files', 'outputs', 'artifacts'):
            items = parsed.get(list_key)
            if isinstance(items, list):
                for item in items[:20]:
                    if isinstance(item, str) and item.strip() and item.strip() not in seen:
                        seen.add(item.strip())
                        found.append(item.strip())
                    elif isinstance(item, dict):
                        for sub_key in ('path', 'image', 'host_image', 'file_path', 'output_path'):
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


def needs_boundary_media_lookback_fast(
    raw_rows: list[dict[str, Any]],
    *,
    limit: int,
    compact_ops: bool,
    has_more_in_db: bool,
) -> bool:
    """Fast O(N) equivalent of ``needs_boundary_media_lookback`` without running display projection or redaction."""
    if not has_more_in_db or not raw_rows or limit < 1:
        return False
    items: list[tuple[str, bool]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            continue
        if (
            raw_row.get('display_kind') == 'hidden'
            or raw_row.get('model_only') is True
            or raw_row.get('hidden') is True
        ):
            continue
        raw_dm = raw_row.get('display_metadata')
        if isinstance(raw_dm, str):
            try:
                raw_dm = json.loads(raw_dm)
            except ValueError:
                raw_dm = None
        if isinstance(raw_dm, dict) and (raw_dm.get('hidden') is True or raw_dm.get('model_only') is True):
            continue
        role = raw_row.get('role')
        if role not in _ALLOWED_ROLES:
            continue
        if role == 'tool':
            effective_role = 'tool'
            is_compact_op = True
            is_passthru = True
        elif role == 'assistant':
            txt = (
                raw_row['display_content']
                if isinstance(raw_row.get('display_content'), str)
                else _coerce_text(raw_row.get('content'))
            )
            has_reply_media = isinstance(raw_dm, dict) and bool(raw_dm.get('reply_media'))
            is_empty_tc = bool(raw_row.get('tool_calls')) and not txt.strip()
            is_compact_op = is_empty_tc and not has_reply_media
            is_passthru = is_empty_tc
            effective_role = 'assistant'
        else:
            effective_role = role
            is_compact_op = False
            is_passthru = False
        if compact_ops and is_compact_op:
            if not items or items[-1] != ('tool', True):
                items.append(('tool', True))
        else:
            items.append((effective_role, is_passthru))
    if not items:
        return False
    boundary_count = max(0, len(items) - limit)
    first_role = items[boundary_count][0]
    if first_role not in ('assistant', 'tool'):
        return False
    for prev_role, prev_is_op in reversed(items[:boundary_count]):
        if prev_role == 'tool' or prev_is_op:
            continue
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
    anchor_id: int | str | None = None,
) -> str:
    """Create an opaque HMAC-SHA256 signed cursor bound to session, owner, and head."""
    payload: dict[str, Any] = {
        'v': 1,
        's': session_id,
        'o': owner_digest(owner),
        'off': int(raw_offset),
        'hf': head_fingerprint,
    }
    if anchor_id is not None and _valid_row_id(anchor_id) is not None:
        payload['aid'] = anchor_id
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
        or ('aid' in payload and _valid_row_id(payload.get('aid')) is None)
    ):
        raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
    if payload.get('o') != owner_digest(owner):
        raise lp.LocalProfilesError('refresh_required')
    return payload


def project_display_row(
    raw_row: Any,
    fallback_id: str,
    *,
    tool_call_args_by_id: dict[str, Any] | None = None,
    max_context_chars: int = _MAX_TOOL_CONTEXT_CHARS,
    compact_tool_summary: bool = False,
) -> dict[str, Any] | None:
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
            raw_context = raw_row['display_content']
        elif isinstance(raw_row.get('context'), str):
            raw_context = raw_row['context']
        elif isinstance(raw_row.get('tool_call_labels'), list):
            raw_context = ', '.join(str(x) for x in raw_row['tool_call_labels'] if x is not None)
        else:
            raw_context = _coerce_text(raw_row.get('content'))
        is_error = _detect_tool_error(raw_row, raw_context)
        if compact_tool_summary:
            dm: dict[str, Any] = {
                'is_error': is_error,
                'status': 'failed' if is_error else 'completed',
            }
            if media_paths:
                dm[_INTERNAL_TOOL_MEDIA_KEY] = media_paths
            projected['name'] = name
            projected['context'] = ''
            projected['display_metadata'] = _sanitize_json_value(dm)
            ts = raw_row.get('timestamp')
            if ts is not None:
                projected['timestamp'] = _sanitize_json_value(ts)
            return projected
        args_summary = _summarize_projected_tool_args(raw_row, tool_call_args_by_id)
        pre_limit = max_context_chars + 2048
        pre_clamped = len(raw_context) > pre_limit
        context_src = raw_context[:pre_limit] if pre_clamped else raw_context
        context = redact_operation_text(context_src)
        if len(context) > max_context_chars:
            context = context[:max_context_chars] + '…'
        elif pre_clamped and not context.endswith('…'):
            context = context + '…'
        projected['name'] = name
        projected['context'] = context
        dm = _redact_display_metadata(dict(raw_dm)) if isinstance(raw_dm, dict) else {}
        if media_paths:
            dm[_INTERNAL_TOOL_MEDIA_KEY] = media_paths
        dm['is_error'] = is_error
        dm['status'] = 'failed' if is_error else 'completed'
        if args_summary:
            dm['args_summary'] = args_summary
        projected['display_metadata'] = _sanitize_json_value(dm)
    else:
        text = (
            raw_row['display_content']
            if isinstance(raw_row.get('display_content'), str)
            else _coerce_text(raw_row.get('content'))
        )
        if compact_tool_summary and role == 'assistant' and raw_row.get('tool_calls'):
            has_reply_media = isinstance(raw_dm, dict) and bool(raw_dm.get('reply_media'))
            if not text.strip() and not has_reply_media:
                projected['text'] = ''
                raw_tcalls = raw_row.get('tool_calls')
                minimal_tcalls: list[dict[str, Any]] = []
                if isinstance(raw_tcalls, list):
                    for tc in raw_tcalls[:_MAX_SANITIZED_COLLECTION_ITEMS]:
                        if not isinstance(tc, dict):
                            continue
                        fn = tc.get('function')
                        cname = (fn.get('name') if isinstance(fn, dict) else None) or tc.get('name')
                        if isinstance(cname, str) and cname.strip():
                            minimal_tcalls.append({'function': {'name': cname.strip()}})
                projected['tool_calls'] = minimal_tcalls if minimal_tcalls else [{}]
                ts = raw_row.get('timestamp')
                if ts is not None:
                    projected['timestamp'] = _sanitize_json_value(ts)
                return projected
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
            raw_dc = raw_row[key]
            pre_limit = max_context_chars + 2048
            dc_clamped = len(raw_dc) > pre_limit
            val = redact_operation_text(raw_dc[:pre_limit] if dc_clamped else raw_dc)
            if len(val) > max_context_chars:
                projected[key] = val[:max_context_chars] + '…'
            elif dc_clamped and not val.endswith('…'):
                projected[key] = val + '…'
            else:
                projected[key] = val
            continue
        if role == 'tool' and key in ('args', 'tool_args'):
            projected[key] = _sanitize_json_value(_redact_projected_arg_value(raw_row[key]))
            continue
        if key == 'tool_calls':
            projected[key] = _sanitize_json_value(_redact_tool_calls_list(raw_row[key]))
            continue
        if key == 'display_metadata':
            projected[key] = _sanitize_json_value(_redact_display_metadata(raw_row[key]))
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


def _raw_row_id(raw_row: Any) -> int | str | None:
    if not isinstance(raw_row, dict):
        return None
    rid = _valid_row_id(raw_row.get('row_id'))
    if rid is not None:
        return rid
    return _valid_row_id(raw_row.get('id'))


def _is_operation_noise_row(projected: dict[str, Any]) -> bool:
    role = projected.get('role')
    if role == 'tool':
        return True
    if role == 'assistant' and not str(projected.get('text') or '').strip() and projected.get('tool_calls'):
        metadata = projected.get('display_metadata')
        if isinstance(metadata, dict) and metadata.get('reply_media'):
            return False
        return True
    return False


def _build_operation_group_entry(
    run: list[tuple[int, int | str | None, dict[str, Any]]],
) -> tuple[int, int | str | None, dict[str, Any]]:
    """Collapse a contiguous run of tool/tool_calls rows into one lightweight operation_group row."""
    oldest_tail_pos, oldest_raw_id, oldest_row = run[0]
    newest_tail_pos, newest_raw_id, newest_row = run[-1]

    tool_rows = [row for _, _, row in run if row.get('role') == 'tool']
    op_count = len(tool_rows)
    failed_count = 0
    tool_names: list[str] = []
    seen_names: set[str] = set()
    first_ts: Any = None
    last_ts: Any = None
    merged_media_paths: list[str] = []

    for _, _, row in run:
        ts = row.get('timestamp')
        if ts is not None and ts != '':
            if first_ts is None:
                first_ts = ts
            last_ts = ts
        if row.get('role') == 'tool':
            tname = str(row.get('name') or 'tool').strip() or 'tool'
            if tname not in seen_names:
                seen_names.add(tname)
                tool_names.append(tname)
            dm = row.get('display_metadata')
            if isinstance(dm, dict):
                if dm.get('is_error') is True or dm.get('status') == 'failed':
                    failed_count += 1
                mpaths = dm.get(_INTERNAL_TOOL_MEDIA_KEY)
                if isinstance(mpaths, list):
                    for mp in mpaths:
                        if isinstance(mp, str) and mp and mp not in merged_media_paths:
                            merged_media_paths.append(mp)

    if op_count == 0:
        # Pure assistant tool_calls-only run (e.g. pending/aborted tool turn): still count tool calls.
        for _, _, row in run:
            tcalls = row.get('tool_calls')
            if isinstance(tcalls, list):
                op_count += len(tcalls)
                for tc in tcalls:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get('function')
                    cname = (fn.get('name') if isinstance(fn, dict) else None) or tc.get('name')
                    if isinstance(cname, str) and cname.strip():
                        clean = cname.strip()
                        if clean not in seen_names:
                            seen_names.add(clean)
                            tool_names.append(clean)
        if op_count == 0:
            op_count = len(run)

    from_id = oldest_raw_id if oldest_raw_id is not None else oldest_row.get('row_id')
    to_id = newest_raw_id if newest_raw_id is not None else newest_row.get('row_id')
    group_row_id = f'opgrp-{from_id}-{to_id}' if (from_id is not None and to_id is not None) else f'opgrp-{oldest_tail_pos}-{newest_tail_pos}'

    dm_out: dict[str, Any] = {
        'operation_group': True,
        'operation_count': op_count,
        'failed_count': failed_count,
        'tool_names': tool_names[-4:],
        'from_row_id': str(from_id) if from_id is not None else None,
        'to_row_id': str(to_id) if to_id is not None else None,
        'status': 'failed' if failed_count > 0 else 'completed',
        'is_error': failed_count > 0,
    }
    if first_ts is not None:
        dm_out['first_timestamp'] = first_ts
    if last_ts is not None:
        dm_out['last_timestamp'] = last_ts
    if merged_media_paths:
        dm_out[_INTERNAL_TOOL_MEDIA_KEY] = merged_media_paths

    summary_row: dict[str, Any] = {
        'row_id': group_row_id,
        'role': 'tool',
        'name': tool_names[-1] if tool_names else 'operations',
        'context': '',
        'display_kind': 'operation_group',
        'display_metadata': _sanitize_json_value(dm_out),
    }
    if last_ts is not None:
        summary_row['timestamp'] = last_ts
    elif first_ts is not None:
        summary_row['timestamp'] = first_ts

    return (oldest_tail_pos, oldest_raw_id, summary_row)


def compact_visible_rows_to_groups(
    visible_entries: list[tuple[int, int | str | None, dict[str, Any]]],
) -> list[tuple[int, int | str | None, dict[str, Any]]]:
    """Collapse contiguous tool and empty tool_calls-only assistant rows into operation_group rows."""
    compacted: list[tuple[int, int | str | None, dict[str, Any]]] = []
    run: list[tuple[int, int | str | None, dict[str, Any]]] = []

    def _flush_run() -> None:
        nonlocal run
        if not run:
            return
        compacted.append(_build_operation_group_entry(run))
        run = []

    for entry in visible_entries:
        _, _, row = entry
        if _is_operation_noise_row(row):
            run.append(entry)
        else:
            _flush_run()
            compacted.append(entry)
    _flush_run()
    return compacted


def _extract_tool_call_args_map(raw_messages: list[dict[str, Any]]) -> dict[str, Any]:
    tool_call_args_by_id: dict[str, Any] = {}
    for raw_row in raw_messages:
        if isinstance(raw_row, dict) and raw_row.get('role') == 'assistant':
            tcalls = raw_row.get('tool_calls')
            if isinstance(tcalls, list):
                for tc in tcalls:
                    if not isinstance(tc, dict):
                        continue
                    tcid = tc.get('id') or tc.get('tool_call_id') or tc.get('call_id')
                    if not isinstance(tcid, str) or not tcid:
                        continue
                    fn = tc.get('function')
                    args_val = fn.get('arguments') if isinstance(fn, dict) and 'arguments' in fn else tc.get('arguments') or tc.get('args')
                    if args_val is not None:
                        tool_call_args_by_id[tcid] = args_val
    return tool_call_args_by_id


_MAX_OP_STEP_RESULT_PREVIEW_CHARS = 1200


def project_operation_steps_slice(
    raw_messages: list[dict[str, Any]],
    *,
    from_row_id: str,
    to_row_id: str,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    """Extract paginated, redacted operation steps between ``from_row_id`` and ``to_row_id`` inclusive."""
    from_s = str(from_row_id)
    to_s = str(to_row_id)
    start_idx: int | None = None
    end_idx: int | None = None
    for idx, raw_row in enumerate(raw_messages):
        rid = _raw_row_id(raw_row)
        if rid is None:
            continue
        rid_s = str(rid)
        if start_idx is None and rid_s == from_s:
            start_idx = idx
        if rid_s == to_s:
            end_idx = idx

    if start_idx is None or end_idx is None or start_idx > end_idx:
        return {
            'total': 0,
            'offset': offset,
            'limit': limit,
            'has_more': False,
            'operations': [],
        }

    # Include up to 2 preceding rows when building tool_call_args_by_id so the first tool row gets args_summary.
    args_map_slice = raw_messages[max(0, start_idx - 2):end_idx + 1]
    tool_call_args_by_id = _extract_tool_call_args_map(args_map_slice)

    steps: list[dict[str, Any]] = []
    for idx in range(start_idx, end_idx + 1):
        raw_row = raw_messages[idx]
        proj = project_display_row(
            raw_row,
            fallback_id=f'op-{idx}',
            tool_call_args_by_id=tool_call_args_by_id,
            max_context_chars=_MAX_OP_STEP_RESULT_PREVIEW_CHARS,
        )
        if proj is None or proj.get('role') != 'tool':
            continue
        dm = proj.get('display_metadata') if isinstance(proj.get('display_metadata'), dict) else {}
        is_error = bool(dm.get('is_error') is True or dm.get('status') == 'failed')
        status = 'failed' if is_error else str(dm.get('status') or 'completed')
        args_summary = dm.get('args_summary')
        if not isinstance(args_summary, str) or not args_summary.strip():
            args_summary = None
        raw_ctx = str(proj.get('context') or '').strip()
        if len(raw_ctx) > _MAX_OP_STEP_RESULT_PREVIEW_CHARS:
            result_preview: str | None = raw_ctx[:_MAX_OP_STEP_RESULT_PREVIEW_CHARS] + '…'
        else:
            result_preview = raw_ctx or None
        steps.append({
            'id': str(proj['row_id']),
            'tool_name': str(proj.get('name') or 'tool'),
            'status': status,
            'is_error': is_error,
            'args_summary': args_summary,
            'result_preview': result_preview,
            'timestamp': proj.get('timestamp'),
        })

    total = len(steps)
    sliced = steps[offset:offset + limit]
    return {
        'total': total,
        'offset': offset,
        'limit': limit,
        'has_more': (offset + limit) < total,
        'operations': sliced,
    }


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
    compact_ops: bool = False,
    frozen_head_fingerprint: str | None = None,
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
    effective_hf = frozen_head_fingerprint if (isinstance(frozen_head_fingerprint, str) and frozen_head_fingerprint) else hf

    if cursor is not None:
        decoded = decode_cursor(cursor, secret_key=secret_key, session_id=session_id, owner=owner)
        if frozen_head_fingerprint is None and decoded['hf'] != hf:
            raise lp.LocalProfilesError('refresh_required')

    total_in_slice = len(raw_messages)
    tool_call_args_by_id = None if compact_ops else _extract_tool_call_args_map(raw_messages)
    visible_entries: list[tuple[int, int | str | None, dict[str, Any]]] = []
    seen_ids: set[tuple[type, Any]] = set()
    for idx, raw_row in enumerate(raw_messages):
        tail_pos = raw_offset + (total_in_slice - 1 - idx)
        row = project_display_row(
            raw_row,
            fallback_id=f'raw-{tail_pos}',
            tool_call_args_by_id=tool_call_args_by_id,
            compact_tool_summary=compact_ops,
        )
        if row is None:
            continue
        rid_key = (type(row['row_id']), row['row_id'])
        if rid_key in seen_ids:
            row = {**row, 'row_id': f"{row['row_id']}-{tail_pos}"}
            rid_key = (type(row['row_id']), row['row_id'])
        seen_ids.add(rid_key)
        visible_entries.append((tail_pos, _raw_row_id(raw_row), row))

    if compact_ops:
        visible_entries = compact_visible_rows_to_groups(visible_entries)

    visible: list[tuple[int, dict[str, Any]]] = [(tp, row) for tp, _, row in visible_entries]
    selected_entries = visible_entries[-limit:] if len(visible_entries) > limit else list(visible_entries)
    # R14-32 / R15-59: enforce serialized UTF-8 byte budget so a page never exceeds Android's 4 MiB cap.
    byte_trimmed = False
    while len(selected_entries) > 1:
        est = len(json.dumps([row for _, _, row in selected_entries], ensure_ascii=False).encode('utf-8'))
        if est <= _MAX_PAGE_JSON_BYTES:
            break
        selected_entries = selected_entries[1:]
        byte_trimmed = True
    if len(selected_entries) == 1:
        only_pos, only_aid, only_row = selected_entries[0]
        fitted = _fit_single_row_to_budget(only_row, _MAX_PAGE_JSON_BYTES)
        if fitted is not only_row:
            selected_entries = [(only_pos, only_aid, fitted)]

    selected: list[tuple[int, dict[str, Any]]] = [(tp, row) for tp, _, row in selected_entries]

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
        anchor_id = selected_entries[0][1] if (compact_ops and selected_entries) else None
        older_cursor = encode_cursor(
            secret_key=secret_key,
            session_id=session_id,
            owner=owner,
            raw_offset=next_raw_offset,
            head_fingerprint=effective_hf,
            anchor_id=anchor_id,
        )

    visible_head: str | None = None
    if raw_offset == 0 or is_initial_head:
        for raw_row in reversed(raw_messages):
            if not isinstance(raw_row, dict) or raw_row.get('role') not in ('user', 'assistant'):
                continue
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
            'upper_bound': 'empty' if effective_hf == 'empty' else f'head-{effective_hf}',
            'history_generation': effective_hf,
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
