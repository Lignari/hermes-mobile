"""Frozen passive view DTO validation. No history projection or persistent state."""
import math

from .session_metadata_gate import literal

SAFE_INT = 9007199254740991
DISPLAY_FIELDS = {'row_id', 'role', 'text', 'content', 'display_content', 'display_commentary', 'name', 'context', 'args', 'labels',
                  'timestamp', 'display_kind', 'display_metadata', 'tool_calls', 'tool_call_id',
                  'tool_name', 'tool_args', 'reasoning', 'reasoning_content', 'reasoning_details',
                  'codex_reasoning_items', 'codex_message_items'}


class ViewPageInvalid(ValueError):
    pass


def invalid():
    raise ViewPageInvalid('passive view unavailable')


def integer(value):
    return type(value) is int and 0 <= value <= SAFE_INT


def opaque(value):
    return (isinstance(value, str) and bool(value)
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def fields(value, names):
    if not isinstance(value, dict) or not set(names) <= set(value):
        invalid()
    return {name: value[name] for name in names}


def json_value(value, depth=0):
    if depth > 32:
        invalid()
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, list):
        return [json_value(item, depth + 1) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: json_value(item, depth + 1) for key, item in value.items()}
    invalid()


def display_row(row):
    fields(row, ['row_id', 'role'])
    rid = row['row_id']
    if not (type(rid) is str and bool(rid) or type(rid) is int and -SAFE_INT <= rid <= SAFE_INT):
        invalid()
    if row['role'] not in ('user', 'assistant', 'system', 'tool'):
        invalid()
    if row['role'] == 'tool':
        if not isinstance(row.get('name'), str) or not isinstance(row.get('context'), str):
            invalid()
    elif not isinstance(row.get('text'), str):
        invalid()
    return json_value({key: value for key, value in row.items() if key in DISPLAY_FIELDS})


def parse_session_view_page(raw, *, session_id, owner, limit=15, cursor=None):
    if not literal(session_id) or not integer(limit) or not 1 <= limit <= 15:
        invalid()
    result = fields(raw, ['schema_version', 'available', 'session_id', 'owner', 'coverage',
                         'authoritative_display', 'atomic', 'messages', 'pagination', 'window',
                         'raw_state', 'execution', 'stream'])
    actual_owner = fields(raw['owner'], ['instance_id', 'profile_id', 'authority_epoch'])
    if (type(raw['schema_version']) is not int or raw['schema_version'] != 1
            or raw['available'] is not True or raw['session_id'] != session_id
            or raw['authoritative_display'] is not True or raw['atomic'] is not False
            or raw['coverage'] != 'owner-passive-display-window-v1'
            or not opaque(actual_owner['instance_id']) or not opaque(actual_owner['profile_id'])
            or not integer(actual_owner['authority_epoch']) or actual_owner != owner):
        invalid()
    p = fields(raw['pagination'], ['limit', 'returned', 'source_returned', 'has_older', 'older_cursor'])
    if (not isinstance(raw['messages'], list) or not integer(p['limit']) or p['limit'] != limit
            or not integer(p['returned']) or p['returned'] != len(raw['messages']) or p['returned'] > limit
            or not integer(p['source_returned']) or p['source_returned'] > limit
            or type(p['has_older']) is not bool):
        invalid()
    if p['has_older']:
        if not opaque(p['older_cursor']) or p['older_cursor'] == cursor or p['source_returned'] == 0:
            invalid()
    elif p['older_cursor'] is not None:
        invalid()
    w = fields(raw['window'], ['upper_bound', 'history_generation', 'projection_version'])
    if (not opaque(w['upper_bound']) or not opaque(w['history_generation'])
            or w['projection_version'] != 'canonical-display-v1'):
        invalid()
    if 'visible_head' in raw['window']:
        vh = raw['window']['visible_head']
        if vh is not None and not opaque(vh):
            invalid()
        w['visible_head'] = vh
    r = fields(raw['raw_state'], ['known', 'is_empty'])
    if (type(r['known']) is not bool or (type(r['is_empty']) is not bool if r['known'] else r['is_empty'] is not None)
            or r['is_empty'] is True and (p['returned'] or p['source_returned'] or p['has_older'])):
        invalid()
    e = fields(raw['execution'], ['state', 'execution_generation', 'inflight'])
    if (e['state'] not in ('running', 'idle', 'unknown')
            or e['execution_generation'] is not None and not integer(e['execution_generation'])
            # Nonempty inflight has no frozen element schema yet: fail closed.
            or e['inflight'] is not None and (not isinstance(e['inflight'], list) or e['inflight'])):
        invalid()
    s = fields(raw['stream'], ['replay_epoch', 'last_sequence'])
    if (s['replay_epoch'] is not None and not opaque(s['replay_epoch'])
            or s['last_sequence'] is not None and not integer(s['last_sequence'])):
        invalid()
    messages = [display_row(row) for row in raw['messages']]
    if len({(type(row['row_id']), row['row_id']) for row in messages}) != len(messages):
        invalid()
    result.update(owner=actual_owner, messages=messages, pagination=p, window=w, raw_state=r,
                  execution={**e, 'inflight': None if e['inflight'] is None else []}, stream=s)
    if 'profile' in raw:
        if raw['profile'] != 'default':
            invalid()
        result['profile'] = 'default'
    return result
