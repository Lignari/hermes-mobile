"""Source-backed V3 methods; no private Desktop/Core store access or generic proxy."""
import hashlib
import json

from .feature_contracts import (
    clarify_payload,
    content_sha,
    layout_payload,
    literal_id,
    project_payload,
)
from .v4_features import V4Features


def unavailable(message):
    from .hermes_adapter import BackendUnavailable
    return BackendUnavailable(message)


def project_info(value):
    if not isinstance(value, dict):
        raise unavailable('project readback unavailable')
    try:
        literal_id(value.get('id'))
    except ValueError:
        raise unavailable('project ID unavailable') from None
    folders = value.get('folders')
    if not isinstance(value.get('name'), str) or not isinstance(folders, list):
        raise unavailable('project schema unavailable')
    safe_folders = []
    for folder in folders:
        if (not isinstance(folder, dict) or not isinstance(folder.get('path'), str)
                or not folder['path'] or any(ord(c) < 32 for c in folder['path'])):
            raise unavailable('project folder unavailable')
        safe_folders.append({k: folder[k] for k in ('path', 'label', 'is_primary') if k in folder})
    return {**{k: value[k] for k in ('id', 'name', 'slug', 'primary_path', 'description',
              'icon', 'color', 'board_slug', 'archived', 'created_at', 'updated_at') if k in value},
            'folders': safe_folders}


class BackendFeatures(V4Features):
    async def _legacy_session_inventory(self, *, authorize=None):
        rows = await self.list_sessions()
        binding = self._binding()
        self._metadata_guard(binding, authorize)
        try:
            layout = await self.session_layout(authorize=authorize)
        except PermissionError:
            raise
        except Exception:
            layout = {'available': False, 'order': None, 'storage_scopes': None}
        self._metadata_guard(binding, authorize)
        return {'sessions': rows, 'coverage': 'bounded-live-and-stored-default-inventory',
                'has_more': True, 'complete': False, 'next_cursor': None,
                'pagination_available': False,
                'presentation_available': any(r.get('desktop_presentation', {}).get('available') is True for r in rows),
                'order': layout.get('order'), 'storage_scopes': layout.get('storage_scopes'),
                'order_available': layout.get('available') is True}

    def _feature_scope(self, intent_scope):
        if (self._metadata_store is None or not isinstance(intent_scope, tuple)
                or len(intent_scope) != 2 or intent_scope[0] != self._profile
                or not isinstance(intent_scope[1], str) or not intent_scope[1]):
            raise unavailable('durable caller scope unavailable')
        return intent_scope[1]

    async def _feature_write(self, target, operation, payload, request_id, effect, *,
                             authorize=None, intent_scope=None):
        """Reserve once BEFORE native/SDK mutation; exact retries never redispatch."""
        caller = self._feature_scope(intent_scope)
        try:
            literal_id(request_id)
            if len(request_id) > 128:
                raise ValueError('request ID exceeds bound')
            from .feature_contracts import validate_intent
            payload = validate_intent(operation, payload)
        except ValueError:
            raise unavailable('invalid_params') from None
        fingerprint = hashlib.sha256(json.dumps([operation, payload], ensure_ascii=False,
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        store = self._metadata_store
        previous = store.metadata_intent(caller, target, request_id, fingerprint, authorize=authorize)
        if previous is not None and previous['result'].get('status') == 'unknown':
            return {**previous['result'], 'authority_verified': False}

        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            old = store.metadata_intent(caller, target, request_id, fingerprint, authorize=authorize)
            if old is not None:
                result = dict(old['result'])
                if old['binding'] != binding:
                    return {**result, 'status': 'unknown', 'authority_verified': False}
                return {**result, 'replayed': True}
            unknown = {'operation': operation, 'request_id': request_id,
                       'status': 'unknown', 'source': 'bridge_metadata_intent',
                       'intent_binding': list(binding), 'authority_verified': False}
            if operation == 'clarify':
                unknown['session_id'] = target
            old = store.metadata_intent(caller, target, request_id, fingerprint,
                binding=binding, unknown=unknown, authorize=authorize,
                operation=operation, payload=payload)
            if old is not None:
                return {**old['result'], 'replayed': True}
            try:
                result = await effect(binding)
                self._metadata_guard(binding, authorize)
                result = {**unknown, **result, 'intent_binding': list(binding),
                          'authority_verified': result.get('status') != 'unknown'}
                store.finish_metadata_intent(caller, target, request_id, fingerprint, binding, result)
                return result
            except PermissionError:
                raise
            except Exception:
                # Retain durable unknown for both lost ACK and failed readback/persistence.
                return unknown
        return await self._caller_operation(call, authorize)

    async def projects(self, *, authorize=None):
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            listing = await self._rpc('projects.list', {})
            self._metadata_guard(binding, authorize)
            rows = listing.get('projects')
            if not isinstance(rows, list) or len(rows) > 1000:
                raise unavailable('project inventory unavailable')
            projects = [project_info(p) for p in rows]
            tree = await self._rpc('projects.tree', {'preview_limit': 6, 'session_limit': 200})
            self._metadata_guard(binding, authorize)
            nodes = tree.get('projects')
            if not isinstance(nodes, list) or len(nodes) > 1000:
                raise unavailable('project tree unavailable')
            # Tree contains bounded previews, not complete sessions. The owner builds
            # grouping; neither bridge nor phone guesses membership from title/cwd.
            if len(json.dumps(nodes, ensure_ascii=False).encode()) > 2 * 1024 * 1024:
                raise unavailable('project tree exceeds mobile bound')
            return {'projects': projects, 'tree': nodes, 'available': True,
                    'coverage': 'project-registry-with-bounded-session-previews',
                    'has_more': True, 'active_id': listing.get('active_id'),
                    'tree_session_limit': 200, 'tree_preview_limit': 6}
        return await self._caller_operation(call, authorize)

    async def create_project(self, payload, request_id, *, authorize=None, intent_scope=None):
        try:
            payload = project_payload(payload)
        except ValueError:
            raise unavailable('invalid_params') from None
        async def effect(binding):
            self._metadata_guard(binding, authorize)
            raw = await self._rpc('projects.create', payload)
            self._metadata_guard(binding, authorize)
            if 'status' in raw and raw['status'] != 'applied':
                raise unavailable('project creation not confirmed by source')
            created = project_info(raw.get('project'))
            proof = await self._rpc('projects.get', {'id': created['id']})
            self._metadata_guard(binding, authorize)
            readback = project_info(proof.get('project'))
            if readback != created:
                raise unavailable('project readback changed')
            if (any(readback.get(key) != value for key, value in payload.items()
                    if key not in {'folders', 'use'})
                    or not set(payload['folders']) <= {folder['path'] for folder in readback['folders']}):
                raise unavailable('project readback does not match original intent')
            return {'status': 'applied', 'project': readback, 'source': 'projects.create+get'}
        return await self._feature_write('@mobile-profile-projects', 'project_create', payload,
            request_id, effect, authorize=authorize, intent_scope=intent_scope)

    async def session_export(self, session_id, format='md', *, authorize=None):
        literal_id(session_id)
        if format not in {'md', 'json', 'html'}:
            raise unavailable('invalid_params')
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            await self._resume(session_id)
            raw = await self._rpc('session.export', {'session_id': session_id, 'format': format, 'redact': True})
            self._metadata_guard(binding, authorize)
            content, name = raw.get('content'), raw.get('filename')
            if (raw.get('format') != format or not isinstance(content, str)
                    or len(content.encode('utf-8')) > 4 * 1024 * 1024
                    or not isinstance(name, str) or not name or len(name) > 240
                    or any(c in name for c in ('/', '\\', '\x00', '\r', '\n'))):
                raise unavailable('canonical export unavailable or too large')
            return {'session_id': session_id, 'format': format, 'filename': name,
                    'content': content, 'encoding': 'utf-8', 'sha256': content_sha(content)}
        return await self._caller_operation(call, authorize)

    async def session_layout(self, *, authorize=None):
        async def call():
            binding = self._binding()
            self._metadata_guard(binding, authorize)
            result = await self._rpc('session.layout.read', {})
            self._metadata_guard(binding, authorize)
            return self._layout_result(result)
        return await self._caller_operation(call, authorize)

    @staticmethod
    def _layout_result(raw):
        if not isinstance(raw, dict) or raw.get('available') is not True:
            return {'available': False, 'order': None, 'storage_scopes': raw.get('storage_scopes') if isinstance(raw, dict) else None}
        order = raw.get('order')
        if not isinstance(order, dict) or type(order.get('session_order_manual')) is not bool:
            raise unavailable('layout readback unavailable')
        for key in ('pinned_ids', 'session_order_ids', 'project_order_ids'):
            ids = order.get(key)
            if not isinstance(ids, list) or len(ids) > 1000:
                raise unavailable('layout exceeds bound')
            for sid in ids:
                literal_id(sid)
            if len(set(ids)) != len(ids):
                raise unavailable('duplicate layout IDs')
        scopes = raw.get('storage_scopes')
        if not isinstance(scopes, dict):
            raise unavailable('layout storage scopes unavailable')
        return {'available': True, 'order': order, 'storage_scopes': scopes}

    async def set_session_layout(self, payload, request_id, *, authorize=None, intent_scope=None):
        payload = layout_payload(payload)
        async def effect(binding):
            before = self._layout_result(await self._rpc('session.layout.read', {}))
            self._metadata_guard(binding, authorize)
            if not before['available']:
                raise unavailable('layout baseline unavailable')
            raw = await self._rpc('session.layout.write', {**payload, 'request_id': request_id})
            self._metadata_guard(binding, authorize)
            proof = self._layout_result(await self._rpc('session.layout.read', {}))
            self._metadata_guard(binding, authorize)
            key = {'recents': 'session_order_ids', 'pinned': 'pinned_ids', 'projects': 'project_order_ids'}[payload['kind']]
            resolved = raw.get('resolved_ids')
            if raw.get('requested_ids') != payload['ids'] or not isinstance(resolved, list):
                raise unavailable('layout resolved identity unavailable')
            layout_payload({'kind': payload['kind'], 'ids': resolved})
            if len(resolved) != len(payload['ids']):
                raise unavailable('layout dropped requested IDs')
            expected = resolved
            if payload['kind'] == 'pinned':
                moving = set(resolved)
                if not moving <= set(before['order']['pinned_ids']):
                    raise unavailable('layout introduced an unpinned ID')
                replacement = iter(resolved)
                expected = [next(replacement) if sid in moving else sid for sid in before['order']['pinned_ids']]
            # Recents may reconcile unloaded IDs. Never claim an exact application
            # when the store dropped an ID; the already-reserved result stays unknown.
            if (not proof['available'] or proof['order'][key] != expected
                    or (payload['kind'] == 'recents' and proof['order']['session_order_manual'] != bool(resolved))
                    or raw.get('status') != 'applied'):
                raise unavailable('layout exact readback unavailable')
            return {'status': 'applied', 'order': proof['order'], 'storage_scopes': proof['storage_scopes'],
                    'requested_ids': payload['ids'], 'resolved_ids': resolved,
                    'reconcile_may_drop_unloaded_recents': payload['kind'] == 'recents'}
        return await self._feature_write('@mobile-profile-layout', 'layout', payload, request_id,
            effect, authorize=authorize, intent_scope=intent_scope)

    async def answer_question(self, session_id, prompt_id, generation, answer, request_id, *,
                              authorize=None, intent_scope=None):
        payload = clarify_payload({'prompt_id': prompt_id, 'execution_generation': generation, 'answer': answer})
        async def effect(binding):
            snapshot = await self._resume(session_id)
            self._metadata_guard(binding, authorize)
            pending = next((p for p in snapshot.get('pending', []) if p.get('prompt_id') == prompt_id
                           and p.get('execution_generation') == generation and p.get('kind') == 'clarify'), None)
            if snapshot.get('execution_generation') != generation or pending is None:
                return {'status': 'rejected', 'prompt_id': prompt_id}
            self._metadata_guard(binding, authorize)
            result = await self._rpc('clarify.respond', {'session_id': session_id, **payload})
            self._metadata_guard(binding, authorize)
            if result.get('prompt_id') != prompt_id or result.get('status') not in {'resolved', 'already_resolved'}:
                raise unavailable('clarify outcome unconfirmed')
            return {'status': 'applied', 'prompt_id': prompt_id, 'source': 'clarify.respond'}
        return await self._feature_write(session_id, 'clarify', payload, request_id, effect,
            authorize=authorize, intent_scope=intent_scope)
