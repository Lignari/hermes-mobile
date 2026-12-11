"""Strict V3 mobile inputs. No generic dispatcher or filesystem interpretation."""
import hashlib
import json
import re

OPAQUE_MAX = 4096
METADATA_OPERATIONS = frozenset({'rename', 'sidebar', 'archive', 'delete',
                                 'workspace', 'branch', 'appearance'})
PROFILE_OPERATIONS = frozenset({'project_create', 'layout', 'session_create'})
CONTROL_OPERATIONS = frozenset({'clarify', 'queued_cancel'})


def literal_id(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > OPAQUE_MAX
            or any(ord(c) < 32 for c in value)):
        raise ValueError('invalid literal identifier')
    return value


def pc_path(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 4096
            or any(ord(c) < 32 for c in value)):
        raise ValueError('invalid PC folder')
    # Never normalize PC paths on the bridge, derive cwd from titles, or expand ~.
    return value


def metadata_payload(operation, payload):
    if operation not in METADATA_OPERATIONS or not isinstance(payload, dict):
        raise ValueError('unsupported metadata operation')
    if operation == 'rename':
        if (set(payload) != {'title'} or not isinstance(payload['title'], str)
                or not payload['title'].strip() or len(payload['title']) > 100
                or any(ord(c) < 32 for c in payload['title'])):
            raise ValueError('invalid title')
    elif operation == 'sidebar':
        if not payload or set(payload) - {'pinned', 'unread'} or any(type(v) is not bool for v in payload.values()):
            raise ValueError('invalid sidebar flags')
    elif operation == 'archive':
        key = 'archived'
        if set(payload) != {key} or type(payload[key]) is not bool:
            raise ValueError('invalid metadata flag')
    elif operation == 'delete':
        if payload:
            raise ValueError('delete payload must be empty')
    elif operation == 'workspace':
        if set(payload) != {'cwd'}:
            raise ValueError('workspace requires exact cwd')
        pc_path(payload['cwd'])
    elif operation == 'branch':
        if set(payload) - {'title'}:
            raise ValueError('only whole-conversation branch is supported')
        if 'title' in payload:
            metadata_payload('rename', payload)
    elif operation == 'appearance' and (
            set(payload) != {'color'} or (payload['color'] is not None and
            (not isinstance(payload['color'], str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}', payload['color'])))):
        raise ValueError('appearance requires a six-digit hex color or null')
    return dict(payload)


def project_payload(payload):
    allowed = {'name', 'folders', 'slug', 'primary_path', 'description', 'icon', 'color', 'board_slug', 'use'}
    if not isinstance(payload, dict) or set(payload) - allowed or not {'name', 'folders'} <= set(payload):
        raise ValueError('invalid project fields')
    if (not isinstance(payload['name'], str) or not payload['name'].strip()
            or len(payload['name']) > 100 or any(ord(c) < 32 for c in payload['name'])):
        raise ValueError('invalid project name')
    folders = payload['folders']
    if not isinstance(folders, list) or not 1 <= len(folders) <= 32:
        raise ValueError('project requires PC folders')
    for folder in folders:
        pc_path(folder)
    if len(set(folders)) != len(folders):
        raise ValueError('duplicate literal folders')
    if 'use' in payload and payload['use'] is not False:
        raise ValueError('mobile project creation never activates the PC project')
    for key in allowed - {'name', 'folders', 'use'}:
        if key in payload and (not isinstance(payload[key], str) or len(payload[key]) > 4096
                               or any(ord(c) < 32 for c in payload[key])):
            raise ValueError('invalid project field')
    if 'primary_path' in payload and payload['primary_path'] not in folders:
        raise ValueError('primary_path must be one of the exact folders')
    return {**payload, 'use': False}


def layout_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {'kind', 'ids'}
            or payload['kind'] not in {'recents', 'pinned', 'projects'}
            or not isinstance(payload['ids'], list) or len(payload['ids']) > 1000):
        raise ValueError('invalid layout')
    for item in payload['ids']:
        literal_id(item)
    if len(set(payload['ids'])) != len(payload['ids']):
        raise ValueError('duplicate layout identifiers')
    return {'kind': payload['kind'], 'ids': list(payload['ids'])}


def clarify_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {'prompt_id', 'execution_generation', 'answer'}
            or type(payload['execution_generation']) is not int or not 0 <= payload['execution_generation'] <= 9007199254740991
            or not isinstance(payload['answer'], str) or len(payload['answer']) > 16384):
        raise ValueError('native clarify.respond accepts only a string answer')
    literal_id(payload['prompt_id'])
    return dict(payload)


def validate_intent(operation, payload):
    if operation in METADATA_OPERATIONS:
        return metadata_payload(operation, payload)
    if operation == 'project_create':
        return project_payload(payload)
    if operation == 'layout':
        return layout_payload(payload)
    if operation == 'clarify':
        return clarify_payload(payload)
    if operation == 'queued_cancel':
        if (not isinstance(payload, dict) or set(payload) != {'admission_id', 'queued_only'}
                or payload['queued_only'] is not True):
            raise ValueError('strict queued cancellation requires exact admission')
        literal_id(payload['admission_id'])
        return dict(payload)
    if operation == 'session_create':
        if (not isinstance(payload, dict) or set(payload) - {'title', 'cwd'}
                or not isinstance(payload.get('title'), str) or len(payload['title']) > 200):
            raise ValueError('invalid session create')
        if 'cwd' in payload:
            pc_path(payload['cwd'])
        return dict(payload)
    raise ValueError('unsupported durable operation')


def canonical_reply(snapshot, reply_to, text):
    if reply_to is None:
        return text
    if (not isinstance(reply_to, dict) or set(reply_to) - {'message_id', 'excerpt'}
            or 'message_id' not in reply_to or type(reply_to['message_id']) not in (str, int)):
        raise ValueError('invalid reply reference')
    mid = reply_to['message_id']
    if isinstance(mid, str):
        literal_id(mid)
    matches = [m for m in snapshot.get('messages', []) if isinstance(m, dict)
               and type(m.get('id')) is type(mid) and m.get('id') == mid
               and m.get('role') in {'user', 'assistant'} and not m.get('hidden')
               and not (isinstance(m.get('display_metadata'), dict) and m['display_metadata'].get('model_only'))
               and isinstance(m.get('text'), str) and m['text'].strip()]
    if len(matches) != 1:
        raise ValueError('reply target is not a unique same-session visible message')
    visible = matches[0]['text']
    excerpt = reply_to.get('excerpt', visible[:4000])
    if not isinstance(excerpt, str) or not excerpt or len(excerpt) > 4000 or excerpt not in visible:
        raise ValueError('reply excerpt must be exact visible text')
    # The owner has no reply_to wire field. This explicit text becomes the actual
    # canonical user row; the original literal message ID is not rewritten/indexed.
    return ('[Quoted reply context; message_id=' + json.dumps(mid, ensure_ascii=False) + ']\n'
            + '\n'.join('> ' + line for line in excerpt.splitlines())
            + '\n[End quoted reply context]\n\n' + text)


def artifact_range(header, size):
    """RFC 9110 single bytes range. ValueError -> 416; no multipart amplification."""
    if not isinstance(header, str) or not re.fullmatch(r'bytes=(?:[0-9]+-[0-9]*|-[0-9]+)', header):
        raise ValueError('unsupported byte range')
    first, last = header[6:].split('-')
    if size <= 0:
        raise ValueError('empty artifact range')
    if not first:
        suffix = int(last)
        if suffix <= 0:
            raise ValueError('empty suffix range')
        return max(0, size - suffix), size - 1
    start = int(first)
    end = min(size - 1, int(last)) if last else size - 1
    if start >= size or end < start:
        raise ValueError('unsatisfiable range')
    return start, end


def content_sha(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()
