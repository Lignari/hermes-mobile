"""Closed HM-7 read contract, shared by the inbound SDK broker and the API."""
import math
import re

from .mobile_view import ViewPageInvalid, integer, opaque, parse_session_view_page
from .session_metadata_gate import literal, valid_channel_params

HEADER = 'X-Hermes-Profile-Ref'
CAPABILITY = 'local_profiles_v1'
WRITE_CAPABILITY = 'local_profiles_write_v1'
CATALOGUE = 'mobile.profiles.list'
CATALOGUE_PATH = '/mobile/v1/profiles'
INVENTORY = 'session.list'
VIEW = 'session.view.page'
STATE = 'session.state.read'
CREATE = 'session.create'
DECIDE = 'approval.respond'
CLARIFY = 'clarify.respond'
MUTATE = 'session.mutate'
INTERRUPT = 'session.interrupt'
SUBMIT = 'prompt.submit'
RECEIPT = 'prompt.receipt'
LIST_LIMIT = 100
_SUBMISSION_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_B64 = re.compile(r'[A-Za-z0-9+/]+={0,2}')

ERROR_STATUS = {
    'LOCAL_PROFILES_GRANT_REQUIRED': 403,
    'LOCAL_PROFILES_GRANT_CHANGED': 403,
    'BLOCKED_PROFILE_ROUTE': 403,
    'BLOCKED_PROFILE': 403,
    'BLOCKED_PARAMS': 422,
    'BLOCKED_PROFILE_METHOD': 409,
    'BLOCKED_SDK_FEATURE_UNAVAILABLE': 503,
    'BLOCKED_PROFILE_UNAVAILABLE': 503,
    'LOCAL_PROFILES_CHANNEL_CHANGED': 503,
    'LOCAL_PROFILES_INVALID_REPLY': 503,
    'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE': 503,
    'LOCAL_PROFILES_INVALID_REQUEST': 422,
    'LOCAL_PROFILES_LIST_CURSOR_UNAVAILABLE': 409,
    'LOCAL_PROFILES_STALE_PROMPT': 409,
    'LOCAL_PROFILES_DESKTOP_REQUIRED': 403,
    'HISTORY_CHANGED_CONFLICT': 409,
    'refresh_required': 409,
}
PRODUCER_ERRORS = frozenset({'BLOCKED_PROFILE_ROUTE', 'BLOCKED_PROFILE_UNAVAILABLE',
    'BLOCKED_PROFILE_METHOD', 'BLOCKED_SDK_FEATURE_UNAVAILABLE', 'BLOCKED_PROFILE',
    'BLOCKED_PARAMS', 'refresh_required'})


class LocalProfilesError(RuntimeError):
    """Only a safe, enumerated diagnostic; never a payload or raw exception."""

    def __init__(self, code):
        if code not in ERROR_STATUS:
            raise ValueError('unknown local profile diagnostic')
        super().__init__(code)
        self.code = code


def valid_ref(value):
    return isinstance(value, str) and re.fullmatch(r'[\x21-\x2B\x2D-\x7E]{1,256}', value) is not None


def addressed_read(method, path):
    return method == 'GET' and (
        path == '/mobile/v1/sessions'
        or path == '/mobile/v1/requests'
        or path == '/mobile/v1/skills'
        or path == '/mobile/v1/projects'
        or re.fullmatch(r'/mobile/v1/sessions/.+/view', path) is not None
        or re.fullmatch(r'/mobile/v1/sessions/.+/operations', path) is not None
        or re.fullmatch(r'/mobile/v1/sessions/.+/files', path) is not None
        or re.fullmatch(r'/mobile/v1/sessions/.+/controls', path) is not None
        or re.fullmatch(r'/mobile/v1/artifacts/[^/]+', path) is not None
        or re.fullmatch(r'/mobile/v1/reply-media/rm_[0-9a-f]{32}', path) is not None
        or re.fullmatch(r'/mobile/v1/sessions/.+/voice/[A-Za-z0-9_-]{1,128}(?:/audio)?', path) is not None
        or re.fullmatch(r'/mobile/v1/sessions/.+/speech/[A-Za-z0-9_-]{1,128}(?:/audio)?', path) is not None
    )


def addressed_write(method, path):
    return (
        method == 'POST' and (
            path == '/mobile/v1/sessions'
            or path == '/mobile/v1/uploads'
            or re.fullmatch(r'/mobile/v1/sessions/.+/submissions', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/interrupt', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/mutate', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/controls', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/steer', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/compact', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/compress', path) is not None
            or re.fullmatch(r'/mobile/v1/requests/[^/]+/decisions', path) is not None
            or re.fullmatch(r'/mobile/v1/requests/[^/]+/clarify', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/voice/[A-Za-z0-9_-]{1,128}(?:/review)?', path) is not None
            or re.fullmatch(r'/mobile/v1/sessions/.+/speech/[A-Za-z0-9_-]{1,128}', path) is not None
        )
        or method == 'GET' and re.fullmatch(r'/mobile/v1/submissions/.+', path) is not None
        or method == 'DELETE' and re.fullmatch(r'/mobile/v1/artifacts/[^/]+', path) is not None
    )


def addressed_allowed(method, path):
    return addressed_read(method, path) or addressed_write(method, path)


def valid_addressed_write_params(method, params):
    if not isinstance(params, dict) or 'profile' in params:
        return False
    if method == SUBMIT:
        text = params.get('text')
        sub = params.get('submission_id')
        keys = set(params)
        if not ({'session_id', 'text', 'submission_id'} <= keys
                <= {'session_id', 'text', 'submission_id', 'image_attachment', 'image_attachments'}
                and literal(params.get('session_id'))
                and isinstance(text, str) and bool(text.strip()) and len(text.encode('utf-8')) <= 65536
                and isinstance(sub, str) and _SUBMISSION_ID.fullmatch(sub) is not None):
            return False

        def _valid_img(att) -> bool:
            if (not isinstance(att, dict) or set(att) != {'content_base64', 'filename', 'ext'}
                    or att.get('ext') not in ('png', 'jpg')
                    or not isinstance(att.get('filename'), str)
                    or re.fullmatch(r'mobile(?:_[1-5])?\.' + att['ext'], att['filename']) is None
                    or not isinstance(att.get('content_base64'), str)
                    or not 0 < len(att['content_base64']) <= 6990508
                    or _B64.fullmatch(att['content_base64']) is None):
                return False
            return True

        if 'image_attachment' in params and not _valid_img(params['image_attachment']):
            return False
        if 'image_attachments' in params:
            atts = params['image_attachments']
            if not isinstance(atts, list) or not 1 <= len(atts) <= 5 or not all(_valid_img(a) for a in atts):
                return False
        return True
    if method == RECEIPT:
        aid = params.get('admission_id')
        return (set(params) == {'session_id', 'admission_id'}
                and literal(params.get('session_id'))
                and isinstance(aid, str) and bool(aid.strip()) and len(aid) <= 512
                and not any(ord(c) < 32 or ord(c) == 127 for c in aid))
    if method == CREATE:
        keys = set(params)
        req_id = params.get('request_id')
        title = params.get('title')
        project_id = params.get('project_id')
        return ({'request_id'} <= keys <= {'request_id', 'title', 'project_id'}
                and isinstance(req_id, str) and _SUBMISSION_ID.fullmatch(req_id) is not None
                and (title is None or (isinstance(title, str) and bool(title.strip()) and len(title) <= 100
                                       and not any(ord(c) < 32 or ord(c) == 127 for c in title)))
                and (project_id is None or (isinstance(project_id, str) and bool(project_id.strip()) and len(project_id) <= 256
                                            and not any(ord(c) < 32 or ord(c) == 127 for c in project_id))))
    if method == DECIDE:
        gen = params.get('execution_generation')
        pid = params.get('prompt_id')
        return (set(params) == {'session_id', 'execution_generation', 'prompt_id', 'choice'}
                and literal(params.get('session_id'))
                and type(gen) is int and gen >= 0
                and isinstance(pid, str) and bool(pid.strip()) and len(pid) <= 512
                and not any(ord(c) < 32 or ord(c) == 127 for c in pid)
                and params.get('choice') in ('once', 'deny'))
    if method == CLARIFY:
        gen = params.get('execution_generation')
        pid = params.get('prompt_id')
        ans = params.get('answer')
        return (set(params) == {'session_id', 'execution_generation', 'prompt_id', 'answer'}
                and literal(params.get('session_id'))
                and type(gen) is int and gen >= 0
                and isinstance(pid, str) and bool(pid.strip()) and len(pid) <= 512
                and not any(ord(c) < 32 or ord(c) == 127 for c in pid)
                and isinstance(ans, str) and bool(ans.strip()) and len(ans) <= 4096
                and not any((ord(c) < 32 and c not in '\n\t') or ord(c) == 127 for c in ans))
    if method == MUTATE:
        op = params.get('operation')
        if op == 'rename':
            title = params.get('title')
            return (set(params) == {'session_id', 'operation', 'title'}
                    and literal(params.get('session_id'))
                    and isinstance(title, str) and bool(title.strip()) and len(title) <= 160
                    and not any(ord(c) < 32 or ord(c) == 127 for c in title))
        if op == 'sidebar':
            return (set(params) == {'session_id', 'operation', 'pinned'}
                    and literal(params.get('session_id'))
                    and type(params.get('pinned')) is bool)
        return False
    if method == INTERRUPT:
        gen = params.get('execution_generation')
        return (set(params) == {'session_id', 'execution_generation'}
                and literal(params.get('session_id'))
                and type(gen) is int and gen >= 0)
    return False


def project_write_receipt(raw, *, requested_session_id, submission_id, profile_ref, expected_admission_id=None):
    from .receipts import project_native

    if not isinstance(raw, dict):
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    inner = raw.get('receipt')
    target_session = raw.get('session_id') or requested_session_id
    if not isinstance(inner, dict) or not literal(target_session):
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    try:
        projected = project_native(inner, target_session, expected_admission_id)
    except ValueError:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY') from None
    aid = projected.get('admission_id')
    if not isinstance(aid, str) or not aid.strip() or len(aid) > 512:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    public_status = 'running' if projected['status'] == 'started' else projected['status']
    result = {
        'submission_id': submission_id,
        'admission_id': aid,
        'session_id': target_session,
        'profile_ref': profile_ref,
        'status': public_status,
        'native_status': projected.get('native_status', projected['status']),
        'outcome': projected.get('outcome'),
        'authority_epoch': raw.get('authority_epoch'),
        'execution_generation': inner.get('execution_generation'),
        'source': 'canonical_prompt_receipt',
    }
    # project_native validates the terminal outcome and exposes only the numeric row ID.
    if 'persisted_turn' in projected:
        result['persisted_turn'] = projected['persisted_turn']
    return result


def valid_addressed_params(method, params):
    if not isinstance(params, dict) or 'profile' in params:
        return False
    if method == INVENTORY:
        keys = set(params)
        if not ({'scope', 'limit'} <= keys <= {'scope', 'limit', 'cursor'}):
            return False
        if params['scope'] != 'stored' or type(params['limit']) is not int or not 1 <= params['limit'] <= LIST_LIMIT:
            return False
        if 'cursor' in params and params['cursor'] is not None:
            c = params['cursor']
            if not isinstance(c, str) or not c or len(c) > 512:
                return False
        return True
    if method == VIEW:
        cursor = params.get('cursor', '')
        compact_ops = params.get('compact_ops')
        if compact_ops is not None and type(compact_ops) is not bool:
            return False
        channel_params = {k: v for k, v in params.items() if k != 'compact_ops'}
        return (isinstance(cursor, str) and len(cursor) <= 16384
                and valid_channel_params(VIEW, {**channel_params, 'profile': 'default'}))
    if method == STATE:
        return set(params) == {'session_id'} and literal(params.get('session_id'))
    return False


def catalogue(raw):
    if set(raw) != {'profiles'} or not isinstance(raw['profiles'], list) or len(raw['profiles']) > 513:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    rows = {}
    for row in raw['profiles']:
        if (not isinstance(row, dict) or set(row) != {'profile_ref', 'label'}
                or not valid_ref(row['profile_ref']) or not opaque(row['label'])
                or len(row['label']) > 64 or row['profile_ref'] in rows):
            raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
        rows[row['profile_ref']] = row['label']
    return rows


def inventory(raw):
    rows = raw.get('sessions')
    if raw.get('scope') != 'stored' or not isinstance(rows, list) or len(rows) > LIST_LIMIT:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    sessions = {}
    for row in rows:
        if not isinstance(row, dict) or not literal(row.get('session_id')):
            raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
        sid = row['session_id']
        title = row.get('title')
        state = row.get('state')
        fields = {'session_id': sid, 'title': title if isinstance(title, str) else None,
                  'state': state if state in ('idle', 'running', 'unknown') else 'unknown'}
        for field in ('pinned', 'archived', 'unread', 'needs_input'):
            if type(row.get(field)) is bool:
                fields[field] = row[field]
        for field in ('pending_approvals', 'pending_clarifies'):
            val = row.get(field)
            if type(val) is int and 0 <= val <= 1000:
                fields[field] = val
        for field in ('project_id', 'project_name'):
            val = row.get(field)
            if (isinstance(val, str) and val.strip() and len(val) <= 256
                    and not any(ord(c) < 32 or ord(c) == 127 for c in val)):
                fields[field] = val.strip()
        active_tool = row.get('active_tool')
        if (isinstance(active_tool, str) and active_tool.strip() and len(active_tool.strip()) <= 80
                and not any(ord(c) < 32 or ord(c) == 127 for c in active_tool)):
            fields['active_tool'] = active_tool.strip()
        for field in ('started_at', 'last_active'):
            value = row.get(field)
            if (type(value) is int and integer(value)
                    or type(value) is float and math.isfinite(value) and value >= 0):
                fields[field] = value
        sessions.setdefault(sid, fields)
    next_cursor = raw.get('next_cursor')
    if not (isinstance(next_cursor, str) and 0 < len(next_cursor) <= 512):
        next_cursor = None
    pagination_available = bool(raw.get('pagination_available') is True and next_cursor is not None)
    if pagination_available:
        complete = raw.get('has_more') is False and next_cursor is None
    else:
        # Unpaginated bounded window (legacy stubs or final page without cursor).
        complete = raw.get('has_more') is False and (raw.get('pagination_available') is True or len(rows) < LIST_LIMIT)
    return {'sessions': list(sessions.values()), 'coverage': 'owner-bounded-local-profile-inventory',
            'has_more': not complete, 'complete': complete, 'next_cursor': next_cursor,
            'pagination_available': pagination_available, 'atomic': False, 'presentation_available': False,
            'order_available': False, 'order': None}


def view(raw, params, *, instance_id):
    owner = raw.get('owner')
    if not isinstance(owner, dict) or owner.get('instance_id') != instance_id:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY')
    canonical = {key: owner.get(key) for key in ('instance_id', 'profile_id', 'authority_epoch')}
    # In addressed replies the optional native profile is informational; neither
    # the phone nor the bridge uses it as a route. Preserve the canonical owner.
    try:
        return parse_session_view_page({key: value for key, value in raw.items() if key != 'profile'},
                                       session_id=params['session_id'], owner=canonical,
                                       limit=params['limit'], cursor=params.get('cursor'))
    except ViewPageInvalid:
        raise LocalProfilesError('LOCAL_PROFILES_INVALID_REPLY') from None
