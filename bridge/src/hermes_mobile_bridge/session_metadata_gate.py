"""Narrow same-authority session metadata channel, never a generic mutation proxy."""


def valid_metadata_params(params):
    required = {"profile", "session_id", "request_id", "expected_revision", "operation", "payload"}
    if (
        not isinstance(params, dict)
        or not required <= set(params)
        or set(params) - required - {"expected_generation"}
    ):
        return False
    if params["profile"] != "default":
        return False
    if not literal(params['session_id']) or not literal(params['request_id'], 128):
        return False
    for key in ("expected_revision", "expected_generation"):
        if key in params and (
            type(params[key]) is not int or not 0 <= params[key] <= 9007199254740991
        ):
            return False
    operation, payload = params["operation"], params["payload"]
    if not isinstance(payload, dict):
        return False
    if operation == "rename":
        return (
            set(payload) == {"title"}
            and literal(payload['title'], 100)
        )
    if operation == "sidebar":
        return (
            bool(payload)
            and not set(payload) - {"pinned", "unread"}
            and all(type(v) is bool for v in payload.values())
        )
    if operation == "archive":
        return set(payload) == {"archived"} and type(payload["archived"]) is bool
    if operation == 'delete':
        return not payload and 'expected_generation' in params
    if operation == 'workspace':
        return (set(payload) == {'cwd'} and literal(payload['cwd'], 4096)
                and 'expected_generation' in params)
    if operation == 'branch':
        return (not set(payload) - {'title'} and
                ('title' not in payload or literal(payload['title'], 100))
                and 'expected_generation' in params)
    if operation == 'appearance':
        return set(payload) == {'color'} and color(payload['color'])
    return False


# Independent opt-in channel gates, in addition to the global mutation gate.
CHANNEL_GATES = {
    'session.metadata.read': 'metadata', 'session.presentation.read': 'presentation',
    'projects.list': 'projects', 'projects.get': 'projects', 'projects.tree': 'projects',
    'projects.project_sessions': 'projects', 'projects.create': 'projects',
    'session.export': 'export', 'session.layout.read': 'layout', 'session.layout.write': 'layout',
    'clarify.respond': 'clarify', 'session.inventory.page': 'inventory',
    'session.history.page': 'history', 'session.view.page': 'history', 'document.attach_bytes': 'documents', 'prompt.cancel': 'cancel',
}
CHANNEL_MUTATIONS = {'projects.create', 'session.layout.write', 'clarify.respond', 'document.attach_bytes', 'prompt.cancel'}


def literal(value, limit=2048):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def valid_base_params(method, params):
    """Existing canonical verbs, restricted to fields the bridge actually uses."""
    if method == 'runtime.describe':
        return params == {}
    if not isinstance(params, dict) or params.get('profile') != 'default':
        return False
    required, optional = {'profile'}, set()
    if method == 'session.create':
        required |= {'source', 'request_id'}
        optional |= {'cwd', 'cwd_explicit'}
        if params.get('source') != 'gui' or not literal(params.get('request_id'), 128):
            return False
        if 'cwd' in params and not literal(params['cwd'], 4096):
            return False
        if 'cwd_explicit' in params and (params['cwd_explicit'] is not True or 'cwd' not in params):
            return False
    elif method == 'session.list':
        required |= {'scope', 'limit'}
        if (params.get('scope') not in ('live', 'stored') or type(params.get('limit')) is not int
                or not 1 <= params['limit'] <= 200):
            return False
    elif method == 'session.info':
        required.add('session_id')
    elif method == 'session.resume':
        required |= {'session_id', 'display_projection'}
        if params.get('display_projection') is not True:
            return False
    elif method == 'prompt.submit':
        required |= {'session_id', 'submission_id', 'text'}
        optional.add('attachments')
        if not literal(params.get('submission_id')) or not isinstance(params.get('text'), str) or not params['text'].strip():
            return False
        if 'attachments' in params:
            refs = params['attachments']
            if (not isinstance(refs, list) or len(refs) > 1 or any(not isinstance(ref, dict)
                    or set(ref) != {'path', 'mime'} or not literal(ref['path'], 4096)
                    or ref['mime'] not in ('image/png', 'image/jpeg', 'application/pdf') for ref in refs)):
                return False
    elif method == 'prompt.receipt':
        required |= {'session_id', 'admission_id', 'include_result'}
        if not literal(params.get('admission_id')) or type(params.get('include_result')) is not bool:
            return False
    elif method in ('approval.respond', 'session.interrupt'):
        required |= {'session_id', 'execution_generation'}
        value = params.get('execution_generation')
        if type(value) is not int or not 0 <= value <= 9007199254740991:
            return False
        if method == 'approval.respond':
            required |= {'prompt_id', 'choice'}
            if not literal(params.get('prompt_id')) or params.get('choice') not in ('once', 'deny'):
                return False
    else:
        return False
    return (required <= set(params) and not set(params) - required - optional
            and ('session_id' not in required or literal(params['session_id'])))


def ids(value):
    return (isinstance(value, list) and len(value) <= 10000
            and all(literal(item) for item in value) and len(value) == len(set(value)))


def color(value):
    import re
    return value is None or isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value) is not None


def valid_channel_params(method, params):
    if not isinstance(params, dict) or params.get('profile') != 'default':
        return False
    required, optional = {'profile'}, set()
    if method == 'session.view.page':
        return ({'profile', 'session_id', 'limit'} <= set(params)
                and not set(params) - {'profile', 'session_id', 'limit', 'cursor'}
                and literal(params.get('session_id')) and type(params.get('limit')) is int
                and 1 <= params['limit'] <= 15
                and ('cursor' not in params or isinstance(params['cursor'], str)
                     and bool(params['cursor'])
                     and not any(ord(c) < 32 or ord(c) == 127 for c in params['cursor'])))
    if method == 'session.inventory.page':
        return (set(params) == {'profile', 'limit', 'offset', 'archived'}
                and type(params.get('limit')) is int and 1 <= params['limit'] <= 100
                and type(params.get('offset')) is int and 0 <= params['offset'] <= 2147483647
                and params.get('archived') == 'include')
    if method == 'session.history.page':
        return (set(params) == {'profile', 'session_id', 'limit', 'offset', 'order', 'include_compacted'}
                and literal(params.get('session_id')) and type(params.get('limit')) is int
                and 1 <= params['limit'] <= 500 and type(params.get('offset')) is int
                and 0 <= params['offset'] <= 2147483647
                and params.get('order') == 'asc' and params.get('include_compacted') is True)
    if method == 'prompt.cancel':
        return (set(params) == {'profile', 'session_id', 'admission_id', 'queued_only'}
                and literal(params.get('session_id')) and literal(params.get('admission_id'))
                and params.get('queued_only') is True)
    if method == 'document.attach_bytes':
        from .documents import valid_document_wire
        return valid_document_wire(params)
    if method in {'session.metadata.read', 'session.export'}:
        required.add('session_id')
    if method == 'clarify.respond':
        required |= {'session_id', 'prompt_id', 'execution_generation', 'answer'}
        generation = params.get('execution_generation')
        if (not literal(params.get('prompt_id')) or type(generation) is not int
                or not 0 <= generation <= 9007199254740991
                or not isinstance(params.get('answer'), str) or len(params['answer']) > 16384):
            return False
    elif method == 'session.export':
        required |= {'format', 'redact'}
        if params.get('format') not in {'md', 'json', 'html'} or params.get('redact') is not True:
            return False
    elif method == 'projects.get':
        required.add('id')
    elif method == 'projects.tree':
        optional |= {'preview_limit', 'session_limit'}
    elif method == 'projects.project_sessions':
        required.add('project_id')
        optional.add('session_limit')
    elif method == 'projects.create':
        required |= {'name', 'folders', 'use'}
        optional |= {'slug', 'primary_path', 'description', 'icon', 'color', 'board_slug'}
        if (params.get('use') is not False or not literal(params.get('name'), 100)
                or not isinstance(params.get('folders'), list) or not 1 <= len(params['folders']) <= 100
                or not all(literal(path, 4096) for path in params['folders'])):
            return False
        for key in optional & set(params):
            if not literal(params[key], 4096 if key == 'primary_path' else 2048):
                return False
        if 'primary_path' in params and params['primary_path'] not in params['folders']:
            return False
    elif method == 'session.layout.write':
        required |= {'request_id', 'kind', 'ids'}
        if (params.get('kind') not in {'recents', 'pinned', 'projects'}
                or not ids(params.get('ids')) or not literal(params.get('request_id'), 128)):
            return False
    elif method not in CHANNEL_GATES:
        return False
    if not required <= set(params) or set(params) - required - optional:
        return False
    for key in ('session_id', 'id', 'project_id'):
        if key in required and not literal(params[key]):
            return False
    for key in ('preview_limit', 'session_limit'):
        if key in params and (type(params[key]) is not int or not 0 <= params[key] <= 500):
            return False
    return True
