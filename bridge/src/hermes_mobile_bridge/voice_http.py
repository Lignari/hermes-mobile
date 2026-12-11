"""Authenticated local speech drafts; no model, sender or approval references."""
import asyncio
import re
import time
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, HTTPException, Request

from . import local_profiles as lp
from .artifact_http import artifact_response
from .voice_inbox import VoiceBusy, VoiceConflict, VoiceExpired, VoiceScope
from .voice_providers import CLOUD_NOTICE

MAX_AUDIO_BYTES = 12 * 1024 * 1024
UPLOAD_PATH = re.compile(r'/mobile/v1/sessions/[^/]+/voice/[A-Za-z0-9_-]{1,128}')
ID = re.compile(r'[A-Za-z0-9_-]{1,128}')


def is_voice_upload(request):
    return request.method == 'POST' and UPLOAD_PATH.fullmatch(request.url.path) is not None


class VoiceHTTP:
    def __init__(self, app, *, auth, authority_fence, session, authorize_dispatch, store,
                 invoke_caller_mutation, backend=None):
        self.app = app
        self.auth = auth
        self.authority_fence = authority_fence
        self.session = session
        self.authorize_dispatch = authorize_dispatch
        self.store = store
        self.invoke_caller_mutation = invoke_caller_mutation
        self.backend = backend
        self.tasks = set()
        self.services = set()
        self.stopping = False
        self._stt_rate: dict[str, list[float]] = {}
        self._tts_rate: dict[str, list[float]] = {}

    def _check_voice_rate(self, bucket: dict[str, list[float]], device: str, limit: int) -> None:
        now = time.monotonic()
        if len(bucket) > 256:
            stale = [k for k, vals in bucket.items() if not any(now - t < 60 for t in vals)]
            for k in stale:
                bucket.pop(k, None)
            while len(bucket) >= 256:
                bucket.pop(next(iter(bucket)), None)
        recent = [t for t in bucket.get(device, []) if now - t < 60]
        if len(recent) >= limit:
            raise HTTPException(429, {'code': 'VOICE_RATE_LIMITED'}, headers={'Retry-After': '60'})
        bucket[device] = recent + [now]

    def cleanup(self):
        injected = getattr(self.app.state, 'voice_inbox', None)
        if injected is None:
            self.app.state.voice_retention_health = 'not_configured'
            return
        self.services.add(injected)
        try:
            injected.cleanup()
            self.app.state.voice_retention_health = 'ok'
        except Exception:
            # Keep failures local and fail closed; no model, replay or private log.
            self.app.state.voice_retention_health = 'unavailable'

    async def drain(self):
        self.stopping = True
        injected = getattr(self.app.state, 'voice_inbox', None)
        if injected is not None:
            self.services.add(injected)
        # Never cancel to_thread inference on disconnect/shutdown.
        while self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
        for service in self.services:
            if hasattr(service, 'drain_audio_reads'):
                await service.drain_audio_reads()
            service.close()

    @asynccontextmanager
    async def boundary(self, request, device, identity, ident):
        profile_ref = getattr(request.state, 'local_profile_ref', None)
        if profile_ref is not None:
            current = request.state.local_profile_authorize

            async def check():
                current()

            async def call(fn, *args, **kwargs):
                current()
                try:
                    return await fn(*args, **kwargs)
                finally:
                    current()

            await check()
            try:
                if not ID.fullmatch(ident):
                    raise ValueError('invalid ID')
                service = getattr(self.app.state, 'voice_inbox', None)
                if self.stopping or service is None or service.processor is None:
                    raise HTTPException(503, 'local voice unavailable')
                self.services.add(service)
                scope = VoiceScope(f'profile:{profile_ref}', device, identity)

                async def source(message_id=None):
                    if self.backend is None:
                        raise HTTPException(503, 'profile backend unavailable')

                    async def _scan_pages() -> list[dict]:
                        rows: list[dict] = []
                        cursor = None
                        for _ in range(20):
                            params = {'session_id': identity, 'limit': 15}
                            if cursor is not None:
                                params['cursor'] = cursor
                            raw = await call(
                                self.backend.read_local_profiles,
                                lp.VIEW,
                                params,
                                profile_ref=profile_ref,
                                authorize=current,
                            )
                            page_rows = []
                            for msg in (raw.get('messages') or []):
                                if isinstance(msg, dict):
                                    item = dict(msg)
                                    if 'id' not in item and 'row_id' in item:
                                        item['id'] = item['row_id']
                                    page_rows.append(item)
                            rows.extend(page_rows)
                            if message_id is None:
                                break
                            if any(
                                type(r.get('id')) is type(message_id) and r.get('id') == message_id
                                for r in page_rows
                            ):
                                break
                            pag = raw.get('pagination') if isinstance(raw.get('pagination'), dict) else {}
                            next_cursor = pag.get('older_cursor') if pag.get('has_older') else None
                            if not isinstance(next_cursor, str) or not next_cursor:
                                break
                            cursor = next_cursor
                        return rows

                    if message_id is not None and hasattr(self.backend, 'find_local_profile_message'):
                        return await call(
                            self.backend.find_local_profile_message,
                            profile_ref,
                            identity,
                            message_id,
                            authorize=current,
                        )

                    try:
                        rows = await _scan_pages()
                    except lp.LocalProfilesError as exc:
                        if exc.code != 'refresh_required':
                            raise
                        rows = await _scan_pages()
                    return {'session_id': identity, 'messages': rows}

                call.source = source
                yield service, scope, call, check
            except VoiceExpired:
                raise HTTPException(410, 'local voice payload expired; stable ID cannot be replayed') from None
            except VoiceConflict:
                raise HTTPException(409, 'local voice conflict') from None
            except VoiceBusy:
                raise HTTPException(429, 'local voice busy') from None
            except KeyError:
                raise HTTPException(404, 'local voice not found') from None
            except ValueError:
                raise HTTPException(422, 'invalid local voice request') from None
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            except (HTTPException, PermissionError):
                raise
            except Exception:
                raise HTTPException(503, 'local voice unavailable') from None
            finally:
                await check()
            return

        current, recheck = self.authority_fence(request, device)

        async def check():
            current()
            try:
                await recheck(identity)
            finally:
                current()
            # Final canonical membership is mandatory, including with no optional
            # published index and after the final capabilities await.
            current()
            try:
                await self.session(identity, current)
            finally:
                current()

        async def call(fn, *args, **kwargs):
            current()
            try:
                return await fn(*args, **kwargs)
            finally:
                current()

        await check()
        try:
            if not ID.fullmatch(ident):
                raise ValueError('invalid ID')
            service = getattr(self.app.state, 'voice_inbox', None)
            if self.stopping or service is None or service.processor is None:
                raise HTTPException(503, 'local voice unavailable')
            self.services.add(service)
            scope = VoiceScope(self.store.profile, device, identity)
            async def source(message_id=None):
                return await call(self.invoke_caller_mutation, 'snapshot', request,
                                  device, current, identity)
            call.source = source
            yield service, scope, call, check
        except VoiceExpired:
            raise HTTPException(410, 'local voice payload expired; stable ID cannot be replayed') from None
        except VoiceConflict:
            raise HTTPException(409, 'local voice conflict') from None
        except VoiceBusy:
            raise HTTPException(429, 'local voice busy') from None
        except KeyError:
            raise HTTPException(404, 'local voice not found') from None
        except ValueError:
            raise HTTPException(422, 'invalid local voice request') from None
        except (HTTPException, PermissionError):
            raise
        except Exception:
            raise HTTPException(503, 'local voice unavailable') from None
        finally:
            await check()

    def schedule(self, service, scope, ident, process, check, *args):
        async def job():
            try:
                await check()
                try:
                    await process(scope, ident, *args)
                finally:
                    await check()
            except Exception:
                # Sanitized, never retry an uncertain job; no private exception log.
                # A failed durable ACK remains unknown at reopen. Never expose
                # a local path or payload through task exception reporting.
                with suppress(Exception):
                    service.fail_pending(scope, ident, speech=bool(args))
        task = asyncio.create_task(job())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _provider_name(self, kind: str, device_id: str | None = None) -> str:
        store = getattr(self.app.state, 'voice_provider_store', None)
        if store is None:
            return 'local'
        return store.stt_provider_for(device_id) if kind == 'stt' else store.tts_provider_for(device_id)

    def draft(self, value, *, device_id: str | None = None):
        return {**value, 'voice_id': value['id'], 'provider': value.get('provider') or self._provider_name('stt', device_id=device_id)}

    @staticmethod
    def speech_projection(text: str) -> str:
        """Deterministic Polish TTS projection (FR-026) without altering stored raw_text."""
        from .polish_tts import normalize_polish_tts

        return normalize_polish_tts(text)

    @staticmethod
    def canonical_text(snapshot, identity, message_id):
        from .polish_tts import MAX_TTS_NORMALIZED_CHARS, MAX_TTS_SOURCE_CHARS

        if not isinstance(snapshot, dict) or snapshot.get('session_id') != identity:
            raise ValueError('source session mismatch')
        rows = snapshot.get('messages')
        if not isinstance(rows, list):
            raise ValueError('source unavailable')
        # HermesBackend projects TranscriptMessage.row_id into id and visible
        # display_content into text. Never consume legacy_messages/raw content.
        matches = [row for row in rows if isinstance(row, dict)
                   and type(row.get('id')) is type(message_id) and row.get('id') == message_id]
        if len(matches) != 1:
            raise ValueError('source ID absent or ambiguous')
        row = matches[0]
        metadata = row.get('display_metadata')
        if (row.get('role') != 'assistant' or row.get('hidden')
                or row.get('display_kind') in {'hidden', 'model_switch', 'auto_continue',
                    'personality_switch', 'async_delegation_complete', 'process_complete', 'failed_turn'}
                or (isinstance(metadata, dict) and metadata.get('model_only'))
                or not isinstance(row.get('text'), str) or not row['text'].strip()):
            raise ValueError('source is not a visible bounded assistant answer')
        if len(row['text']) > MAX_TTS_SOURCE_CHARS:
            raise ValueError('source exceeds TTS length limit')
        projected = VoiceHTTP.speech_projection(row['text'])
        if not projected or not any(ch.isalnum() for ch in projected):
            raise ValueError('source is not a visible bounded assistant answer')
        if len(projected) > MAX_TTS_NORMALIZED_CHARS:
            raise ValueError('source exceeds TTS length limit')
        return projected

    async def speech(self, value, service, scope, call):
        result = {**value, 'request_id': value['id'], 'provider': value.get('provider') or self._provider_name('tts', device_id=scope.device_id), 'audio': None}
        size = result.pop('audio_size', None)
        if value['status'] == 'ready':
            sha = value['audio_sha256']
            if size is None:
                # Legacy claims are backfilled on their first verified read.
                data, sha = await call(service.get_audio, scope, value['id'])
                size = len(data)
            result['audio'] = {'request_id': value['id'], 'session_id': scope.session_id,
                'message_id': value['message_id'], 'mime': 'audio/wav',
                'filename': 'speech-' + value['id'] + '.wav', 'size': size,
                'sha256': sha, 'etag': '"sha256-' + sha + '"'}
        return result

    def register(self, prefix):
        app, auth = self.app, self.auth

        @app.get(prefix + '/voice/providers')
        async def get_voice_providers(request: Request, device=Depends(auth)):
            self.authorize_dispatch(request, device)
            provider_store = getattr(self.app.state, 'voice_provider_store', None)
            if provider_store is None:
                inbox = getattr(self.app.state, 'voice_inbox', None)
                proc = getattr(inbox, 'processor', None)
                local_ok = bool(proc.is_available()) if hasattr(proc, 'is_available') else (inbox is not None)
                return {
                    'stt_provider': 'local',
                    'tts_provider': 'local',
                    'local_available': local_ok,
                    'elevenlabs_configured': False,
                    'cloud_notice': CLOUD_NOTICE,
                }
            return provider_store.public_status(device_id=device)

        @app.put(prefix + '/voice/providers')
        async def put_voice_providers(request: Request, device=Depends(auth)):
            self.authorize_dispatch(request, device)
            provider_store = getattr(self.app.state, 'voice_provider_store', None)
            if provider_store is None:
                raise HTTPException(503, {'code': 'VOICE_PROVIDER_STORE_UNAVAILABLE'})
            body = await request.json()
            if not isinstance(body, dict) or not set(body).issubset({'stt_provider', 'tts_provider'}):
                raise HTTPException(422, {'code': 'INVALID_VOICE_PROVIDER'})
            try:
                return provider_store.update(
                    stt_provider=body.get('stt_provider'),
                    tts_provider=body.get('tts_provider'),
                    device_id=device,
                )
            except ValueError as exc:
                code = str(exc)
                if code == 'CLOUD_VOICE_DISABLED_ON_PC':
                    raise HTTPException(403, {'code': 'CLOUD_VOICE_DISABLED_ON_PC'}) from None
                if code == 'ELEVENLABS_NOT_CONFIGURED':
                    raise HTTPException(409, {'code': 'ELEVENLABS_NOT_CONFIGURED'}) from None
                raise HTTPException(422, {'code': 'INVALID_VOICE_PROVIDER'}) from None

        @app.post(prefix + '/sessions/{identity}/voice/{voice_id}', status_code=202)
        async def upload(identity: str, voice_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, voice_id) as (service, scope, call, check):
                if request.headers.get('content-type', '').lower() != 'audio/wav':
                    raise HTTPException(415, 'PCM16 WAV required')
                audio = await call(request.body)
                if len(audio) > MAX_AUDIO_BYTES:
                    raise HTTPException(413, 'audio too large')
                try:
                    await call(service.get, scope, voice_id)
                    fresh = False
                except KeyError:
                    fresh = True
                if fresh:
                    self._check_voice_rate(self._stt_rate, device, 15)
                actual_provider = self._provider_name('stt', device_id=device)
                expected_provider = (request.headers.get('x-hermes-expected-voice-provider') or '').strip().lower()
                if expected_provider and expected_provider != actual_provider:
                    raise HTTPException(
                        409,
                        {'code': 'VOICE_PROVIDER_MISMATCH', 'actual_provider': actual_provider},
                    )
                try:
                    import inspect
                    if 'provider' in inspect.signature(service.reserve_upload).parameters:
                        result = service.reserve_upload(scope, voice_id, audio, provider=actual_provider)
                    else:
                        result = service.reserve_upload(scope, voice_id, audio)
                    await check()
                except Exception:
                    if fresh:
                        service.fail_pending(scope, voice_id)
                    raise
                if fresh:
                    self.schedule(service, scope, voice_id, service.process_upload, check)
                return self.draft(result, device_id=device)

        @app.get(prefix + '/sessions/{identity}/voice/{voice_id}')
        async def draft(identity: str, voice_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, voice_id) as (service, scope, call, _):
                return self.draft(await call(service.get, scope, voice_id), device_id=device)

        @app.post(prefix + '/sessions/{identity}/voice/{voice_id}/review')
        async def review(identity: str, voice_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, voice_id) as (service, scope, call, _):
                body = await call(request.json)
                if (not isinstance(body, dict) or set(body) != {'expected_revision', 'text', 'confirmed'}
                        or body.get('confirmed') is not True or type(body.get('expected_revision')) is not int
                        or not isinstance(body.get('text'), str)):
                    raise ValueError('invalid review')
                return self.draft(await call(service.review, scope, voice_id,
                                             body['expected_revision'], body['text']), device_id=device)

        @app.get(prefix + '/sessions/{identity}/voice/{voice_id}/audio')
        async def recording(identity: str, voice_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, voice_id) as (service, scope, call, _):
                data, sha = await call(service.get_recording, scope, voice_id)
                response = artifact_response(request, data, mime='audio/wav', sha256=sha,
                    filename='recording-' + voice_id + '.wav', session_id=identity, artifact_id=voice_id)
            return response


        @app.post(prefix + '/sessions/{identity}/speech/{request_id}', status_code=202)
        async def synthesize(identity: str, request_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, request_id) as (service, scope, call, check):
                body = await call(request.json)
                if (not isinstance(body, dict) or set(body) != {'message_id'}
                        or type(body.get('message_id')) not in (int, str)):
                    raise ValueError('literal message ID required')
                mid = body['message_id']
                text = self.canonical_text(await call.source(mid), identity, mid)
                try:
                    await call(service.get_speech, scope, request_id)
                    fresh = False
                except KeyError:
                    fresh = True
                if fresh:
                    self._check_voice_rate(self._tts_rate, device, 20)
                actual_provider = self._provider_name('tts', device_id=device)
                expected_provider = (request.headers.get('x-hermes-expected-voice-provider') or '').strip().lower()
                if expected_provider and expected_provider != actual_provider:
                    raise HTTPException(
                        409,
                        {'code': 'VOICE_PROVIDER_MISMATCH', 'actual_provider': actual_provider},
                    )
                try:
                    import inspect
                    if 'provider' in inspect.signature(service.reserve_speech).parameters:
                        value = service.reserve_speech(scope, request_id, mid, text, provider=actual_provider)
                    else:
                        value = service.reserve_speech(scope, request_id, mid, text)
                    await check()
                except Exception:
                    if fresh:
                        service.fail_pending(scope, request_id, speech=True)
                    raise
                if fresh:
                    self.schedule(service, scope, request_id, service.process_speech, check, text)
                return await self.speech(value, service, scope, call)

        @app.get(prefix + '/sessions/{identity}/speech/{request_id}')
        async def speech_status(identity: str, request_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, request_id) as (service, scope, call, _):
                value = await call(service.get_speech, scope, request_id)
                return await self.speech(value, service, scope, call)

        @app.get(prefix + '/sessions/{identity}/speech/{request_id}/audio')
        async def speech_audio(identity: str, request_id: str, request: Request, device=Depends(auth)):
            async with self.boundary(request, device, identity, request_id) as (service, scope, call, _):
                data, sha = await call(service.get_audio, scope, request_id)
                response = artifact_response(request, data, mime='audio/wav', sha256=sha,
                    filename='speech-' + request_id + '.wav', session_id=identity, artifact_id=request_id)
            return response


def register_voice_routes(app, prefix, **kwargs):
    service = VoiceHTTP(app, **kwargs)
    service.register(prefix)
    return service
