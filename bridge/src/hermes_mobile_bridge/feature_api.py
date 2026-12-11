"""V3 HTTP features. Source and caller fences are independent of list coverage."""
from fastapi import Depends, HTTPException, Request
from pydantic import Field, model_validator

from .api import Generation, Input
from .feature_contracts import layout_payload, project_payload


class ProjectCreate(Input):
    request_id: str = Field(min_length=1, max_length=128, strict=True)
    name: str = Field(min_length=1, max_length=100, strict=True)
    folders: list[str] = Field(min_length=1, max_length=32)
    slug: str | None = None
    primary_path: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    board_slug: str | None = None
    use: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def narrow(self):
        project_payload(self.native_payload())
        return self

    def native_payload(self):
        return self.model_dump(exclude={'request_id'}, exclude_none=True)


class LayoutWrite(Input):
    request_id: str = Field(min_length=1, max_length=128, strict=True)
    kind: str
    ids: list[str] = Field(max_length=1000)

    @model_validator(mode='after')
    def narrow(self):
        layout_payload({'kind': self.kind, 'ids': self.ids})
        return self


class QuestionAnswer(Generation):
    request_id: str = Field(min_length=1, max_length=128, strict=True)
    answer: str = Field(max_length=16384, strict=True)


class ReadTarget(Input):
    session_id: str = Field(min_length=1, max_length=4096, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    request_id: str = Field(min_length=1, max_length=128, strict=True)


class MarkRead(Input):
    # Named loaded inventory only, exact revision and unique original per-row intent.
    targets: list[ReadTarget] = Field(min_length=1, max_length=200)

    @model_validator(mode='after')
    def unique(self):
        if len({t.session_id for t in self.targets}) != len(self.targets):
            raise ValueError('duplicate mark-read target')
        return self


def register_feature_routes(app, prefix, *, backend, store, writer, auth,
                             authority_fence, invoke_caller_mutation,
                             authorize_dispatch, wire_snapshot, exact_receipt, delivery):
    @app.get(prefix + '/projects')
    async def projects(request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        result = await invoke_caller_mutation('projects', request, device, current)
        current()
        authorize_dispatch(request, device)
        return result

    @app.post(prefix + '/projects')
    async def create_project(body: ProjectCreate, request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        async with writer:
            result = await invoke_caller_mutation('create_project', request, device, current,
                body.native_payload(), body.request_id)
            current()
            authorize_dispatch(request, device)
            return result

    @app.get(prefix + '/sessions/layout')
    async def layout(request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        result = await invoke_caller_mutation('session_layout', request, device, current)
        current()
        authorize_dispatch(request, device)
        return result

    @app.post(prefix + '/sessions/layout')
    async def layout_write(body: LayoutWrite, request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        async with writer:
            result = await invoke_caller_mutation('set_session_layout', request, device, current,
                {'kind': body.kind, 'ids': body.ids}, body.request_id)
            current()
            authorize_dispatch(request, device)
            return result

    @app.get(prefix + '/sessions/{identity}/export')
    async def export(identity: str, request: Request, format: str = 'md', device=Depends(auth)):
        if format not in {'md', 'json', 'html'}:
            raise HTTPException(422, 'export supports md, json, html only')
        current, _ = authority_fence(request, device)
        result = await invoke_caller_mutation('session_export', request, device, current, identity, format)
        current()
        authorize_dispatch(request, device)
        return result

    @app.post(prefix + '/sessions/{identity}/questions/{prompt_id}/answer')
    async def answer(identity: str, prompt_id: str, body: QuestionAnswer,
                     request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        async with writer:
            result = await invoke_caller_mutation('answer_question', request, device, current,
                identity, prompt_id, body.execution_generation, body.answer, body.request_id)
            current()
            authorize_dispatch(request, device)
            return result

    @app.post(prefix + '/sessions/mark-read')
    async def mark_read(body: MarkRead, request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        # Explicit loaded/default inventory, not a global history sweep. The source
        # inventory is bounded; its partial coverage is included in the response.
        inventory = await invoke_caller_mutation('list_sessions', request, device, current)
        loaded = {row.get('session_id') for row in inventory}
        if any(t.session_id not in loaded for t in body.targets):
            raise HTTPException(409, 'target outside named loaded inventory')
        results = []
        async with writer:
            for target in body.targets:
                result = await invoke_caller_mutation('metadata', request, device, current,
                    target.session_id, 'sidebar', {'unread': False}, target.request_id,
                    target.expected_revision)
                current()
                authorize_dispatch(request, device)
                if 'snapshot' in result:
                    result = {**result, 'snapshot': wire_snapshot(result['snapshot'], request)}
                results.append(result)
        return {'results': results, 'coverage': 'named-loaded-default-inventory',
                'global_all_read': False, 'has_more': True}

    @app.get(prefix + '/requests/{reference}')
    async def resolve_reference(reference: str, request: Request, device=Depends(auth)):
        from .mobile_delivery import failure, read_deadline
        import time
        current, _ = authority_fence(request,device)
        current()
        try:
            target = store.resolve_push_reference(reference)
        except ValueError:
            raise failure(422,'SIGNALS_REF_INVALID') from None
        if target is None:
            raise failure(404,'SIGNALS_REF_UNAVAILABLE')
        # Admission splits BEFORE snapshot. Legacy refs never gain C3 privilege.
        if target.get('admission_id') is not None or target.get('device') is not None:
            if target.get('device') != device:
                raise failure(404,'SIGNALS_REF_UNAVAILABLE')
            if time.time() - target['created'] >= 900:
                raise failure(410,'SIGNALS_REF_EXPIRED')
            if tuple(target.get('binding') or ()) != tuple(getattr(backend,'_binding',lambda:())()):
                raise failure(409,'SIGNALS_OWNER_CHANGED')
            if target.get('admission_id') is not None:
                if target.get('prompt_id') is not None or not target.get('submission_id'):
                    raise failure(422,'SIGNALS_REF_INVALID')
                original_grant = delivery.authorize_reference(device,reference)
                read_deadline(request,required=True)
                try:
                    metadata=await exact_receipt(target['submission_id'],request,device,signals=True,target=target)
                finally:
                    current()
                    original_grant()
                return {'kind':'admission','notification_ref':reference,'receipt':metadata}
        def same_owner():
            current()
            binding = getattr(backend, '_binding', lambda: ())()
            if tuple(target.get('binding') or ()) != tuple(binding):
                raise HTTPException(409, 'notification owner changed')
        # Exactly one target resume, never the session list or all-session history.
        same_owner()
        snap = await invoke_caller_mutation('snapshot', request, device, current, target['session_id'])
        same_owner()
        if snap.get('session_id') != target['session_id']:
            raise HTTPException(409, 'notification target changed')
        generation = target['generation']
        prompt_id = target.get('prompt_id')
        prompt = next((p for p in snap.get('pending', []) if p.get('prompt_id') == prompt_id
                       and p.get('execution_generation') == generation), None) if prompt_id is not None else None
        result = {'session_id': target['session_id'], 'prompt_id': prompt_id,
                  'execution_generation': generation, 'notification_ref': reference,
                  'request': prompt, 'resolved': prompt_id is not None and prompt is None,
                  'snapshot': wire_snapshot(snap, request)}
        if target.get('admission_id'):
            receipt = await invoke_caller_mutation('receipt', request, device, current,
                target['session_id'], target['admission_id'])
            same_owner()
            if receipt.get('session_id') != target['session_id'] or receipt.get('admission_id') != target['admission_id']:
                raise HTTPException(409, 'notification admission changed')
            result['receipt'] = {k: receipt.get(k) for k in ('session_id', 'admission_id', 'status',
                'outcome', 'execution_generation', 'authority_epoch', 'source')}
        same_owner()
        authorize_dispatch(request, device)
        return result
