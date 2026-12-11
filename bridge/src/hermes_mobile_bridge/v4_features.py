"""V4 owner-page consumers and durable strict queued cancellation. Source-only."""
import hashlib
import json
import secrets
import time

from .feature_contracts import literal_id


def unavailable(message):
    from .hermes_adapter import BackendUnavailable
    return BackendUnavailable(message)


INVENTORY_COVERAGE = 'owner-http-supported-default-inventory'
HISTORY_COVERAGE = 'owner-display-history-page'
MAX_OFFSET = 2147483647


class OwnerPages:
    """Opaque ephemeral cursors: no caller-selected offset, no atomic snapshot claim.

    A bridge restart invalidates cursors and requires refresh. No private source or
    credential persistence; exact original caller/runtime/filter scopes are checked
    before owner dispatch. Seen IDs dedupe pinned backfill across requested windows.
    """
    def __init__(self):
        self.cursors = {}

    def get(self, token, scope):
        if token is None:
            return 0, frozenset()
        if not isinstance(token, str) or len(token) > 128:
            raise unavailable('invalid page cursor; refresh required')
        row = self.cursors.get(token)
        if row is None or row[0] < time.monotonic() or row[1] != scope:
            raise unavailable('page cursor expired or scope changed; refresh required')
        return row[2], row[3]

    def put(self, scope, offset, seen):
        now = time.monotonic()
        self.cursors = {k: v for k, v in self.cursors.items() if v[0] >= now}
        if len(self.cursors) >= 512:
            # Fail closed rather than evict a continuation and pretend completeness.
            raise unavailable('page cursor capacity reached; refresh required')
        if len(seen) > 100000:
            raise unavailable('inventory dedupe capacity reached; scope incomplete')
        token = secrets.token_urlsafe(32)
        self.cursors[token] = (now + 900, scope, offset, frozenset(seen))
        return token


def validate_page(raw, binding, coverage, offset, limit, session_id=None):
    owner = dict(zip(('instance_id', 'profile_id', 'authority_epoch'), binding[1:], strict=True))
    if (not isinstance(raw, dict) or type(raw.get('schema_version')) is not int
            or raw['schema_version'] != 1 or raw.get('available') is not True
            or raw.get('profile') != binding[0] or raw.get('owner') != owner
            or raw.get('coverage') != coverage or raw.get('atomic') is not False
            or (session_id is not None and raw.get('session_id') != session_id)):
        raise unavailable('owner page identity unavailable')
    rows = raw.get('messages' if session_id is not None else 'sessions')
    page = raw.get('pagination')
    if (not isinstance(rows, list) or not isinstance(page, dict)
            or type(page.get('limit')) is not int or page['limit'] != limit
            or type(page.get('offset')) is not int or page['offset'] != offset
            or type(page.get('returned')) is not int or page['returned'] != len(rows)
            or type(page.get('has_more')) is not bool):
        raise unavailable('source pagination unavailable')
    more, next_offset = page['has_more'], page.get('next_offset')
    # Core history uses raw source row windows, NOT the number of display rows.
    if ((more and (type(next_offset) is not int or next_offset != offset + limit
                   or next_offset > MAX_OFFSET)) or (not more and next_offset is not None)):
        raise unavailable('source continuation invalid')
    if session_id is None and (type(page.get('total')) is not int or page['total'] < 0
            or more != (offset + limit < page['total'])):
        raise unavailable('source inventory total unavailable')
    if session_id is not None and (type(page.get('source_returned')) is not int
            or not 0 <= page['source_returned'] <= limit
            or (more and page['source_returned'] != limit)
            or raw.get('authoritative_display') is not True):
        raise unavailable('authoritative source row continuation unavailable')
    return rows, page


class V4Features:
    async def _exact_read(self, session_id):
        literal_id(session_id)
        binding = self._binding()
        raw = await self._rpc('session.info', {'session_id': session_id})
        self._metadata_guard(binding, getattr(self, '_caller_authorize', None))
        if (raw.get('profile_id') != binding[2]
                or ('session_id' in raw and raw['session_id'] != session_id)):
            raise unavailable('canonical exact read owner mismatch')
        return {'session_id': session_id, 'source': 'canonical-session-info-exact-read'}

    async def exact_session_access(self, session_id, *, authorize=None):
        async def call():
            return await self._exact_read(session_id)
        return await self._caller_operation(call, authorize)

    def _page_cache(self):
        if not hasattr(self, '_owner_pages'):
            self._owner_pages = OwnerPages()
        return self._owner_pages

    def _page_scope(self, kind, intent_scope, binding, session_id=None):
        if (not isinstance(intent_scope, tuple) or len(intent_scope) != 2
                or intent_scope[0] != self._profile or not isinstance(intent_scope[1], str)
                or not intent_scope[1]):
            raise unavailable('exact page caller required')
        return (kind, intent_scope, binding, session_id,
                ('archived=include',) if kind == 'inventory' else ('asc', 'include_compacted=true'))

    async def session_inventory(self, *, cursor=None, authorize=None, intent_scope=None):
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            if (self._description or {}).get('mobile_inventory_available') is not True:
                if cursor is not None:
                    raise unavailable('source pagination unavailable; refresh required')
                return None
            scope = self._page_scope('inventory', intent_scope, binding)
            offset, seen = self._page_cache().get(cursor, scope)
            raw = await self._rpc('session.inventory.page', {'limit': 100, 'offset': offset, 'archived': 'include'})
            self._metadata_guard(binding, authorize)
            rows, page = validate_page(raw, binding, INVENTORY_COVERAGE, offset, 100)
            unique = {}
            allowed = {'session_id', 'title', 'state', 'source', 'started_at', 'last_active',
                       'message_count', 'input_tokens', 'output_tokens', 'actual_cost_usd',
                       'estimated_cost_usd', 'pinned', 'unread', 'archived',
                       '_lineage_root_id', '_lineage_ids', 'continuation_kind'}
            for row in rows:
                if not isinstance(row, dict):
                    raise unavailable('invalid source inventory row')
                sid = literal_id(row.get('session_id'))
                if row.get('profile', self._profile) != self._profile:
                    raise unavailable('foreign inventory row')
                if sid not in seen:
                    unique.setdefault(sid, {k: v for k, v in row.items() if k in allowed})
                    unique[sid].setdefault('state', 'unknown')
            # Display hydration is independently optional; never use it as membership.
            presentation_available = False
            try:
                source = await self._rpc('session.presentation.read', {})
                self._metadata_guard(binding, authorize)
                source_rows = source.get('sessions')
                if source.get('available') is True and isinstance(source_rows, list):
                    for row in source_rows:
                        sid = row.get('session_id') if isinstance(row, dict) else None
                        if sid in unique:
                            unique[sid]['desktop_presentation'] = self._presentation(row.get('desktop_presentation'))
                    presentation_available = any(row.get('desktop_presentation', {}).get('available') is True for row in unique.values())
            except PermissionError:
                raise
            except Exception:
                pass
            self._metadata_guard(binding, authorize)
            next_cursor = self._page_cache().put(scope, page['next_offset'], seen | set(unique)) if page['has_more'] else None
            return {'sessions': list(unique.values()), 'coverage': INVENTORY_COVERAGE,
                    'has_more': page['has_more'], 'complete': not page['has_more'],
                    'next_cursor': next_cursor, 'pagination_available': True, 'atomic': False,
                    'refresh_required_on_change': True, 'pagination': page,
                    'presentation_available': presentation_available,
                    'order_available': False, 'order': None, 'storage_scopes': None}
        result = await self._caller_operation(call, authorize)
        return result if result is not None else await self._legacy_session_inventory(authorize=authorize)

    async def session_history(self, session_id, *, cursor=None, authorize=None, intent_scope=None):
        literal_id(session_id)
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            if (self._description or {}).get('mobile_history_available') is not True:
                raise unavailable('authoritative display paging unavailable')
            scope = self._page_scope('history', intent_scope, binding, session_id)
            offset, seen = self._page_cache().get(cursor, scope)
            # Native exact read authorization, independent of HTTP inventory filtering.
            await self._exact_read(session_id)
            self._metadata_guard(binding, authorize)
            raw = await self._rpc('session.history.page', {'session_id': session_id, 'limit': 500,
                'offset': offset, 'order': 'asc', 'include_compacted': True})
            self._metadata_guard(binding, authorize)
            rows, page = validate_page(raw, binding, HISTORY_COVERAGE, offset, 500, session_id)
            from .transcript import project_message
            messages = [projected for row in rows if (projected := project_message(row)) is not None]
            return {'session_id': session_id, 'messages': messages, 'coverage': HISTORY_COVERAGE,
                'has_more': page['has_more'], 'complete': not page['has_more'], 'atomic': False,
                'pagination_available': True, 'pagination': page,
                'next_cursor': self._page_cache().put(scope, page['next_offset'], seen) if page['has_more'] else None}
        return await self._caller_operation(call, authorize)

    async def cancel_admission(self, session_id, admission_id, request_id, *, authorize=None, intent_scope=None):
        for value in (session_id, admission_id, request_id):
            literal_id(value)
        if len(request_id) > 128:
            raise unavailable('invalid_params')
        caller = self._feature_scope(intent_scope)
        payload = {'admission_id': admission_id, 'queued_only': True}
        fingerprint = hashlib.sha256(json.dumps(['queued_cancel', payload], sort_keys=True,
            separators=(',', ':')).encode()).hexdigest()
        store = self._metadata_store
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            old = store.metadata_intent(caller, session_id, request_id, fingerprint, authorize=authorize)
            unknown = {'session_id': session_id, 'admission_id': admission_id, 'request_id': request_id,
                'operation': 'queued_cancel', 'queued_only': True, 'status': 'unknown',
                'source': 'bridge_metadata_intent', 'intent_binding': list(binding), 'authority_verified': False}
            if old is not None:
                if old['binding'] != binding:
                    return {**old['result'], 'status': 'unknown', 'authority_verified': False}
                # Read-only recovery, even when queued: NEVER repeat an uncertain cancel.
                await self._exact_read(session_id)
                self._metadata_guard(binding, authorize)
            else:
                if ('queued-only-cancel-v1' not in (self._description or {}).get('capabilities', [])
                        or (self._description or {}).get('mobile_cancel_available') is not True):
                    raise unavailable('strict queued cancellation unavailable')
                await self._exact_read(session_id)
                self._metadata_guard(binding, authorize)
                old = store.metadata_intent(caller, session_id, request_id, fingerprint,
                    binding=binding, unknown=unknown, authorize=authorize, operation='queued_cancel', payload=payload)
                if old is not None and old['binding'] != binding:
                    return {**old['result'], 'status': 'unknown', 'authority_verified': False}
                if old is None:
                    try:
                        await self._rpc('prompt.cancel', {'session_id': session_id,
                            'admission_id': admission_id, 'queued_only': True})
                    except PermissionError:
                        raise
                    except Exception:
                        # A failed ACK is NOT rejection and does not permit redispatch.
                        pass
            try:
                self._metadata_guard(binding, authorize)
                raw = await self._rpc('prompt.receipt', {'session_id': session_id,
                    'admission_id': admission_id, 'include_result': False})
                self._metadata_guard(binding, authorize)
                from .receipts import project_native
                proof = project_native(raw, session_id, admission_id)
                status = ('applied' if proof['status'] == 'terminal' and proof['outcome'] == 'cancelled'
                          else 'rejected' if proof['status'] in {'terminal', 'started'} else 'unknown')
                result = {**unknown, 'status': status, 'authority_verified': True,
                    'source': 'canonical_prompt_receipt', 'native_status': proof['status'],
                    'outcome': proof['outcome'], 'execution_generation': proof['execution_generation'],
                    'authority_epoch': proof['authority_epoch']}
                store.finish_metadata_intent(caller, session_id, request_id, fingerprint, binding, result)
                return result
            except PermissionError:
                raise
            except Exception:
                if authorize is not None:
                    authorize()
                return {**(old['result'] if old else unknown), 'status': 'unknown', 'authority_verified': False}
        return await self._caller_operation(call, authorize)
