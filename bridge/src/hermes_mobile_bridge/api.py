"""Versioned mobile API. The backend is the sole authority for execution."""
import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from .mobile_delivery import MobileDelivery, bounded, failure, read_deadline
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.middleware.gzip import GZipMiddleware

from .device_auth import ChallengeLimit, DeviceRevoked, PROFILE_PATTERN, UUID_PATTERN, is_mobile_bootstrap
from . import local_profiles as lp
from .app_updates import AppUpdateStore
from .live_stream import LiveSessionHub
from .polish_tts import MAX_TTS_CHUNK_CHARS
from .receipts import mobile_metadata
from .reply_media import ReplyMediaError, ReplyMediaRegistry, default_allowed_roots
from .store import digest
from .tls_info import inspect_tls_cert_detailed, reconcile_loaded_tls_cert

PUBLISHED_MIME_EXT = {
    'image/png': '.png', 'image/jpeg': '.jpg', 'application/pdf': '.pdf',
    'text/plain': '.txt', 'application/zip': '.zip', 'audio/mpeg': '.mp3',
    'audio/wav': '.wav', 'audio/mp4': '.m4a', 'audio/ogg': '.ogg',
    'video/mp4': '.mp4', 'video/webm': '.webm',
}


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


_BIDI_AND_CTRL_RE = re.compile(r'[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]+')


def sanitize_device_name(name: str) -> str:
    cleaned = _BIDI_AND_CTRL_RE.sub(' ', name)
    cleaned = ' '.join(cleaned.split()).strip()
    if not cleaned:
        raise ValueError('device_name must contain visible characters')
    return cleaned[:100]


class Pair(Input):
    pair_token: str = Field(min_length=32, max_length=256)
    device_name: str = Field(min_length=1, max_length=100)
    device_key: str | None = Field(default=None, min_length=100, max_length=160)
    device_signature: str | None = Field(default=None, min_length=8, max_length=100)

    @model_validator(mode='after')
    def clean_device_name(self):
        self.device_name = sanitize_device_name(self.device_name)
        return self


class DeviceChallenge(Input):
    device_id: str = Field(pattern=UUID_PATTERN)
    pairing_id: str = Field(pattern=UUID_PATTERN)
    profile: str = Field(pattern=PROFILE_PATTERN)


class DeviceExchange(DeviceChallenge):
    challenge: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    signature: str = Field(min_length=8, max_length=100)


def device_origin(request):
    host = request.url.hostname
    if request.url.scheme != 'https' or not host:
        raise PermissionError('device proof requires HTTPS')
    host = host.lower()
    if ':' in host:
        host = f'[{host}]'
    return f'https://{host}:{request.url.port or 443}'


class Title(Input):
    title: str = Field(default='', max_length=200)
    cwd: str | None = Field(default=None, min_length=1, max_length=4096, strict=True)
    request_id: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    project_id: str | None = Field(default=None, min_length=1, max_length=256, strict=True)


class CreateReceiptReadback(Input):
    operation: Literal['session_create']
    request_id: str = Field(min_length=1, max_length=128, strict=True)
    status: Literal['unknown', 'not_found', 'applied']
    known_created_session_id: str | None = Field(max_length=4096, strict=True)
    historical: Literal[True]
    authority_verified: Literal[False]
    source: Literal['bridge_metadata_intent']


class Metadata(Input):
    operation: Literal['rename', 'sidebar', 'archive', 'delete', 'workspace', 'branch', 'appearance']
    payload: dict
    request_id: str = Field(min_length=1, max_length=128, strict=True)
    expected_revision: int = Field(ge=0, strict=True)

    @model_validator(mode='after')
    def narrow_payload(self):
        from .hermes_adapter import BackendUnavailable, HermesBackend
        try:
            HermesBackend.validate_metadata('validation', self.operation, self.payload,
                                             self.request_id, self.expected_revision)
        except BackendUnavailable:
            raise ValueError('invalid metadata operation') from None
        return self


class Submission(Input):
    submission_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,128}$')
    text: str = Field(max_length=32000)
    attachments: list[str] = Field(default_factory=list, max_length=10)
    reply_to: dict | None = None
    expected_visible_head: str | None = Field(default=None, max_length=128)


class Generation(Input):
    execution_generation: int = Field(ge=0, strict=True)


class AdmissionCancel(Input):
    request_id: str = Field(min_length=1, max_length=128, strict=True)


class Decision(Generation):
    session_id: str = Field(min_length=1, max_length=4096, strict=True)
    choice: Literal['once', 'deny']


class ClarifyAnswer(Generation):
    session_id: str = Field(min_length=1, max_length=4096, strict=True)
    answer: str = Field(min_length=1, max_length=4096, strict=True)


class SessionControlsUpdate(Input):
    model: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=80)
    reasoning_effort: str | None = Field(default=None, max_length=32)
    confirm: str | None = Field(default=None, max_length=512)
    visibility_action: Literal['add', 'remove'] | None = None
    visibility_provider: str | None = Field(default=None, max_length=80)
    visibility_model: str | None = Field(default=None, max_length=200)

    @model_validator(mode='after')
    def _validate_visibility_fields(self):
        if self.visibility_action is None and (
            self.visibility_provider is not None or self.visibility_model is not None
        ):
            raise ValueError('visibility_provider and visibility_model require visibility_action')
        return self


class SessionSteerBody(Input):
    text: str = Field(min_length=1, max_length=16384)
    execution_generation: int | None = Field(default=None, ge=0)


class SafeProfileMutate(Input):
    operation: str = Field(min_length=1, max_length=32, strict=True)
    title: str | None = Field(default=None, max_length=160)
    pinned: bool | None = None
    archived: bool | None = None


class PushToken(Input):
    token: str = Field(min_length=10, max_length=4096)


class PushPreferencesUpdate(Input):
    enabled: bool = True
    scope: str = Field(default='all', max_length=32)
    allowed_profiles: list[str] | None = Field(default=None, max_length=256)
    allowed_projects: list[str] | None = Field(default=None, max_length=256)


class RefreshToken(Input):
    refresh_token: str = Field(min_length=32, max_length=256)


class SealedProfilesUpdate(Input):
    sealed_profiles: list[str] = Field(default_factory=list, max_length=256)


def create_app(store, backend=None, files_root=None, *, allow_loopback_http=False, fcm=None, notification_hub=None,
               staging_quota_bytes=100*1024*1024, staging_quota_files=100,
               staging_ttl_seconds=86400, voice_inbox=None, ota_dir=None,
               tls_cert_path=None, started_at_mono=None):
    from .notifications import DirectNotificationHub
    hub = notification_hub or fcm or DirectNotificationHub()
    live_hub = LiveSessionHub()
    if backend is None:
        from .hermes_adapter import HermesBackend
        backend = HermesBackend(profile=store.profile)
    bind_metadata = getattr(backend, 'bind_metadata_store', None)
    if callable(bind_metadata):
        bind_metadata(store)
    raw_root = Path(files_root or 'mobile-files')
    if str(raw_root).startswith(('\\\\', '//', '\\\\?\\', '\\\\.\\')):
        raise ValueError('UNC or device path rejected for files_root')
    from .attachments import _guard_no_link
    _guard_no_link(raw_root)
    root = raw_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    _guard_no_link(root)
    def _protected_submitted_artifact_ids() -> set[str]:
        """Return submitted artifact IDs still tied to active/non-terminal submissions (R14-27)."""
        protected: set[str] = set()
        with suppress(Exception), store.lock:
            mat_exists = store.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
            ).fetchone()
            int_exists = store.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
            ).fetchone()
            terminal_mat_ids: set[str] = set()
            if mat_exists:
                mat_cols = {r['name'] for r in store.db.execute('PRAGMA table_info(materialized_attachments_v1)')}
                if 'submission_id' in mat_cols and int_exists:
                    mat_rows = store.db.execute(
                        'SELECT m.artifact_id, i.result_json '
                        'FROM materialized_attachments_v1 m '
                        'LEFT JOIN addressed_text_intents_v1 i '
                        'ON i.device = m.device AND i.submission_id = m.submission_id'
                    ).fetchall()
                    for r in mat_rows:
                        aid = str(r['artifact_id'] or '')
                        if not aid:
                            continue
                        raw_res = r['result_json']
                        st = None
                        if raw_res:
                            with suppress(Exception):
                                st = json.loads(raw_res).get('status')
                        if st == 'terminal':
                            terminal_mat_ids.add(aid)
                        else:
                            protected.add(aid)
                else:
                    for r in store.db.execute('SELECT artifact_id FROM materialized_attachments_v1').fetchall():
                        if r['artifact_id']:
                            protected.add(str(r['artifact_id']))
            # Legacy receipts table: if any receipt for this profile is non-terminal (e.g. accepted/unknown),
            # protect all submitted artifacts not explicitly confirmed terminal in materialized_attachments_v1.
            legacy_rows = store.db.execute(
                'SELECT result FROM receipts WHERE profile=?',
                (store.profile,),
            ).fetchall()
            has_non_terminal_legacy = False
            for r in legacy_rows:
                st = None
                with suppress(Exception):
                    st = json.loads(r['result']).get('status')
                if st != 'terminal':
                    has_non_terminal_legacy = True
                    break
            if has_non_terminal_legacy:
                sub_rows = store.db.execute(
                    "SELECT id FROM artifacts WHERE profile=? AND lifecycle='submitted'",
                    (store.profile,),
                ).fetchall()
                for r in sub_rows:
                    aid = str(r['id'] or '')
                    if aid and aid not in terminal_mat_ids:
                        protected.add(aid)
        return protected

    from .staging import Staging
    staging = Staging(store, root, quota_bytes=staging_quota_bytes,
                      quota_files=staging_quota_files, ttl_seconds=staging_ttl_seconds,
                      protected_ids_provider=_protected_submitted_artifact_ids)
    from .admission import BoundedWriter
    writer = BoundedWriter(capacity=32, timeout=15)
    session_writers: dict[tuple[str, str], BoundedWriter] = {}

    def _session_writer(scope_ref: str | None, session_id: str) -> BoundedWriter:
        key = (scope_ref or 'legacy', session_id)
        existing = session_writers.get(key)
        if existing is not None:
            return existing
        if len(session_writers) >= 256:
            idle_keys = [k for k, w in session_writers.items() if w.pending == 0]
            for k in idle_keys[:64]:
                session_writers.pop(k, None)
        created = BoundedWriter(capacity=32, timeout=15)
        session_writers[key] = created
        return created
    upload_slots = asyncio.Semaphore(2)
    rate = {}
    device_auth_rate = {}
    watched_sessions = {}

    def watch(identity):
        # Only explicit mobile targets are observed for control pushes. No implicit
        # resume of every row from a possibly historical/bounded session inventory.
        watched_sessions[identity] = time.monotonic()
        if len(watched_sessions) > 200:
            oldest = min(watched_sessions, key=watched_sessions.get)
            watched_sessions.pop(oldest, None)

    def reference_binding():
        binding = getattr(backend, '_binding', lambda: ())()
        if (not isinstance(binding, tuple) or len(binding) != 4 or binding[0] != store.profile
                or not binding[1] or not binding[2] or type(binding[3]) is not int):
            raise ValueError('push owner unavailable')
        return binding

    async def push_loop():
        from .notifications import dispatch_events, request_reference
        while True:
            try:
                with store.lock:
                    has_receipts = store.db.execute('SELECT 1 FROM receipts WHERE profile=? LIMIT 1',
                                                    (store.profile,)).fetchone() is not None
                if not watched_sessions and not has_receipts:
                    app.state.push_health = 'direct_ws_ready'
                    await asyncio.sleep(5)
                    continue
                events = []
                await backend.capabilities()
                binding = reference_binding()
                for identity in list(watched_sessions):
                    if time.monotonic() - watched_sessions[identity] > 1800:
                        watched_sessions.pop(identity, None)
                        continue
                    try:
                        pending_items = await backend.pending(identity)
                    except Exception:
                        if reference_binding() != binding:
                            raise ValueError('push authority changed') from None
                        watched_sessions.pop(identity, None)
                        continue
                    for pending in pending_items:
                        if (pending.get('kind') not in {'approval', 'clarify'}
                                or type(pending.get('execution_generation')) is not int
                                or not isinstance(pending.get('prompt_id'), str)):
                            continue
                        if reference_binding() != binding:
                            raise ValueError('push authority changed')
                        ref = request_reference(store.profile, identity, pending['prompt_id'],
                            pending['execution_generation'], binding=binding)
                        store.push_reference(ref, identity, pending['execution_generation'],
                            prompt_id=pending['prompt_id'], binding=binding)
                        events.append({'session_id': identity,
                                       'identity': str(pending.get('prompt_id')) + ':' +
                                                   str(pending.get('execution_generation')) + ':' + ref,
                                       'event': 'approval' if pending.get('kind') in
                                                ('approval', 'tool_approval') else 'input',
                                       'request_ref': ref})
                with store.lock:
                    receipts = store.db.execute('SELECT r.id,r.session,r.result FROM receipts r '
                        'JOIN devices d ON d.id=r.device AND d.profile=r.profile '
                        'WHERE r.profile=? AND d.status=?', (store.profile, 'approved')).fetchall()
                for row in receipts:
                    old = json.loads(row['result'])
                    # Foreground C3 receipts are never input to the legacy push scanner.
                    if old.get('signals_version') == 1:
                        continue
                    if tuple(old.get('owner_binding') or ()) != binding:
                        continue
                    aid = old.get('admission_id')
                    if not isinstance(aid, str) or not aid:
                        continue
                    try:
                        receipt = await backend.receipt(row['session'], aid)
                    except Exception:
                        if reference_binding() != binding:
                            raise ValueError('push authority changed') from None
                        continue
                    if reference_binding() != binding:
                        raise ValueError('push authority changed')
                    if receipt.get('status') != 'terminal':
                        continue
                    outcome = receipt.get('outcome')
                    generation = receipt.get('execution_generation')
                    if type(generation) is not int or generation < 0:
                        continue
                    event = ('completed' if outcome == 'completed' else 'failed' if
                             outcome in {'failed', 'cancelled', 'interrupted'} else 'unknown')
                    ref = request_reference(store.profile, row['session'], 'admission:' + aid,
                        generation, binding=binding)
                    store.push_reference(ref, row['session'], generation, binding=binding, admission_id=aid)
                    events.append({'session_id': row['session'], 'identity': 'admission:' + aid + ':' + ref,
                                   'event': event, 'request_ref': ref})
                if reference_binding() != binding:
                    raise ValueError('push authority changed')
                await asyncio.to_thread(dispatch_events, store, hub, events)
                app.state.push_health = 'direct_ws_ready'
            except Exception:  # sanitized boundary; no provider body is logged
                app.state.push_health = 'unavailable'
            await asyncio.sleep(5)

    def _prune_orphan_addressed_uploads():
        with store.transaction() as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_uploads_v1'"
            ).fetchone()
            if exists:
                db.execute(
                    'DELETE FROM addressed_uploads_v1 WHERE artifact_id NOT IN '
                    '(SELECT id FROM artifacts WHERE profile=?)',
                    (store.profile,),
                )

    def _protected_materialized_artifact_ids(db, *, exclude_ids: set[str] | None = None) -> set[str]:
        """Fail-closed set of materialized artifact IDs whose submissions are not confirmed terminal."""
        excluded = exclude_ids or set()
        protected_ids: set[str] = set()
        mat_exists = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
        ).fetchone()
        if not mat_exists:
            return protected_ids
        int_exists = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
        ).fetchone()
        mat_cols = {r['name'] for r in db.execute('PRAGMA table_info(materialized_attachments_v1)')}
        if 'submission_id' in mat_cols and int_exists:
            mat_rows = db.execute(
                'SELECT m.artifact_id, i.result_json '
                'FROM materialized_attachments_v1 m '
                'LEFT JOIN addressed_text_intents_v1 i '
                'ON i.device = m.device AND i.submission_id = m.submission_id'
            ).fetchall()
            for r in mat_rows:
                aid = str(r['artifact_id'] or '')
                if not aid or aid in excluded:
                    continue
                raw_res = r['result_json']
                st = None
                if raw_res:
                    with suppress(Exception):
                        st = json.loads(raw_res).get('status')
                if st != 'terminal':
                    protected_ids.add(aid)
        else:
            for r in db.execute('SELECT artifact_id FROM materialized_attachments_v1').fetchall():
                aid = str(r['artifact_id'] or '')
                if aid and aid not in excluded:
                    protected_ids.add(aid)
        return protected_ids

    def _prune_materialized_and_pending(force_ids: set[str] | None = None) -> set[str]:
        from .attachments import prune_materialized_attachments_with_failures
        pending_ids: set[str] = set(force_ids or ())
        protected_ids: set[str] = set()
        with suppress(Exception), store.lock:
            exists = store.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='pending_unlink_artifacts_v1'"
            ).fetchone()
            if exists:
                rows = store.db.execute('SELECT artifact_id FROM pending_unlink_artifacts_v1').fetchall()
                pending_ids.update(str(r['artifact_id']) for r in rows if r['artifact_id'])
            protected_ids = _protected_materialized_artifact_ids(store.db, exclude_ids=pending_ids)
        _removed, failed_ids = prune_materialized_attachments_with_failures(
            Path(staging.root).parent,
            force_artifact_ids=pending_ids if pending_ids else None,
            protected_artifact_ids=protected_ids if protected_ids else None,
        )
        with suppress(Exception), store.transaction() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS pending_unlink_artifacts_v1 '
                '(artifact_id TEXT PRIMARY KEY)'
            )
            succeeded = pending_ids - failed_ids
            for aid in succeeded:
                db.execute('DELETE FROM pending_unlink_artifacts_v1 WHERE artifact_id=?', (aid,))
            for aid in failed_ids:
                db.execute('INSERT OR IGNORE INTO pending_unlink_artifacts_v1(artifact_id) VALUES(?)', (aid,))
        return failed_ids

    _last_intents_prune = [0.0]

    def _prune_addressed_intents(ttl_seconds: float = 90 * 86400.0, *, force: bool = False) -> int:
        now = time.time()
        if not force and now - _last_intents_prune[0] < 3600.0:
            return 0
        _last_intents_prune[0] = now
        cutoff = now - float(ttl_seconds)
        compacted = 0
        with store.transaction() as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
            ).fetchone()
            if not exists:
                return 0
            _ensure_addressed_intents_table(db)
            protected_subs: set[tuple[str, str]] = set()
            mat_exists = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
            ).fetchone()
            if mat_exists:
                mat_cols = {r['name'] for r in db.execute('PRAGMA table_info(materialized_attachments_v1)')}
                if 'submission_id' in mat_cols:
                    for mr in db.execute(
                        'SELECT device, submission_id FROM materialized_attachments_v1 WHERE submission_id IS NOT NULL'
                    ).fetchall():
                        protected_subs.add((str(mr['device']), str(mr['submission_id'])))
            rows = db.execute(
                'SELECT device, submission_id, profile_ref, session_id, result_json '
                'FROM addressed_text_intents_v1 WHERE updated_at > 0 AND updated_at <= ?',
                (cutoff,),
            ).fetchall()
            for r in rows:
                dev_id, sub_id = str(r['device']), str(r['submission_id'])
                if (dev_id, sub_id) in protected_subs:
                    continue
                try:
                    parsed = json.loads(r['result_json'])
                except Exception:
                    continue
                if not isinstance(parsed, dict) or parsed.get('status') != 'terminal' or parsed.get('pruned') is True:
                    continue
                tombstone = {
                    'submission_id': sub_id,
                    'admission_id': None,
                    'session_id': str(r['session_id']),
                    'profile_ref': str(r['profile_ref']),
                    'status': 'terminal',
                    'native_status': 'terminal',
                    'outcome': parsed.get('outcome'),
                    'pruned': True,
                    'source': 'bridge_retention',
                }
                db.execute(
                    'UPDATE addressed_text_intents_v1 SET result_json=?, updated_at=? WHERE device=? AND submission_id=?',
                    (json.dumps(tombstone), now, dev_id, sub_id),
                )
                compacted += 1
        return compacted

    @asynccontextmanager
    async def lifespan(app):
        def _run_maintenance_sync():
            try:
                staging.cleanup()
                staging.prune_terminal_submitted(older_than_seconds=14 * 86400.0)
                _prune_orphan_addressed_uploads()
                app.state.staging_health = 'ok'
            except Exception:
                app.state.staging_health = 'unavailable'
            with suppress(Exception):
                _prune_materialized_and_pending()
            with suppress(Exception):
                _prune_addressed_intents()
            with suppress(Exception):
                if hasattr(store, 'prune_maintenance'):
                    store.prune_maintenance()

        async def maintenance():
            while True:
                await asyncio.sleep(60)
                await asyncio.to_thread(_run_maintenance_sync)
                voice_http.cleanup()
        _run_maintenance_sync()
        voice_http.cleanup()
        janitor = asyncio.create_task(maintenance())
        task = asyncio.create_task(push_loop()) if hub and hub.configured else None
        app.state.push_health = 'starting' if task else 'not_configured'
        try:
            yield
        finally:
            janitor.cancel()
            with suppress(asyncio.CancelledError):
                await janitor
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await voice_http.drain()
            await backend.close()
            await delivery.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    _gzip_excluded_types = (
        'application/grpc', 'application/gzip', 'application/x-gzip', 'application/zip',
        'application/vnd.android.package-archive',
        'application/pdf',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation',
        'application/octet-stream',
        'audio/*', 'font/woff', 'font/woff2', 'image/*', 'text/event-stream', 'video/*',
    )
    app.add_middleware(
        GZipMiddleware,
        minimum_size=512,
        compresslevel=5,
        exclude_content_types=_gzip_excluded_types,
    )
    app.state.store = store
    app.state.backend = backend
    app.state.notification_hub = hub
    app.state.live_hub = live_hub
    app.state.voice_inbox = voice_inbox
    app.state.cleanup_staging = staging.cleanup
    app.state.tls_cert_path = tls_cert_path
    loaded_tls_meta, loaded_tls_sha = inspect_tls_cert_detailed(tls_cert_path) if tls_cert_path else (None, None)
    app.state.loaded_tls_meta = loaded_tls_meta
    app.state.loaded_tls_sha256 = loaded_tls_sha
    app.state.started_at_mono = float(started_at_mono) if started_at_mono is not None else time.monotonic()
    if hasattr(backend, 'on_live_stream_event') and getattr(backend, 'on_live_stream_event', None) is None:
        backend.on_live_stream_event = live_hub.publish

    _activity_sig_by_device: dict[str, str] = {}
    _activity_sig_lock = __import__('threading').Lock()

    def _filter_non_sealed_active_sessions(device_id: str) -> list[dict]:
        prefs = store.get_push_preferences(device_id) if hasattr(store, 'get_push_preferences') else {'enabled': True}
        if not prefs.get('enabled', True):
            return []
        sealed_refs = store.get_sealed_profiles(device_id) if hasattr(store, 'get_sealed_profiles') else set()
        snap_fn = getattr(backend, 'list_active_sessions_snapshot', None)
        raw_items = snap_fn() if callable(snap_fn) else []
        out: list[dict] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            pref = item.get('profile_ref')
            sid = item.get('session_id')
            if not isinstance(pref, str) or not isinstance(sid, str) or not lp.valid_ref(pref) or not sid:
                continue
            if pref in sealed_refs:
                continue
            if hasattr(store, 'allows_push') and not store.allows_push(device_id, item):
                continue
            row: dict[str, object] = {
                'profile_ref': pref,
                'session_id': sid,
                'state': str(item.get('state') or 'running'),
                'needs_input': bool(item.get('needs_input', False)),
                'pending_count': int(item.get('pending_count') or 0),
            }
            p_lbl = item.get('profile_label')
            if isinstance(p_lbl, str) and p_lbl.strip():
                row['profile_label'] = ''.join(c for c in p_lbl if 32 <= ord(c) != 127).strip()[:40]
            c_title = item.get('chat_title')
            if isinstance(c_title, str) and c_title.strip():
                row['chat_title'] = ''.join(c for c in c_title if 32 <= ord(c) != 127).strip()[:80]
            tool = item.get('active_tool')
            if isinstance(tool, str) and tool.strip():
                row['active_tool'] = ''.join(c for c in tool if 32 <= ord(c) != 127).strip()[:80]
            out.append(row)
            if len(out) >= 16:
                break
        return out

    def _broadcast_activity_wake() -> None:
        if not (hub and getattr(hub, 'configured', False)):
            return
        lp_pc = getattr(backend, 'local_profiles_pc', None)
        if not lp_pc:
            return
        with suppress(Exception):
            with store.lock:
                dev_rows = store.db.execute(
                    'SELECT id FROM devices WHERE profile=? AND status=?',
                    (store.profile, 'approved'),
                ).fetchall()
            for drow in dev_rows:
                dev_id = drow['id']
                grant_rev = store.local_profiles_revision(dev_id, lp_pc)
                if grant_rev is None:
                    continue
                filtered = _filter_non_sealed_active_sessions(dev_id)
                sig = hashlib.sha256(
                    json.dumps(filtered, sort_keys=True, separators=(',', ':')).encode('utf-8')
                ).hexdigest()
                with _activity_sig_lock:
                    prev = _activity_sig_by_device.get(dev_id)
                    if prev == sig:
                        continue
                    _activity_sig_by_device[dev_id] = sig
                # First observation with empty list needs no wake frame.
                if prev is None and not filtered:
                    continue
                if type(hub) is DirectNotificationHub:
                    hub.publish(dev_id, 'activity', kind='activity', grant_rev=grant_rev)
                else:
                    hub.publish(dev_id, 'activity', kind='activity')

    _activity_wake_scheduled = False
    _activity_wake_lock = __import__('threading').Lock()

    def _schedule_activity_wake() -> None:
        nonlocal _activity_wake_scheduled
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            _broadcast_activity_wake()
            return
        with _activity_wake_lock:
            if _activity_wake_scheduled:
                return
            _activity_wake_scheduled = True

        def _fire() -> None:
            nonlocal _activity_wake_scheduled
            with _activity_wake_lock:
                _activity_wake_scheduled = False
            asyncio.create_task(asyncio.to_thread(_broadcast_activity_wake))

        loop.call_later(0.25, _fire)

    app.state.broadcast_activity_wake = _broadcast_activity_wake
    if hasattr(backend, 'on_activity_changed') and getattr(backend, 'on_activity_changed', None) is None:
        backend.on_activity_changed = _schedule_activity_wake

    def error_response(request, status, detail):
        c3 = (request.url.path.startswith('/mobile/v1/requests/')
              or request.headers.get('x-hermes-mobile-read-budget-ms') is not None
              or request.headers.get('x-hermes-mobile-signals') == '1')
        if c3 and not isinstance(detail, dict):
            code = {401:'UNAUTHORIZED',403:'SIGNALS_SCOPE_CHANGED',404:'SIGNALS_REF_UNAVAILABLE',
                    409:'SIGNALS_CORRELATION',410:'SIGNALS_REF_EXPIRED',422:'SIGNALS_REF_INVALID',
                    503:'SIGNALS_UNAVAILABLE'}.get(status)
            if code is not None:detail = {'code':code}
        return JSONResponse({'detail':detail},status_code=status)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        response = error_response(request,exc.status_code,exc.detail)
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        if is_mobile_bootstrap(request.method, request.url.path):
            return error_response(request, 422, 'invalid mobile bootstrap body')
        return error_response(request, 422, {'code': 'INVALID_REQUEST_BODY'})

    async def read_and_dispatch(request, call_next, current=lambda: None):
        current()
        protocol = request.headers.get('X-Hermes-Mobile-Protocol')
        if protocol is not None and protocol not in {'1', '2'}:
            return JSONResponse({'detail': 'unsupported mobile protocol', 'supported_mobile_protocols': [1, 2]},
                                status_code=426, headers={'X-Hermes-Mobile-Protocols': '1,2'})
        from .voice_http import MAX_AUDIO_BYTES, is_voice_upload
        no_body = (
            request.method == 'GET'
            and (
                request.url.path == '/mobile/v1/health'
                or request.url.path == '/mobile/v1/wake-active-sessions'
                or bool(re.fullmatch(r'/mobile/v1/wake-preview/[0-9a-f]{64}', request.url.path))
            )
        )
        if no_body:
            if request.headers.get('transfer-encoding'):
                return JSONResponse({'detail': 'GET request must not carry a body'}, status_code=400)
            clen_hdr = request.headers.get('content-length')
            if clen_hdr and clen_hdr.strip() not in ('0', ''):
                return JSONResponse({'detail': 'GET request must not carry a body'}, status_code=400)
        limit = (MAX_AUDIO_BYTES if is_voice_upload(request) else
                 11 * 1024 * 1024 if request.url.path == '/mobile/v1/uploads' else 64 * 1024)
        length = request.headers.get('content-length')
        if length and (not length.isdecimal() or int(length) > limit):
            return JSONResponse({'detail': 'request too large'}, status_code=413)
        chunks, size = [], 0
        try:
            async for chunk in request.stream():
                current()
                if no_body and len(chunk) > 0:
                    return JSONResponse({'detail': 'GET request must not carry a body'}, status_code=400)
                size += len(chunk)
                if size > limit:
                    return JSONResponse({'detail': 'request too large'}, status_code=413)
                chunks.append(chunk)
        finally:
            current()
        request._body = b''.join(chunks)
        try:
            response = await call_next(request)
            response.headers['X-Hermes-Mobile-Protocol'] = protocol or '1'
            response.headers['X-Hermes-Mobile-Protocols'] = '1,2'
            return response
        except Exception:
            return error_response(request,503,'bridge I/O unavailable')
        finally:
            if (request.url.path.startswith('/mobile/v1/requests/')
                    or request.headers.get('x-hermes-mobile-read-budget-ms') is not None
                    or request.headers.get('x-hermes-mobile-signals') == '1'):
                current()

    @app.middleware('http')
    async def private_voice_cache(request, call_next):
        incoming_cid = request.headers.get('x-correlation-id', '')
        cid = (incoming_cid if re.fullmatch(r'[A-Za-z0-9_-]{4,64}', incoming_cid)
               else f'hm-{secrets.token_hex(6)}')
        request.state.correlation_id = cid
        try:
            deadline = read_deadline(request)
            async with asyncio.timeout_at(deadline):
                response = await transport(request, call_next)
                publication = getattr(request.state, 'local_profile_publication', None)
                if publication is not None:
                    publication()
        except PermissionError:
            response = error_response(request,401,'unauthorized')
        except lp.LocalProfilesError as exc:
            response = error_response(request, lp.ERROR_STATUS[exc.code], {'code': exc.code})
        except HTTPException as exc:
            response = error_response(request,exc.status_code,exc.detail)
        except Exception:
            response = error_response(request,503,'bridge I/O unavailable')
        finally:
            pending = getattr(request.state,'mobile_signal_submission',None)
            if pending is not None:delivery.finished(*pending)
        # Includes auth/size/schema/errors and audio validators, not just success.
        if request.url.path != '/mobile/v1/health':
            response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Correlation-Id'] = cid
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'none'"
        if request.url.scheme == 'https':
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    async def transport(request, call_next):
        read_deadline(request)  # before body parsing, auth and any backend lock
        if request.url.scheme != 'https' and not (
            allow_loopback_http and request.url.hostname in ('127.0.0.1', 'localhost', '::1')
        ):
            return JSONResponse({'detail': 'TLS required'}, status_code=426)
        # Authenticate before multipart parsing or allocating a large request body.
        path = request.url.path
        bootstrap = is_mobile_bootstrap(request.method, path)
        def current():
            return None
        if not bootstrap:
            wake_preview_ok = False
            try:
                device = initialize_authority(request)
            except PermissionError:
                raw_auth = request.headers.get('authorization', '')
                if raw_auth.startswith('Bearer wk1_'):
                    try:
                        wake_dev = store.authenticate_wake(raw_auth[7:])
                    except PermissionError:
                        pass
                    else:
                        if request.method == 'GET' and (
                            path == '/mobile/v1/wake-active-sessions'
                            or re.fullmatch(r'/mobile/v1/wake-preview/[0-9a-f]{64}', path)
                        ):
                            clen = request.headers.get('content-length')
                            if request.headers.get('transfer-encoding') or (clen and clen.strip() not in ('0', '')):
                                return JSONResponse({'detail': 'GET wake endpoint must not carry a body'}, status_code=400)
                            request.state.wake_preview_device = wake_dev
                            request.state.wake_preview_token = raw_auth[7:]
                            device = wake_dev
                            wake_preview_ok = True
                        else:
                            return error_response(request, 403, {'code': 'WAKE_TOKEN_SCOPE_DENIED'})
                if not wake_preview_ok:
                    return error_response(request,401,'unauthorized')
            if not wake_preview_ok:
                current, _ = authority_fence(request, device)
        elif path == '/mobile/v1/health':
            clen = request.headers.get('content-length')
            if clen and clen.strip() not in ('0', ''):
                return JSONResponse({'detail': 'GET health must not carry a body'}, status_code=400)
            try:
                host = request.client.host if request.client else 'unknown'
                _check_sliding_rate(health_rate, host, 60, 'health rate limit')
                request.state.health_rate_checked = True
            except HTTPException as exc:
                return JSONResponse({'detail': exc.detail}, status_code=exc.status_code, headers=exc.headers)
        else:
            try:
                bootstrap_limit(request)
                request.state.bootstrap_rate_checked = True
            except HTTPException as exc:
                return JSONResponse({'detail': exc.detail}, status_code=exc.status_code, headers=exc.headers or {})
        refs = request.headers.getlist(lp.HEADER)
        catalogue = path == lp.CATALOGUE_PATH and request.method == 'GET'
        if refs:
            if not lp.addressed_allowed(request.method, path):
                raise lp.LocalProfilesError('BLOCKED_PROFILE_METHOD')
            if len(refs) != 1 or not lp.valid_ref(refs[0]):
                raise lp.LocalProfilesError('LOCAL_PROFILES_INVALID_REQUEST')
            if lp.addressed_write(request.method, path) and getattr(backend, 'local_profiles_write_available', None) is not True:
                raise lp.LocalProfilesError('BLOCKED_PROFILE_METHOD')
            request.state.local_profile_ref = refs[0]
        if refs or catalogue:
            request.state.local_profile_authorize = local_guard(request, device)
            current = request.state.local_profile_authorize
        from .voice_http import is_voice_upload
        if path == '/mobile/v1/uploads' or is_voice_upload(request):
            if upload_slots.locked():
                return JSONResponse({'detail': {'code': 'UPLOAD_BUSY',
                    'upstream_attempted': False}}, status_code=429)
            await upload_slots.acquire()
            try:
                return await read_and_dispatch(request, call_next, current)
            finally:
                upload_slots.release()
        return await read_and_dispatch(request, call_next, current)

    @app.exception_handler(PermissionError)
    async def permission_error(request, exc):
        return error_response(request,401,'unauthorized')

    def initialize_authority(request, *, strict=False):
        value = request.headers.get('authorization', '')
        if not value.startswith('Bearer '):
            raise PermissionError('unauthorized')
        device = store.authenticate(value[7:])
        runtime, cg = getattr(backend, '_expected_runtime', None), getattr(backend, 'generation', None)
        if strict:
            from .signal_contract import generation
            # DesktopLink.generation is a local revision; the wire nonce belongs
            # to the negotiated child. Keep the local revision in request_authority.
            wire_generation = getattr(getattr(backend, 'signal_buffers', None), 'generation', None)
            if runtime is None or cg is None or not generation(wire_generation):
                raise failure(503, 'SIGNALS_UNAVAILABLE')
        request.state.authority_profile = store.profile
        request.state.request_authority = (store.profile,runtime,cg)
        return device

    async def auth(request: Request):
        value = request.headers.get('authorization', '')
        if not value.startswith('Bearer '):
            raise HTTPException(401, 'unauthorized')
        device = store.authenticate(value[7:])
        request.state.authority_profile = store.profile
        return device

    def authorize_dispatch(request, device):
        # Re-read the exact credential, not just a previously resolved device ID.
        # Called after waiting and within the reservation transaction. Revoke,
        # replacement, expiry and access-token rotation all invalidate waiters.
        value = request.headers.get('authorization', '')
        original_profile = getattr(request.state, 'authority_profile', store.profile)
        if original_profile != store.profile:
            # Authenticate the ORIGINAL grant before reporting owner drift. Do
            # not mutate Store.profile or accidentally authenticate a new owner.
            with store.lock:
                row = store.db.execute('SELECT token_hash,status,token_expires FROM devices '
                    'WHERE id=? AND profile=?', (device, original_profile)).fetchone()
            if (not value.startswith('Bearer ') or row is None or row['status'] != 'approved'
                    or row['token_expires'] <= time.time() or not row['token_hash']
                    or not hmac.compare_digest(row['token_hash'], digest(value[7:]))):
                raise PermissionError('unauthorized')
            raise HTTPException(403, 'session authority changed')
        if not value.startswith('Bearer ') or store.authenticate(value[7:]) != device:
            raise PermissionError('unauthorized')

    def local_guard(request, device, *, optional=False):
        pc = getattr(backend, 'local_profiles_pc', None)
        revision = (store.local_profiles_revision(device, pc)
                    if isinstance(pc, str) else None)
        if revision is None:
            if optional:
                return None
            raise lp.LocalProfilesError('LOCAL_PROFILES_GRANT_REQUIRED')
        channel = (getattr(backend, 'generation', None), getattr(backend, '_expected_runtime', None))
        if getattr(backend, 'local_profiles_available', None) is not True:
            if optional:
                return None
            raise lp.LocalProfilesError('BLOCKED_SDK_FEATURE_UNAVAILABLE')

        def current():
            with store.lock:
                authorize_dispatch(request, device)
                if store.local_profiles_revision(device, pc) != revision:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_GRANT_CHANGED')
            if (getattr(backend, 'local_profiles_available', None) is not True
                    or getattr(backend, 'local_profiles_pc', None) != pc
                    or (getattr(backend, 'generation', None),
                        getattr(backend, '_expected_runtime', None)) != channel):
                raise lp.LocalProfilesError('LOCAL_PROFILES_CHANNEL_CHANGED')

        def commit_locked(action):
            with store.lock:
                authorize_dispatch(request, device)
                if store.local_profiles_revision(device, pc) != revision:
                    raise lp.LocalProfilesError('LOCAL_PROFILES_GRANT_CHANGED')
                if (getattr(backend, 'local_profiles_available', None) is not True
                        or getattr(backend, 'local_profiles_pc', None) != pc
                        or (getattr(backend, 'generation', None),
                            getattr(backend, '_expected_runtime', None)) != channel):
                    raise lp.LocalProfilesError('LOCAL_PROFILES_CHANNEL_CHANGED')
                return action()

        current.commit_locked = commit_locked
        return current

    async def local_read(request, method, params):
        from .hermes_adapter import BackendUnavailable

        current = request.state.local_profile_authorize
        try:
            current()
            value = await backend.read_local_profiles(method, params,
                profile_ref=getattr(request.state, 'local_profile_ref', None), authorize=current)
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        except BackendUnavailable:
            raise HTTPException(503, {'code': 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'}) from None
        finally:
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        request.state.local_profile_publication = current
        return value

    async def invoke(name, *args, guard=None, **kwargs):
        try:
            return await getattr(backend, name)(*args, **kwargs)
        except PermissionError:
            raise
        except Exception:
            raise HTTPException(503, 'backend unavailable') from None
        finally:
            # A lost reply is still an await: revocation and original owner
            # fences must win over the generic upstream-unavailable response.
            if guard is not None:
                guard()

    async def session(identity, current=None):
        # Native exact authority is independent of inventory coverage. Legacy
        # producers have no such contract: their permissive snapshot is NOT ACL.
        if callable(getattr(backend, 'exact_session_access', None)):
            import inspect
            parameters = inspect.signature(backend.exact_session_access).parameters
            kwargs = {'authorize': current} if 'authorize' in parameters else {}
            exact = await invoke('exact_session_access', identity, guard=current, **kwargs)
            available = isinstance(exact, dict) and exact.get('session_id') == identity
        else:
            rows = await invoke('list_sessions', guard=current)
            available = isinstance(rows, list) and any(
                isinstance(row, dict) and row.get('session_id') == identity for row in rows)
        if not available:
            raise HTTPException(404, 'session not available')
        watch(identity)

    async def published_call(method, *args):
        service = getattr(app.state, 'published_exports', None)
        if service is None:
            raise HTTPException(404, 'published file unavailable')
        from .exports import ExportError
        try:
            # The real authority schedules checks onto this loop. Never call it here.
            return await asyncio.to_thread(getattr(service, method), *args)
        except ExportError as error:
            code = {'unavailable': 404, 'device_not_approved': 403,
                    'session_forbidden': 403, 'scope_changed': 403, 'profile_changed': 403,
                    'integrity_failure': 409, 'oversize': 413, 'quota_exceeded': 507}.get(error.status, 503)
            raise HTTPException(code, 'published file unavailable') from None
        except Exception:
            raise HTTPException(503, 'published file unavailable') from None

    prefix = '/mobile/v1'
    health_rate: dict[str, list[float]] = {}
    upload_rate: dict[str, list[float]] = {}
    ota_apk_rate: dict[str, list[float]] = {}
    controls_rate: dict[str, list[float]] = {}
    controls_refresh_rate: dict[str, list[float]] = {}
    compress_rate: dict[str, list[float]] = {}

    def _check_sliding_rate(bucket: dict[str, list[float]], key: str, limit: int, detail):
        now = time.monotonic()
        if len(bucket) > 256:
            stale = [k for k, vals in bucket.items() if not any(now - t < 60 for t in vals)]
            for k in stale:
                bucket.pop(k, None)
            while len(bucket) >= 256:
                bucket.pop(next(iter(bucket)), None)
        recent = [t for t in bucket.get(key, []) if now - t < 60]
        if len(recent) >= limit:
            raise HTTPException(429, detail, headers={'Retry-After': '60'})
        bucket[key] = recent + [now]

    health_cache: dict[str, object] = {'ts': 0.0, 'caps': None}
    health_lock = asyncio.Lock()

    @app.get(prefix + '/health')
    async def health(request: Request):
        if not getattr(request.state, 'health_rate_checked', False):
            host = request.client.host if request.client else 'unknown'
            _check_sliding_rate(health_rate, host, 60, 'health rate limit')
        now = time.monotonic()
        if now - float(health_cache['ts']) < 2.0 and health_cache['caps'] is not None:
            caps = health_cache['caps']
        else:
            async with health_lock:
                now2 = time.monotonic()
                if now2 - float(health_cache['ts']) < 2.0 and health_cache['caps'] is not None:
                    caps = health_cache['caps']
                else:
                    try:
                        caps = await backend.capabilities()
                    except Exception:
                        caps = {}
                    health_cache['ts'] = time.monotonic()
                    health_cache['caps'] = caps
        return {'bridge': 'running', 'configured': caps.get('configured', False),
                'connected': caps.get('connected', False)}

    @app.get(prefix + '/pc-health')
    async def pc_health(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        now = time.monotonic()
        if now - float(health_cache['ts']) < 2.0 and health_cache['caps'] is not None:
            caps = health_cache['caps']
        else:
            async with health_lock:
                try:
                    caps = await backend.capabilities()
                except Exception:
                    caps = {}
                health_cache['ts'] = time.monotonic()
                health_cache['caps'] = caps
        tls_meta = await asyncio.to_thread(
            reconcile_loaded_tls_cert,
            getattr(app.state, 'tls_cert_path', None),
            getattr(app.state, 'loaded_tls_meta', None),
            getattr(app.state, 'loaded_tls_sha256', None),
        )
        uptime_seconds = max(0, int(time.monotonic() - float(getattr(app.state, 'started_at_mono', time.monotonic()))))
        ps = getattr(app.state, 'voice_provider_store', None)
        voice_local_avail = False
        if ps is not None and hasattr(ps, 'local_available'):
            with suppress(Exception):
                voice_local_avail = bool(ps.local_available())
        elif voice_inbox is not None and getattr(voice_inbox, 'processor', None) is not None:
            probe = getattr(voice_inbox.processor, 'is_available', None)
            if callable(probe):
                with suppress(Exception):
                    voice_local_avail = bool(probe())
            else:
                voice_local_avail = True
        return JSONResponse(
            {
                'bridge': 'running',
                'backend_mode': str(caps.get('backend_mode') or 'stock'),
                'configured': bool(caps.get('configured', False)),
                'connected': bool(caps.get('connected', False)),
                'bridge_uptime_seconds': uptime_seconds,
                'voice_local_available': voice_local_avail,
                **tls_meta,
            },
            headers={'Cache-Control': 'no-store'},
        )

    @app.post(prefix + '/logout')
    async def logout_device(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        device_artifact_ids: set[str] = set()
        with suppress(Exception), store.lock:
            for tbl in ('addressed_uploads_v1', 'materialized_attachments_v1'):
                exists = store.db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                    (tbl,),
                ).fetchone()
                if exists:
                    rows = store.db.execute(
                        f'SELECT artifact_id FROM {tbl} WHERE device=?',
                        (device,),
                    ).fetchall()
                    device_artifact_ids.update(str(r['artifact_id']) for r in rows if r['artifact_id'])
        try:
            store.revoke(device)
        except KeyError:
            if hasattr(store, 'clear_device_tokens'):
                store.clear_device_tokens(device)
        with suppress(Exception):
            staging.purge_device(device)
        with suppress(Exception):
            staging.cleanup()
        with suppress(Exception):
            _prune_orphan_addressed_uploads()
        with suppress(Exception), profile_push_refs_lock:
            for k in [k for k in list(profile_push_refs) if isinstance(k, tuple) and len(k) == 2 and k[1] == device]:
                profile_push_refs.pop(k, None)
        with suppress(Exception):
            if hub is not None and hasattr(hub, 'clear_device'):
                hub.clear_device(device)
        with suppress(Exception):
            live_hub.close_device(device, 4401)
        with suppress(Exception), _activity_sig_lock:
            _activity_sig_by_device.pop(device, None)
        with suppress(Exception):
            if voice_inbox is not None and hasattr(voice_inbox, 'purge_device'):
                voice_inbox.purge_device(device)
        with suppress(Exception):
            ps = getattr(getattr(voice_inbox, 'processor', None), 'provider_store', None) if voice_inbox is not None else None
            if ps is None:
                ps = getattr(app.state, 'voice_provider_store', None)
            if ps is not None and hasattr(ps, 'clear_device'):
                ps.clear_device(device)
        with suppress(Exception):
            failed_ids = _prune_materialized_and_pending(device_artifact_ids)
            with store.transaction() as db:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
                ).fetchone()
                if exists:
                    for aid in (device_artifact_ids - failed_ids):
                        db.execute(
                            'DELETE FROM materialized_attachments_v1 WHERE device=? AND artifact_id=?',
                            (device, aid),
                        )
        return {'logged_out': True}

    @app.get(prefix + '/capabilities')
    async def capabilities(request: Request, device=Depends(auth)):
        local = local_guard(request, device, optional=True)
        try:
            caps = await backend.capabilities()
        except Exception:
            caps = {'configured': False, 'connected': False, 'submissions': False,
                    'sessions': False, 'files': False, 'decisions': False}
        caps.pop(lp.CAPABILITY, None)  # only this authenticated device's guard may advertise it
        caps.pop(lp.WRITE_CAPABILITY, None)
        if local is not None:
            request.state.local_profiles_probe = True
            try:
                local()
                await backend.read_local_profiles(lp.CATALOGUE, {}, authorize=local)
                local()
            except (lp.LocalProfilesError, PermissionError):
                pass  # failed opt-in must not disable existing default capability discovery
            else:
                caps[lp.CAPABILITY] = True
                if getattr(backend, 'local_profiles_write_available', False) is True:
                    caps[lp.WRITE_CAPABILITY] = True
                request.state.local_profile_publication = local
        correlated = bool(caps.get('configured') and caps.get('connected')
                          and caps.get('session_authority')
                          and 'durable-admission-v1' in caps.get('canonical_capabilities', [])
                          and callable(getattr(backend, 'receipt', None)))
        protocol = bool(caps.get('configured') and caps.get('connected')
                        and caps.get('session_authority'))
        # These are implemented protocol surfaces, NOT provider/session ACL grants.
        # The canonical owner authenticates and authorizes every actual RPC.
        authorize_dispatch(request, device)
        import inspect
        def parameter(name, field):
            try:
                return field in inspect.signature(getattr(backend, name)).parameters
            except (AttributeError, TypeError, ValueError):
                return False
        local_voice = (getattr(app.state, 'voice_inbox', None) is not None
            and app.state.voice_inbox.processor is not None
            and caps.get('configured') is True and caps.get('connected') is True
            and caps.get('session_authority') is True
            and getattr(app.state, 'voice_retention_health', None) != 'unavailable')
        return {**caps,
                # Own authenticated pairing identity, never a backend/caller assertion.
                # authorize_dispatch above remains the post-await credential/profile fence.
                'mobile_device_id': device, 'mobile_device_profile': store.profile,
                'mobile_protocol': 2, 'supported_mobile_protocols': [1, 2],
                'mobile_protocol_min': 1, 'mobile_protocol_max': 2,
                'legacy_transcript_protocol': 1, 'canonical_transcript_protocols': [2],
                'document_admission': caps.get('document_admission') is True,
                'pdf_attachments': caps.get('pdf_attachments') is True,
                'queued_admission_cancel': caps.get('queued_admission_cancel') is True,
                'sessions_pagination_available': caps.get('sessions_pagination_available') is True,
                'history_pagination_available': caps.get('history_pagination_available') is True,
                'reply_context': protocol and parameter('submit', 'reply_to'),
                'reply_context_mode': 'validated-visible-canonical-quote',
                'artifact_range': True, 'artifact_resume_validator': 'strong-etag-sha256',
                'artifact_resume_requires_if_range': True,
                'project_management': bool(caps.get('mobile_channel_gates', {}).get('projects')),
                'session_branch': bool(caps.get('mobile_channel_gates', {}).get('branch')),
                'session_workspace': bool(caps.get('mobile_channel_gates', {}).get('workspace')),
                'session_export': bool(caps.get('mobile_channel_gates', {}).get('export')),
                'session_layout': bool(caps.get('mobile_layout_available')),
                'session_appearance': bool(caps.get('mobile_channel_gates', {}).get('appearance')
                    and caps.get('mobile_metadata_read_available') and caps.get('mobile_presentation_available')),
                'durable_create_request_id': parameter('create_session', 'request_id'),
                'mark_read': bool(caps.get('mobile_metadata_read_available')
                    and caps.get('mobile_unread_readback_available')),
                'clarify_response': bool(caps.get('mobile_clarify_response_available')),
                'clarify_answer_type': 'string',
                'sessions': protocol and callable(getattr(backend, 'create_session', None)),
                'submissions': protocol and callable(getattr(backend, 'submit', None)),
                'decisions': protocol and callable(getattr(backend, 'decide', None)),
                'files': bool(caps.get('files', False)),
                'permissions_verified': False,
                'capability_semantics': 'implemented_protocol_methods_not_acl',
                'correlated_receipts': correlated,
                'push_configured': bool(hub and hub.configured),
                'push_transport': 'direct_ws',
                'mobile_signals_version': 1,
                'mobile_signals_available': delivery.available,
                'push_events_available': False,  # foreground-only candidate; no push producer
                'published_outputs': bool(caps.get('configured') and caps.get('connected')
                                          and getattr(app.state, 'published_exports', None)),
                'supported_published_mime_types': sorted(PUBLISHED_MIME_EXT),
                'upload_staging': True, 'streaming': False, 'audio': local_voice,
                'local_voice_v1': {'available': local_voice,
                    'unavailable_reason': None if local_voice else 'Nie potwierdzono lokalnego silnika i bieżącej authority sesji.'},
                'local_voice_stt': local_voice,
                'local_voice_tts': local_voice, 'voice_max_audio_bytes': 12*1024*1024,
                'voice_max_duration_seconds': 120, 'speech_max_characters': 32000,
                'speech_chunk_characters': MAX_TTS_CHUNK_CHARS, 'speech_polish_normalizer': True,
                'voice_review_required': True, 'speech_autoplay': False,
                'staging_quota_bytes': staging.quota_bytes,
                'staging_quota_files': staging.quota_files,
                'staging_ttl_seconds': staging.ttl, 'max_file_bytes': 10*1024*1024}

    def bootstrap_limit(request):
        if getattr(request.state, 'bootstrap_rate_checked', False):
            return
        host = request.client.host if request.client else 'unknown'
        path = request.url.path
        is_device_auth = path in ('/mobile/v1/device-auth/challenges', '/mobile/v1/device-auth/exchanges')
        bucket = device_auth_rate if is_device_auth else rate
        cap = 90 if is_device_auth else 30
        now = time.monotonic()
        if len(bucket) > 256:
            stale = [k for k, vals in bucket.items() if not any(now - t < 60 for t in vals)]
            for k in stale:
                bucket.pop(k, None)
            while len(bucket) >= 1024:
                bucket.pop(next(iter(bucket)), None)
        entries = [t for t in bucket.get(host, []) if now - t < 60]
        if len(entries) >= cap:
            retry_after = max(1, int(60 - (now - entries[0])) + 1)
            raise HTTPException(429, 'bootstrap rate limit', headers={'Retry-After': str(retry_after)})
        bucket[host] = entries + [now]

    @app.post(prefix + '/pairings')
    async def pair(body: Pair, request: Request):
        bootstrap_limit(request)
        if body.device_key is not None or body.device_signature is not None:
            if body.device_key is None or body.device_signature is None:
                raise HTTPException(422, 'incomplete device key enrollment')
            return store.device_keys.enroll(body.pair_token, body.device_name, body.device_key,
                                            body.device_signature, device_origin(request))
        identity = store.request_pairing(body.pair_token, body.device_name)
        return {'pairing_id': identity, 'status': 'pending'}

    @app.get(prefix + '/pairings/{identity}')
    async def poll(identity: str, request: Request, pair_token: str | None = Query(default=None, max_length=256)):
        bootstrap_limit(request)
        header_token = request.headers.get('x-hermes-pair-token', '').strip()
        effective = header_token or (pair_token or '')
        if not effective or len(effective) > 256:
            raise HTTPException(422, 'pair_token required')
        return store.poll_pairing(identity, effective)

    @app.post(prefix + '/device-auth/challenges')
    async def device_challenge(body: DeviceChallenge, request: Request):
        bootstrap_limit(request)
        try:
            return store.device_keys.challenge(body.device_id, body.pairing_id, body.profile, device_origin(request))
        except ChallengeLimit:
            raise HTTPException(429, 'device challenge limit', headers={'Retry-After': '60'}) from None

    @app.post(prefix + '/device-auth/exchanges')
    async def device_exchange(body: DeviceExchange, request: Request):
        bootstrap_limit(request)
        ttl_hdr = request.headers.get('x-hermes-token-ttl-support', '').strip()
        req_ttl = 3600 if ttl_hdr == '3600' else None
        try:
            return store.device_keys.exchange(body.device_id, body.pairing_id, body.profile,
                                              device_origin(request), body.challenge, body.signature,
                                              ttl=req_ttl)
        except DeviceRevoked:
            raise HTTPException(403, {'code': 'DEVICE_REVOKED'}) from None

    wake_token_rate: dict[str, list[float]] = {}

    @app.post(prefix + '/device-auth/lock')
    async def lock_device_session(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        store.lock_device_session(device)
        with suppress(Exception):
            live_hub.close_device(device, 4401)
        return JSONResponse({'locked': True}, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/device-auth/wake-token')
    async def issue_device_wake_token(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        _check_sliding_rate(wake_token_rate, device, 20, {'code': 'WAKE_TOKEN_RATE_LIMITED'})
        return JSONResponse(store.issue_wake_token(device), headers={'Cache-Control': 'no-store'})

    @app.delete(prefix + '/device-auth/wake-token')
    async def revoke_device_wake_token(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        store.revoke_wake_token(device)
        return JSONResponse({'revoked': True}, headers={'Cache-Control': 'no-store'})

    @app.put(prefix + '/device-auth/sealed-profiles')
    async def update_device_sealed_profiles(body: SealedProfilesUpdate, request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        valid_refs: list[str] = []
        for ref in body.sealed_profiles:
            if not isinstance(ref, str) or not lp.valid_ref(ref):
                raise HTTPException(422, {'code': 'SEALED_PROFILE_REF_INVALID'})
            if ref not in valid_refs:
                valid_refs.append(ref)
        saved_refs = store.set_sealed_profiles(device, valid_refs)
        return JSONResponse({'sealed_profiles': saved_refs}, headers={'Cache-Control': 'no-store'})

    @app.get(prefix + '/sessions')
    async def sessions(request: Request, cursor: str | None = None, device=Depends(auth)):
        if getattr(request.state, 'local_profile_ref', None) is not None:
            if set(request.query_params) - {'cursor'} or len(request.query_params.getlist('cursor')) > 1:
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
            params: dict[str, object] = {'scope': 'stored', 'limit': lp.LIST_LIMIT}
            if cursor is not None:
                if not cursor or len(cursor) > 512:
                    raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
                params['cursor'] = cursor
            result = await local_read(request, lp.INVENTORY, params)
            pins = _load_addressed_pins(request.state.local_profile_ref)
            if pins and isinstance(result, dict) and isinstance(result.get('sessions'), list):
                for row in result['sessions']:
                    if isinstance(row, dict) and type(row.get('pinned')) is not bool:
                        sid = row.get('session_id')
                        if sid in pins:
                            row['pinned'] = pins[sid]
            return result
        current, _ = authority_fence(request, device)
        if callable(getattr(backend, 'session_inventory', None)):
            result = await invoke_caller_mutation('session_inventory', request, device, current,
                **({'cursor': cursor} if cursor is not None else {}))
            current()
            authorize_dispatch(request, device)
            return result
        if cursor is not None:
            raise HTTPException(409, 'source pagination unavailable')
        return {'sessions': await invoke('list_sessions', guard=current), 'coverage': 'unavailable',
                'has_more': True, 'complete': False, 'pagination_available': False,
                'order_available': False, 'order': None, 'presentation_available': False}

    @app.get(prefix + '/profiles')
    async def profiles(request: Request, device=Depends(auth)):
        if request.query_params:
            raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        return await local_read(request, lp.CATALOGUE, {})

    @app.post(prefix + '/tokens/refresh')
    async def refresh(body: RefreshToken, request: Request):
        bootstrap_limit(request)
        return store.refresh(body.refresh_token)

    async def invoke_caller_mutation(name, request, device, current, *args, **extra):
        import inspect

        from .hermes_adapter import BackendUnavailable, ViewRefreshRequired
        fn = getattr(backend, name, None)
        if not callable(fn):
            raise HTTPException(503, 'backend unavailable')
        def authorize():
            authorize_dispatch(request, device)
            try:
                current()
            except HTTPException:
                raise BackendUnavailable('canonical owner changed; operation outcome unknown') from None
        authorize()
        try:
            parameters = inspect.signature(fn).parameters
            kwargs = {'authorize': authorize} if 'authorize' in parameters else {}
            if 'authorize_provenance' in parameters:
                # Exact historical created-ID disclosure still needs the
                # current bearer, but cannot claim the former runtime is current.
                kwargs['authorize_provenance'] = lambda: authorize_dispatch(request, device)
            if 'intent_scope' in parameters:
                kwargs['intent_scope'] = (store.profile, device)
            if any(key not in parameters for key in extra):
                raise HTTPException(409, 'backend feature unavailable')
            kwargs.update(extra)
            return await fn(*args, **kwargs)
        except PermissionError:
            raise
        except ViewRefreshRequired:
            if name == 'session_view':
                raise HTTPException(409, {'code': 'refresh_required'}) from None
            raise HTTPException(503, 'backend unavailable') from None
        except Exception:
            raise HTTPException(503, 'backend unavailable') from None
        finally:
            # Lost ACKs must not bypass grant revocation/rotation/expiry. This
            # never retries a mutation or substitutes a new runtime binding.
            authorize_dispatch(request, device)

    def wire_snapshot(value, request):
        value = dict(value)
        legacy = value.pop('legacy_messages', None)
        if request.headers.get('X-Hermes-Mobile-Protocol') != '2' and isinstance(legacy, list):
            value['messages'] = legacy
        return value

    @app.get(prefix + '/session-create-receipts', response_model=CreateReceiptReadback)
    async def create_receipt(request: Request,
                             request_id: str = Query(min_length=1, max_length=128), device=Depends(auth)):
        # Existing caller ledger only. No session ACL/inventory/owner RPC or writer.
        from .feature_contracts import literal_id
        current, _ = authority_fence(request, device)
        current()
        try:
            literal_id(request_id)
            if (set(request.query_params) != {'request_id'}
                    or len(request.query_params.getlist('request_id')) != 1):
                raise ValueError('invalid original request')
        except ValueError:
            raise HTTPException(422, 'invalid original create request') from None
        try:
            value = await invoke_caller_mutation('session_create_receipt', request, device,
                                                  current, request_id)
            current()
            result = CreateReceiptReadback.model_validate(value)
            if result.request_id != request_id:
                raise ValueError('receipt mismatch')
        except (ValueError, TypeError):
            raise HTTPException(503, 'create receipt unconfirmed') from None
        finally:
            current()
        return JSONResponse(result.model_dump(), headers={'Cache-Control': 'no-store'})

    _ADDRESSED_CREATES_DDL = (
        'CREATE TABLE IF NOT EXISTS addressed_creates_v1 ('
        'device TEXT NOT NULL, request_id TEXT NOT NULL, profile_ref TEXT NOT NULL, '
        'result_json TEXT NOT NULL, PRIMARY KEY (device, request_id))'
    )
    _ADDRESSED_DECISIONS_DDL = (
        'CREATE TABLE IF NOT EXISTS addressed_decisions_v1 ('
        'device TEXT NOT NULL, profile_ref TEXT NOT NULL, session_id TEXT NOT NULL, '
        'execution_generation INTEGER NOT NULL, prompt_id TEXT NOT NULL, '
        'choice TEXT NOT NULL, result_json TEXT NOT NULL, '
        'PRIMARY KEY (profile_ref, session_id, execution_generation, prompt_id))'
    )

    def _ensure_addressed_decisions_table(db):
        row = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='addressed_decisions_v1'"
        ).fetchone()
        if row is None:
            db.execute(_ADDRESSED_DECISIONS_DDL)
            return
        ddl = (row['sql'] or '').replace(' ', '').lower()
        if 'primarykey(device,' in ddl:
            db.execute('ALTER TABLE addressed_decisions_v1 RENAME TO addressed_decisions_v1_old')
            db.execute(_ADDRESSED_DECISIONS_DDL)
            db.execute(
                'INSERT OR IGNORE INTO addressed_decisions_v1 '
                'SELECT device, profile_ref, session_id, execution_generation, prompt_id, choice, result_json '
                'FROM addressed_decisions_v1_old'
            )
            db.execute('DROP TABLE addressed_decisions_v1_old')
    _ADDRESSED_UPLOADS_DDL = (
        'CREATE TABLE IF NOT EXISTS addressed_uploads_v1 ('
        'artifact_id TEXT NOT NULL PRIMARY KEY, device TEXT NOT NULL, '
        'profile_ref TEXT NOT NULL, session_id TEXT NOT NULL, '
        "mime TEXT NOT NULL, sha256 TEXT NOT NULL, filename TEXT NOT NULL DEFAULT '')"
    )
    _ADDRESSED_PINS_V2_DDL = (
        'CREATE TABLE IF NOT EXISTS addressed_session_pins_v2 ('
        'profile_ref TEXT NOT NULL, '
        'session_id TEXT NOT NULL, '
        'pinned INTEGER NOT NULL, '
        'updated_at REAL NOT NULL, '
        'PRIMARY KEY (profile_ref, session_id))'
    )

    def _record_addressed_pin(profile_ref: str, session_ids, pinned: bool):
        ids = [sid for sid in session_ids if isinstance(sid, str) and sid]
        if not ids or not isinstance(profile_ref, str) or not profile_ref:
            return
        now = time.time()
        flag = 1 if pinned else 0
        with store.transaction() as db:
            db.execute(_ADDRESSED_PINS_V2_DDL)
            for sid in ids:
                db.execute(
                    'INSERT OR REPLACE INTO addressed_session_pins_v2 (profile_ref, session_id, pinned, updated_at) '
                    'VALUES (?, ?, ?, ?)',
                    (profile_ref, sid, flag, now),
                )
            count = db.execute('SELECT COUNT(*) FROM addressed_session_pins_v2').fetchone()[0]
            if count > 2000:
                db.execute(
                    'DELETE FROM addressed_session_pins_v2 WHERE rowid IN ('
                    'SELECT rowid FROM addressed_session_pins_v2 ORDER BY updated_at ASC LIMIT ?)',
                    (count - 2000,),
                )

    def _load_addressed_pins(profile_ref: str) -> dict[str, bool]:
        if not isinstance(profile_ref, str) or not profile_ref:
            return {}
        with store.lock:
            result: dict[str, bool] = {}
            legacy_exists = store.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='addressed_session_pins_v1'"
            ).fetchone()
            if legacy_exists:
                for row in store.db.execute('SELECT session_id, pinned FROM addressed_session_pins_v1').fetchall():
                    result[row['session_id']] = bool(row['pinned'])
            v2_exists = store.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='addressed_session_pins_v2'"
            ).fetchone()
            if v2_exists:
                for row in store.db.execute(
                    'SELECT session_id, pinned FROM addressed_session_pins_v2 WHERE profile_ref=?',
                    (profile_ref,),
                ).fetchall():
                    result[row['session_id']] = bool(row['pinned'])
            return result

    def _ensure_addressed_uploads_schema(db):
        db.execute(_ADDRESSED_UPLOADS_DDL)
        cols = {row['name'] for row in db.execute('PRAGMA table_info(addressed_uploads_v1)')}
        if 'filename' not in cols:
            db.execute("ALTER TABLE addressed_uploads_v1 ADD COLUMN filename TEXT NOT NULL DEFAULT ''")
    watched_profile_sessions = {}  # (profile_ref, session_id, device) -> last_seen
    active_profile_submissions = {}  # (profile_ref, session_id, sub_id) -> {device, admission_id, created_at}
    profile_push_refs = {}  # (64-hex request_ref, device_or_none) -> {profile_ref, session_id, kind, prompt_id, created_at}
    import threading as _threading
    profile_push_refs_lock = _threading.Lock()

    def _remember_watched_profile_session(profile_ref: str, session_id: str, dev: str):
        key = (profile_ref, session_id, dev)
        watched_profile_sessions.pop(key, None)
        while len(watched_profile_sessions) >= 256:
            watched_profile_sessions.pop(next(iter(watched_profile_sessions)), None)
        watched_profile_sessions[key] = time.time()

    def _remember_active_profile_submission(profile_ref: str, session_id: str, sub_id: str, dev: str, admission_id: str):
        now_mono = time.monotonic()
        now_wall = time.time()
        expired = [
            k for k, v in active_profile_submissions.items()
            if (
                (now_mono - float(v['created_mono']) > 1800.0)
                if 'created_mono' in v
                else (now_wall - float(v.get('created_at', 0.0)) > 1800.0)
            )
        ]
        for k in expired:
            active_profile_submissions.pop(k, None)
        key = (profile_ref, session_id, sub_id)
        active_profile_submissions.pop(key, None)
        while len(active_profile_submissions) >= 256:
            active_profile_submissions.pop(next(iter(active_profile_submissions)), None)
        lp_pc = getattr(backend, 'local_profiles_pc', None)
        grant_rev = store.local_profiles_revision(dev, lp_pc) if (dev and lp_pc) else None
        active_profile_submissions[key] = {
            'device': dev,
            'admission_id': admission_id,
            'grant_rev': grant_rev,
            'created_at': now_wall,
            'created_mono': now_mono,
        }

    def persist_terminal_addressed_intent(
        device: str,
        submission_id: str,
        profile_ref: str,
        session_id: str,
        receipt: dict,
    ) -> bool:
        """Persist a confirmed terminal receipt into addressed_text_intents_v1 (monotonic terminal guard)."""
        if not isinstance(receipt, dict) or receipt.get('status') != 'terminal':
            return False
        with store.transaction() as db:
            has_tbl = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
            ).fetchone()
            if not has_tbl:
                return False
            cur_row = db.execute(
                'SELECT result_json FROM addressed_text_intents_v1 '
                'WHERE device=? AND submission_id=? AND profile_ref=? AND session_id=?',
                (device, submission_id, profile_ref, session_id),
            ).fetchone()
            if cur_row is None:
                return False
            with suppress(Exception):
                cur_val = json.loads(cur_row['result_json'])
                if isinstance(cur_val, dict) and cur_val.get('status') == 'terminal':
                    return True
            db.execute(
                'UPDATE addressed_text_intents_v1 SET result_json=?, updated_at=? '
                'WHERE device=? AND submission_id=? AND profile_ref=? AND session_id=?',
                (json.dumps(receipt), time.time(), device, submission_id, profile_ref, session_id),
            )
            return True

    def remember_profile_push_ref(
        nref,
        profile_ref,
        session_id,
        kind,
        prompt_id=None,
        *,
        device=None,
        chat_title=None,
        profile_label=None,
        grant_rev=None,
    ):
        now = time.time()
        clean_title = (
            ''.join(c for c in chat_title if 32 <= ord(c) != 127).strip()[:80]
            if isinstance(chat_title, str) and chat_title.strip()
            else None
        )
        clean_label = (
            ''.join(c for c in profile_label if 32 <= ord(c) != 127).strip()[:40]
            if isinstance(profile_label, str) and profile_label.strip()
            else None
        )
        lp_pc = getattr(backend, 'local_profiles_pc', None)
        resolved_rev = grant_rev if (grant_rev is not None and not isinstance(grant_rev, bool)) else (
            store.local_profiles_revision(device, lp_pc) if (device and lp_pc) else None
        )
        if device and lp_pc and (resolved_rev is None or isinstance(resolved_rev, bool)):
            return
        with profile_push_refs_lock:
            expired = [k for k, v in list(profile_push_refs.items()) if now - v['created_at'] > 3600]
            for k in expired:
                profile_push_refs.pop(k, None)
            while len(profile_push_refs) >= 256:
                profile_push_refs.pop(next(iter(profile_push_refs)), None)
            profile_push_refs[(nref, device)] = {
                'profile_ref': profile_ref,
                'session_id': session_id,
                'kind': kind,
                'prompt_id': prompt_id,
                'device': device,
                'grant_rev': resolved_rev,
                'chat_title': clean_title,
                'profile_label': clean_label,
                'created_at': now,
            }

    @app.post(prefix + '/sessions')
    async def create(body: Title, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            req_id = body.request_id or ('cr-' + secrets.token_hex(12))
            title = body.title.strip() if isinstance(body.title, str) and body.title.strip() else None
            async with writer:
                try:
                    current()
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                with store.transaction() as db:
                    db.execute(_ADDRESSED_CREATES_DDL)
                    prior = db.execute(
                        'SELECT profile_ref, result_json FROM addressed_creates_v1 WHERE device=? AND request_id=?',
                        (device, req_id),
                    ).fetchone()
                    if prior is not None:
                        if prior['profile_ref'] != ref:
                            raise HTTPException(409, 'create request conflict')
                        return JSONResponse(json.loads(prior['result_json']), headers={'Cache-Control': 'no-store'})
                try:
                    import inspect as _inspect
                    create_params = _inspect.signature(backend.create_local_profile).parameters
                    if body.project_id is not None and 'project_id' not in create_params:
                        raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
                    create_kwargs = {'authorize': current}
                    if body.project_id is not None:
                        create_kwargs['project_id'] = body.project_id
                    created = await backend.create_local_profile(ref, req_id, title, **create_kwargs)
                except PermissionError:
                    raise
                except HTTPException:
                    raise
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                with store.transaction() as db:
                    db.execute(_ADDRESSED_CREATES_DDL)
                    db.execute(
                        'INSERT OR REPLACE INTO addressed_creates_v1 VALUES(?,?,?,?)',
                        (device, req_id, ref, json.dumps(created)),
                    )
                _remember_watched_profile_session(ref, created['session_id'], device)
                return JSONResponse(created, headers={'Cache-Control': 'no-store'})
        current, _ = authority_fence(request, device)
        async with writer:
            with store.transaction():
                current()
                authorize_dispatch(request, device)
            extra = {k: v for k, v in {'cwd': body.cwd, 'request_id': body.request_id}.items() if v is not None}
            result = await invoke_caller_mutation('create_session', request, device, current, body.title, **extra)
            authorize_dispatch(request, device)
            try:
                current()
                if (result.get('creation_authority_changed') is True or
                        result.get('creation_authority_unverified') is True):
                    raise HTTPException(409, 'session authority changed')
            except HTTPException:
                # Keep known creation recoverable without representing old authority
                # data as a verified snapshot under the new binding.
                raise HTTPException(409, {'code': 'CREATION_AUTHORITY_CHANGED',
                    'known_created_session_id': result.get('session_id'),
                    'naming_status': 'unknown', 'authority_verified': False,
                    'creation_binding': result.get('creation_binding'),
                    'naming_request_id': result.get('naming_request_id'),
                    'naming_expected_revision': result.get('naming_expected_revision'),
                    'request_id': result.get('request_id')}) from None
            return wire_snapshot(result, request)

    @app.post(prefix + '/sessions/{identity}/metadata')
    async def metadata(identity: str, body: Metadata, request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        async with writer:
            current()
            authorize_dispatch(request, device)
            # Existing exact-caller receipts (notably deleted/archived targets)
            # must not depend on membership in a truncated current inventory.
            recover = getattr(backend, 'metadata_recovery', None)
            previous = None
            if callable(recover):
                try:
                    previous = recover(identity, body.operation, body.payload,
                        body.request_id, body.expected_revision,
                        intent_scope=(store.profile, device),
                        authorize=lambda: authorize_dispatch(request, device))
                except PermissionError:
                    raise
                except Exception:
                    raise HTTPException(503, 'metadata recovery unavailable') from None
            if previous is None:
                await session(identity, current)
            current()
            authorize_dispatch(request, device)
            result = await invoke_caller_mutation('metadata', request, device, current, identity,
                body.operation, body.payload, body.request_id, body.expected_revision)
            authorize_dispatch(request, device)
            current()
            if (not isinstance(result, dict) or result.get('session_id') != identity or
                    result.get('operation') != body.operation or
                    result.get('request_id') != body.request_id or
                    result.get('status') not in {'applied', 'rejected', 'unknown'}):
                raise HTTPException(503, 'metadata result unconfirmed')
            result = dict(result)
            if result['status'] == 'applied' and (
                    type(result.get('revision')) is not int or
                    result['revision'] < body.expected_revision or
                    (body.operation != 'appearance' and result['revision'] == body.expected_revision) or
                    (body.operation != 'delete' and not isinstance(result.get('snapshot'), dict)) or
                    (body.operation == 'delete' and 'snapshot' in result)):
                raise HTTPException(503, 'metadata result unconfirmed')
            if 'snapshot' in result:
                if result['snapshot'].get('session_id') != identity:
                    raise HTTPException(503, 'metadata snapshot mismatch')
                result['snapshot'] = wire_snapshot(result['snapshot'], request)
            if 'branched_snapshot' in result:
                child = result.get('branched_session_id')
                if (body.operation != 'branch' or not isinstance(child, str) or not child
                        or child == identity or result['branched_snapshot'].get('session_id') != child
                        or result.get('authority_verified') is not True):
                    raise HTTPException(503, 'branch provenance unconfirmed')
                result['branched_snapshot'] = wire_snapshot(result['branched_snapshot'], request)
            return result

    def authority_fence(request, device):
        if request.scope.get('type') == 'websocket' and not hasattr(request.state, 'request_authority'):
            raise failure(503, 'SIGNALS_UNAVAILABLE')
        profile, runtime, channel_generation = getattr(request.state, 'request_authority',
            (store.profile, getattr(backend, '_expected_runtime', None),
             getattr(backend, 'generation', None)))

        def current():
            authorize_dispatch(request, device)
            if (store.profile != profile or
                    getattr(backend, '_expected_runtime', None) != runtime or
                    getattr(backend, 'generation', None) != channel_generation):
                raise HTTPException(403, 'session authority changed')

        async def recheck(identity):
            # Optional file-index failure never grants canonical session access.
            # Pin across every await; authenticate the exact bearer again last.
            current()
            for stage in ('capabilities', 'session', 'capabilities'):
                value = (await session(identity, current)
                         if stage == 'session' else await invoke(stage, guard=current))
                current()
                if stage != 'session' and runtime is not None and (
                        value.get('connected') is not True or
                        value.get('session_authority') is not True or
                        value.get('profile') != profile or
                        tuple(value.get(k) for k in ('instance_id', 'profile_id',
                                                    'authority_epoch')) != runtime):
                    raise HTTPException(503, 'session authority unavailable')
            authorize_dispatch(request, device)

        return current, recheck

    @app.get(prefix + '/sessions/{identity:path}/view', include_in_schema=False)
    @app.get(prefix + '/sessions/{identity}/view')
    async def session_view(identity: str, request: Request, limit: int = Query(15, ge=1, le=15),
                           cursor: str | None = Query(None, min_length=1),
                           compact_ops: bool = Query(False), device=Depends(auth)):
        if getattr(request.state, 'local_profile_ref', None) is not None:
            if '/' in identity:
                # A literal slash in the ID arrived as %2F in ONE path segment.
                # Do not reinterpret a raw nested path or decode an ID twice.
                raw = request.scope.get('raw_path', b'')
                prefix_bytes, suffix = b'/mobile/v1/sessions/', b'/view'
                if not raw.startswith(prefix_bytes) or not raw.endswith(suffix) or (
                        b'/' in raw[len(prefix_bytes):-len(suffix)]):
                    raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
            params: dict[str, object] = {'session_id': identity, 'limit': limit}
            if cursor is not None:
                params['cursor'] = cursor
            if compact_ops:
                params['compact_ops'] = True
            if (set(request.query_params) - {'limit', 'cursor', 'compact_ops'}
                    or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params)
                    or not lp.valid_addressed_params(lp.VIEW, params)):
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
            page = await local_read(request, lp.VIEW, params)
            enriched = await asyncio.to_thread(
                reply_media.enrich_view_page,
                page,
                profile_ref=request.state.local_profile_ref,
                device_id=device,
            )
            from .reply_media import strip_internal_media_metadata
            return strip_internal_media_metadata(enriched)
        if '/' in identity:
            raise HTTPException(404, 'session not available')
        current, _ = authority_fence(request, device)
        current()
        from .session_metadata_gate import valid_channel_params
        params = {'profile': store.profile, 'session_id': identity, 'limit': limit}
        if cursor is not None:
            params['cursor'] = cursor
        if (set(request.query_params) - {'limit', 'cursor'}
                or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params)
                or not valid_channel_params('session.view.page', params)):
            raise HTTPException(422, 'invalid passive view request')
        # The exact, owner-bound native page is the access proof. Do not call the
        # legacy session()/recheck()/watch() chain (info, inventory and observation).
        try:
            call = lambda: invoke_caller_mutation('session_view', request, device, current,
                                                 identity, limit=limit, cursor=cursor)
            deadline = read_deadline(request)
            result = await bounded(call,deadline,current) if deadline is not None else await call()
        except TimeoutError:
            raise failure(503,'SIGNALS_UNAVAILABLE') from None
        finally:
            current()
        return result

    @app.get(prefix + '/sessions/{identity:path}/operations', include_in_schema=False)
    @app.get(prefix + '/sessions/{identity}/operations')
    async def session_operations(
        identity: str,
        request: Request,
        from_row_id: str = Query(..., min_length=1, max_length=128),
        to_row_id: str = Query(..., min_length=1, max_length=128),
        offset: int = Query(0, ge=0, le=5000),
        limit: int = Query(30, ge=1, le=100),
        device=Depends(auth),
    ):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(403, {'code': 'BLOCKED_PROFILE_ROUTE'})
        if '/' in identity:
            raw = request.scope.get('raw_path', b'')
            prefix_bytes, suffix = b'/mobile/v1/sessions/', b'/operations'
            if not raw.startswith(prefix_bytes) or not raw.endswith(suffix) or (
                    b'/' in raw[len(prefix_bytes):-len(suffix)]):
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        if (
            set(request.query_params) - {'from_row_id', 'to_row_id', 'offset', 'limit'}
            or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params)
            or any(ord(c) < 32 or ord(c) == 127 for c in from_row_id)
            or any(ord(c) < 32 or ord(c) == 127 for c in to_row_id)
        ):
            raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        current = request.state.local_profile_authorize
        ops_fn = getattr(backend, 'operations_local_profile', None)
        if not callable(ops_fn):
            raise HTTPException(404, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        try:
            current()
            result = await ops_fn(
                ref,
                identity,
                from_row_id=from_row_id,
                to_row_id=to_row_id,
                offset=offset,
                limit=limit,
                authorize=current,
            )
            current()
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get(prefix + '/sessions/{identity:path}/files', include_in_schema=False)
    @app.get(prefix + '/sessions/{identity}/files')
    async def session_files(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(403, {'code': 'BLOCKED_PROFILE_ROUTE'})
        if '/' in identity:
            raw = request.scope.get('raw_path', b'')
            prefix_bytes, suffix = b'/mobile/v1/sessions/', b'/files'
            if not raw.startswith(prefix_bytes) or not raw.endswith(suffix) or (
                    b'/' in raw[len(prefix_bytes):-len(suffix)]):
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        current = request.state.local_profile_authorize
        try:
            current()
            if callable(getattr(backend, 'session_files_local_profile', None)):
                scan_page = await backend.session_files_local_profile(ref, identity, authorize=current)
            else:
                scan_page = await local_read(request, lp.VIEW, {'session_id': identity, 'limit': 15})
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        enriched = await asyncio.to_thread(
            reply_media.enrich_view_page,
            scan_page,
            profile_ref=ref,
            device_id=device,
        )
        files: list[dict] = []
        seen_keys: set[tuple[str, str]] = set()
        for row in reversed(enriched.get('messages') or []):
            if not isinstance(row, dict):
                continue
            dm = row.get('display_metadata')
            refs = dm.get('reply_media') if isinstance(dm, dict) else None
            if isinstance(refs, list):
                for item in refs:
                    if not isinstance(item, dict) or not item.get('media_id'):
                        continue
                    dk = (str(item.get('sha256') or ''), str(item.get('filename') or ''))
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        files.append(item)
        for reg_item in reply_media.list_session_files(ref, identity, device_id=device):
            dk = (str(reg_item.get('sha256') or ''), str(reg_item.get('filename') or ''))
            if dk not in seen_keys:
                seen_keys.add(dk)
                files.append(reg_item)
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(
            {'session_id': identity, 'files': files, 'count': len(files)},
            headers={'Cache-Control': 'no-store'},
        )

    @app.get(prefix + '/sessions/{identity}/snapshot')
    async def snapshot(identity: str, request: Request, device=Depends(auth)):
        current, recheck = authority_fence(request, device)
        current()
        result = await invoke_caller_mutation('snapshot', request, device, current, identity)
        current()
        if result.get('session_id') != identity:
            raise HTTPException(409, 'snapshot target changed')
        watch(identity)
        if getattr(app.state, 'published_exports', None) is not None:
            try:
                refs = await published_call('list_for', device, identity)
                if not isinstance(refs, list) or any(not isinstance(ref, dict) or
                        ref.get('session_id') != identity for ref in refs):
                    raise HTTPException(503, 'published file metadata unavailable')
            except HTTPException:
                # Fail closed for files, not for independently authorized text.
                result = {**result, 'published_index_status': 'unavailable'}
            else:
                allowed = {'artifact_id', 'session_id', 'display_name', 'mime', 'size', 'sha256',
                           'status', 'hermes_accepted', 'expires_at'}
                safe_refs = [{k: v for k, v in ref.items() if k in allowed} for ref in refs]
                result = {**result, 'artifacts': [*result.get('artifacts', []), *safe_refs]}
        await recheck(identity)
        return wire_snapshot(result, request)

    @app.get(prefix + '/sessions/{identity}/history')
    async def history(identity: str, request: Request, cursor: str | None = None, device=Depends(auth)):
        if request.headers.get('X-Hermes-Mobile-Protocol') != '2':
            raise HTTPException(409, 'authoritative display history requires protocol 2')
        current, _ = authority_fence(request, device)
        result = await invoke_caller_mutation('session_history', request, device, current,
            identity, **({'cursor': cursor} if cursor is not None else {}))
        current()
        authorize_dispatch(request, device)
        if not isinstance(result, dict) or result.get('session_id') != identity:
            raise HTTPException(503, 'history page identity unconfirmed')
        watch(identity)
        return result

    @app.post(prefix + '/sessions/{identity}/admissions/{admission_id}/cancel')
    async def cancel_admission(identity: str, admission_id: str, body: AdmissionCancel,
                               request: Request, device=Depends(auth)):
        current, _ = authority_fence(request, device)
        async with writer:
            current()
            # Device-local durable evidence PLUS native session:submit authorisation.
            # A shared owner credential must not let another paired device cancel it.
            with store.lock:
                row = store.db.execute('SELECT result FROM receipts WHERE profile=? AND device=? '
                    'AND session=? AND json_extract(result, ?) = ?',
                    (store.profile, device, identity, '$.admission_id', admission_id)).fetchone()
            if row is None:
                raise HTTPException(404, 'admission unavailable to this caller')
            cached = json.loads(row['result'])
            if tuple(cached.get('owner_binding') or ()) != reference_binding():
                raise HTTPException(409, 'admission owner changed; cancellation not dispatched')
            result = await invoke_caller_mutation('cancel_admission', request, device, current,
                identity, admission_id, body.request_id)
            authorize_dispatch(request, device)
            current()
            if (not isinstance(result, dict) or result.get('session_id') != identity
                    or result.get('admission_id') != admission_id or result.get('request_id') != body.request_id
                    or result.get('queued_only') is not True
                    or result.get('status') not in {'applied', 'rejected', 'unknown'}):
                raise HTTPException(503, 'cancellation proof unconfirmed')
            if result['status'] == 'applied' and (result.get('native_status') != 'terminal'
                    or result.get('outcome') != 'cancelled' or result.get('authority_verified') is not True):
                raise HTTPException(503, 'terminal cancellation receipt unconfirmed')
            return result

    _ADDRESSED_INTENTS_DDL = (
        'CREATE TABLE IF NOT EXISTS addressed_text_intents_v1 ('
        'device TEXT NOT NULL, submission_id TEXT NOT NULL, profile_ref TEXT NOT NULL, '
        'session_id TEXT NOT NULL, fingerprint TEXT NOT NULL, result_json TEXT NOT NULL, '
        'created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0, '
        'PRIMARY KEY (device, submission_id))'
    )

    def _ensure_addressed_intents_table(db) -> None:
        db.execute(_ADDRESSED_INTENTS_DDL)
        cols = {r['name'] for r in db.execute('PRAGMA table_info(addressed_text_intents_v1)')}
        now_ts = time.time()
        if 'created_at' not in cols:
            db.execute('ALTER TABLE addressed_text_intents_v1 ADD COLUMN created_at REAL NOT NULL DEFAULT 0')
            db.execute('UPDATE addressed_text_intents_v1 SET created_at=? WHERE created_at <= 0', (now_ts,))
        if 'updated_at' not in cols:
            db.execute('ALTER TABLE addressed_text_intents_v1 ADD COLUMN updated_at REAL NOT NULL DEFAULT 0')
            db.execute('UPDATE addressed_text_intents_v1 SET updated_at=? WHERE updated_at <= 0', (now_ts,))

    app.state.prune_addressed_intents = _prune_addressed_intents

    @app.post(prefix + '/sessions/{identity}/submissions')
    async def submit(identity: str, body: Submission, request: Request, device=Depends(auth)):
        if not body.text.strip():
            raise HTTPException(422, 'Wymagany jest niepusty tekst; dla obrazu użyj „Załączony obraz.”')
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            if body.reply_to is not None:
                raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
            if len(body.attachments) > 5:
                raise HTTPException(422, {'code': 'TOO_MANY_ATTACHMENTS'})
            if len(set(body.attachments)) != len(body.attachments):
                raise HTTPException(422, {'code': 'DUPLICATE_ATTACHMENT'})
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            image_attachments: list[dict] = []
            submit_text = body.text
            att_ids = list(body.attachments)
            pending_docs: list[tuple] = []
            fingerprint = digest(json.dumps(
                {'profile_ref': ref, 'session_id': identity, 'text': body.text, 'attachments': att_ids},
                sort_keys=True,
            ))
            unknown = {
                'submission_id': body.submission_id,
                'admission_id': None,
                'session_id': identity,
                'profile_ref': ref,
                'status': 'unknown',
                'native_status': 'unknown',
                'outcome': None,
                'source': 'bridge',
            }
            async with _session_writer(ref, identity):
                try:
                    current()
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                # 1. Check idempotency FIRST so retries of an already-admitted submission_id
                # return the cached receipt instead of failing with a spurious 409 conflict.
                with store.transaction() as db:
                    _ensure_addressed_intents_table(db)
                    prior = db.execute(
                        'SELECT profile_ref, session_id, fingerprint, result_json '
                        'FROM addressed_text_intents_v1 WHERE device=? AND submission_id=?',
                        (device, body.submission_id),
                    ).fetchone()
                    if prior is not None:
                        if (prior['fingerprint'] != fingerprint
                                or prior['profile_ref'] != ref
                                or prior['session_id'] != identity):
                            raise HTTPException(409, 'submission payload conflict')
                        return JSONResponse(json.loads(prior['result_json']), headers={'Cache-Control': 'no-store'})
                # Expired staging must not invalidate a matching, already-recorded submission.
                if att_ids:
                    import base64
                    from .attachments import SUPPORTED_MIMES
                    with store.lock:
                        exists = store.db.execute(
                            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_uploads_v1'"
                        ).fetchone()
                        cols = (
                            {row['name'] for row in store.db.execute('PRAGMA table_info(addressed_uploads_v1)')}
                            if exists
                            else set()
                        )
                        select_cols = 'profile_ref, session_id, mime, sha256, filename' if 'filename' in cols else 'profile_ref, session_id, mime, sha256'
                    for aid in att_ids:
                        with store.lock:
                            u_row = (
                                store.db.execute(
                                    f'SELECT {select_cols} FROM addressed_uploads_v1 WHERE artifact_id=? AND device=?',
                                    (aid, device),
                                ).fetchone()
                                if exists
                                else None
                            )
                        if u_row is None or u_row['profile_ref'] != ref or u_row['session_id'] != identity:
                            raise HTTPException(404, 'attachment not found for this profile session')
                        _, raw_bytes = staging.read(aid, device)
                        if u_row['mime'] in ('image/png', 'image/jpeg'):
                            ext = 'png' if u_row['mime'] == 'image/png' else 'jpg'
                            img_idx = len(image_attachments) + 1
                            fname = f'mobile.{ext}' if img_idx == 1 else f'mobile_{img_idx}.{ext}'
                            image_attachments.append({
                                'content_base64': base64.b64encode(raw_bytes).decode('ascii'),
                                'filename': fname,
                                'ext': ext,
                            })
                        else:
                            if u_row['mime'] not in SUPPORTED_MIMES:
                                raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
                            raw_name = u_row['filename'] if 'filename' in u_row.keys() else ''
                            pending_docs.append((aid, raw_name, u_row['mime'], raw_bytes, u_row['sha256']))
                # 2. Enforce expected_visible_head once (StockHermesBackend enforces it inside submit_local_profile with compact_ops=True).
                if body.expected_visible_head is not None and not hasattr(backend, 'submit_local_profile'):
                    try:
                        if hasattr(backend, 'view_local_profile'):
                            head_page = await backend.view_local_profile(
                                ref, identity, limit=15, cursor=None, authorize=current,
                            )
                        elif hasattr(backend, 'read_local_profiles'):
                            head_page = await backend.read_local_profiles(
                                lp.VIEW,
                                {'session_id': identity, 'limit': 15, 'compact_ops': True},
                                profile_ref=ref,
                                authorize=current,
                            )
                        else:
                            raise HTTPException(503, {'code': 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'})
                    except lp.LocalProfilesError as exc:
                        raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                    live_vh = (head_page.get('window') or {}).get('visible_head') if isinstance(head_page, dict) else None
                    if live_vh is None or live_vh != body.expected_visible_head:
                        raise HTTPException(409, {'code': 'HISTORY_CHANGED_CONFLICT'})
                staged_paths: list[Path] = []
                materialized_aids: list[str] = []
                with store.transaction() as db:
                    _ensure_addressed_intents_table(db)
                    prior = db.execute(
                        'SELECT profile_ref, session_id, fingerprint, result_json '
                        'FROM addressed_text_intents_v1 WHERE device=? AND submission_id=?',
                        (device, body.submission_id),
                    ).fetchone()
                    if prior is not None:
                        if (prior['fingerprint'] != fingerprint
                                or prior['profile_ref'] != ref
                                or prior['session_id'] != identity):
                            raise HTTPException(409, 'submission payload conflict')
                        return JSONResponse(json.loads(prior['result_json']), headers={'Cache-Control': 'no-store'})
                    if pending_docs:
                        from .attachments import (
                            format_attachment_prompt_block,
                            materialize_clean_attachment,
                        )
                        protected_mat_ids = _protected_materialized_artifact_ids(db)
                        try:
                            for p_aid, p_name, p_mime, p_bytes, p_sha in pending_docs:
                                spath = materialize_clean_attachment(
                                    staging.root.parent,
                                    ref,
                                    identity,
                                    p_aid,
                                    p_name,
                                    p_mime,
                                    p_bytes,
                                    p_sha,
                                    protected_artifact_ids=protected_mat_ids | set(materialized_aids),
                                )
                                staged_paths.append(spath)
                                materialized_aids.append(p_aid)
                                submit_text += format_attachment_prompt_block(
                                    spath.name.split('_', 1)[-1],
                                    p_mime,
                                    len(p_bytes),
                                    p_sha,
                                    spath,
                                )
                        except Exception as exc:
                            for sp in staged_paths:
                                with suppress(OSError):
                                    sp.unlink(missing_ok=True)
                            if isinstance(exc, ValueError):
                                if str(exc) == 'MATERIALIZED_QUOTA_EXCEEDED':
                                    raise HTTPException(507, 'materialized attachment quota exceeded') from None
                                raise HTTPException(409, str(exc)) from None
                            if isinstance(exc, OSError):
                                raise HTTPException(500, 'attachment staging failed') from None
                            raise
                        db.execute(
                            'CREATE TABLE IF NOT EXISTS materialized_attachments_v1 '
                            '(device TEXT NOT NULL, artifact_id TEXT NOT NULL, submission_id TEXT, PRIMARY KEY(device, artifact_id))'
                        )
                        mat_cols = {r['name'] for r in db.execute('PRAGMA table_info(materialized_attachments_v1)')}
                        if 'submission_id' not in mat_cols:
                            db.execute('ALTER TABLE materialized_attachments_v1 ADD COLUMN submission_id TEXT')
                        for p_aid in materialized_aids:
                            db.execute(
                                'INSERT OR REPLACE INTO materialized_attachments_v1(device, artifact_id, submission_id) VALUES(?, ?, ?)',
                                (device, p_aid, body.submission_id),
                            )
                            db.execute(
                                "UPDATE artifacts SET lifecycle='submitted' WHERE id=? AND device=?",
                                (p_aid, device),
                            )
                    now_ts = time.time()
                    db.execute(
                        'INSERT INTO addressed_text_intents_v1 '
                        '(device, submission_id, profile_ref, session_id, fingerprint, result_json, created_at, updated_at) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        (device, body.submission_id, ref, identity, fingerprint, json.dumps(unknown), now_ts, now_ts),
                    )
                dispatch_state = {'dispatched': False}

                def _rollback_pre_rpc_submit() -> None:
                    if dispatch_state['dispatched']:
                        return
                    for sp in staged_paths:
                        with suppress(OSError):
                            sp.unlink(missing_ok=True)
                    with suppress(Exception), store.transaction() as db:
                        if materialized_aids:
                            exists = db.execute(
                                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
                            ).fetchone()
                            for m_aid in materialized_aids:
                                db.execute(
                                    "UPDATE artifacts SET lifecycle='staged' WHERE id=? AND device=? AND lifecycle='submitted'",
                                    (m_aid, device),
                                )
                                if exists:
                                    db.execute(
                                        'DELETE FROM materialized_attachments_v1 WHERE device=? AND artifact_id=?',
                                        (device, m_aid),
                                    )
                        db.execute(
                            'DELETE FROM addressed_text_intents_v1 WHERE device=? AND submission_id=? AND fingerprint=?',
                            (device, body.submission_id, fingerprint),
                        )

                import inspect as _inspect
                submit_params = _inspect.signature(backend.submit_local_profile).parameters
                submit_kwargs: dict[str, object] = {'authorize': current}
                if 'image_attachments' in submit_params:
                    if image_attachments:
                        submit_kwargs['image_attachments'] = image_attachments
                    elif 'image_attachment' in submit_params:
                        submit_kwargs['image_attachment'] = None
                else:
                    if len(image_attachments) > 1:
                        _rollback_pre_rpc_submit()
                        raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
                    submit_kwargs['image_attachment'] = image_attachments[0] if image_attachments else None
                try:
                    if '_dispatch_state' in submit_params:
                        submit_kwargs['_dispatch_state'] = dispatch_state
                    if body.expected_visible_head is not None and 'expected_visible_head' in submit_params:
                        submit_kwargs['expected_visible_head'] = body.expected_visible_head
                    receipt = await backend.submit_local_profile(
                        ref, identity, body.submission_id, submit_text, **submit_kwargs,
                    )
                    _remember_watched_profile_session(ref, identity, device)
                    if (isinstance(receipt, dict) and receipt.get('admission_id')
                            and receipt.get('status') in ('queued', 'admitted', 'running', 'started')):
                        _remember_active_profile_submission(
                            ref, identity, body.submission_id, device, receipt['admission_id'],
                        )
                except asyncio.CancelledError:
                    # Only a dispatch-aware adapter can prove prompt.submit was never started.
                    if '_dispatch_state' in submit_kwargs:
                        _rollback_pre_rpc_submit()
                    raise
                except PermissionError:
                    _rollback_pre_rpc_submit()
                    raise
                except lp.LocalProfilesError as exc:
                    if exc.code in {
                        'LOCAL_PROFILES_GRANT_REQUIRED',
                        'LOCAL_PROFILES_GRANT_CHANGED',
                        'BLOCKED_PROFILE_ROUTE',
                        'BLOCKED_PROFILE',
                        'BLOCKED_PROFILE_METHOD',
                        'LOCAL_PROFILES_INVALID_REQUEST',
                        'BLOCKED_SDK_FEATURE_UNAVAILABLE',
                        'BLOCKED_PARAMS',
                        'LOCAL_PROFILES_DESKTOP_REQUIRED',
                        'HISTORY_CHANGED_CONFLICT',
                    }:
                        _rollback_pre_rpc_submit()
                        raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                    # Bad preparation replies (including image.attach_bytes) are
                    # retryable only before the adapter begins prompt.submit.
                    if '_dispatch_state' in submit_kwargs and not dispatch_state['dispatched']:
                        _rollback_pre_rpc_submit()
                        raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                    receipt = unknown
                except Exception:
                    if '_dispatch_state' in submit_kwargs and not dispatch_state['dispatched']:
                        _rollback_pre_rpc_submit()
                        raise HTTPException(503, {'code': 'LOCAL_PROFILES_TRANSPORT_UNAVAILABLE'}) from None
                    receipt = unknown
                with store.transaction() as db:
                    db.execute(
                        'UPDATE addressed_text_intents_v1 SET result_json=?, updated_at=? WHERE device=? AND submission_id=? AND fingerprint=?',
                        (json.dumps(receipt), time.time(), device, body.submission_id, fingerprint),
                    )
                return JSONResponse(receipt, headers={'Cache-Control': 'no-store'})
        current, _ = authority_fence(request, device)
        current()
        # Preserve V1/V2 queued request identity when reply_to is absent.
        payload = body.model_dump(exclude={'reply_to'} if body.reply_to is None else set())
        payload_hash = digest(json.dumps({'session': identity, **payload}, sort_keys=True))
        # FIFO bounded single writer covers check/reservation/dispatch/result.
        async with writer:
            current()
            with store.lock:
                prior = store.db.execute('SELECT * FROM receipts WHERE profile=? AND id=?',
                    (store.profile, body.submission_id)).fetchone()
            if prior is not None:
                authorize_dispatch(request, device)
                if prior['digest'] != payload_hash or prior['device'] != device:
                    raise HTTPException(409, 'submission payload conflict')
                return json.loads(prior['result'])
            signal_scope = delivery.require_scope(request,device,identity)
            await session(identity,current)
            file_caps = await invoke('capabilities',guard=current) if body.attachments else {}
            current()
            if body.reply_to is not None:
                from .feature_contracts import canonical_reply
                snap = await invoke('snapshot', identity, guard=current)
                current()
                authorize_dispatch(request, device)
                try:
                    canonical_reply(snap, body.reply_to, body.text)
                except ValueError:
                    raise HTTPException(422, 'reply target must be a visible same-session message') from None
            staging.cleanup()
            with store.transaction() as db:
                authorize_dispatch(request, device)
                row = db.execute('SELECT * FROM receipts WHERE profile=? AND id=?',
                                 (store.profile, body.submission_id)).fetchone()
                if row:
                    if row['digest'] != payload_hash or row['device'] != device:
                        raise HTTPException(409, 'submission payload conflict')
                    return json.loads(row['result'])
                attachments = []
                for ref in body.attachments:
                    artifact = db.execute('SELECT * FROM artifacts WHERE id=? AND profile=? '
                                          'AND device=? AND session=?',
                                          (ref, store.profile, device, identity)).fetchone()
                    if not artifact:
                        raise HTTPException(404, 'attachment unavailable')
                    if artifact['mime'] == 'application/pdf':
                        if file_caps.get('document_admission') is not True:
                            raise HTTPException(409, {'code': 'DOCUMENT_ADMISSION_UNAVAILABLE',
                                'upstream_attempted': False, 'staging_is_not_admission': True})
                        from .documents import MAX_DOCUMENT_BYTES, document_params
                        checked, data = staging.read(ref, device)
                        cap = file_caps.get('max_document_bytes')
                        if type(cap) is not int or not 0 < len(data) <= min(cap, MAX_DOCUMENT_BYTES):
                            raise HTTPException(413, 'PDF exceeds canonical transfer limit')
                        private = dict(checked)
                        private.update(data=data, session_id=identity)
                        try:
                            document_params(private, identity)
                        except ValueError:
                            raise HTTPException(415, 'invalid PDF integrity or scope') from None
                        attachments.append(private)
                    elif file_caps.get('image_attachments'):
                        from .images import image_params
                        checked, data = staging.read(ref, device)
                        private = dict(checked)
                        private.update(data=data, session_id=identity)
                        try:
                            image_params(private, identity)
                        except ValueError:
                            raise HTTPException(415, 'Nieprawidłowy obraz lub przekroczony limit') from None
                        attachments.append(private)
                    else:
                        attachments.append({'artifact_id': ref, 'sha256': artifact['sha256'],
                                            'size': artifact['size']})
                if attachments and not (file_caps.get('attachments') or file_caps.get('files')):
                    raise HTTPException(409, 'canonical attachment transfer is unavailable')
                if attachments and len(attachments) != 1:
                    raise HTTPException(409, 'one attachment per submission is supported')
                unknown = {'submission_id': body.submission_id, 'status': 'unknown',
                           'admission_id': None, 'source': 'bridge'}
                if signal_scope is not None:
                    delivery.require_scope(request,device,identity)
                    delivery.qualify(signal_scope,body.submission_id,pending=True)
                    request.state.mobile_signal_submission = (signal_scope,body.submission_id)
                    unknown.update(signals_version=1,session_id=identity)
                pdf_refs = [ref for ref in attachments if ref.get('mime') == 'application/pdf']
                if pdf_refs:
                    unknown['expected_documents'] = [{'mime': 'application/pdf', 'filename': 'mobile.pdf',
                        'sha256': ref['sha256'], 'size': ref['size']} for ref in pdf_refs]
                original_binding = list(reference_binding()) if callable(getattr(backend, '_binding', None)) else None
                if original_binding is not None:
                    unknown['owner_binding'] = original_binding
                db.execute('INSERT INTO receipts VALUES(?,?,?,?,?,?)',
                           (store.profile, body.submission_id, device, identity,
                            payload_hash, json.dumps(unknown)))
                # Submitted/unknown materials may already belong to a running PC job.
                # They stay quota-bounded but are never blindly removed by staging TTL.
                db.executemany('UPDATE artifacts SET lifecycle=? WHERE id=? AND profile=?',
                    [('submitted', ref, store.profile) for ref in body.attachments])
            # A crash after reservation is unknown forever, never automatic redispatch.
            try:
                extra = {'reply_to': body.reply_to} if body.reply_to is not None else {}
                result = await invoke_caller_mutation('submit', request, device, current,
                    identity, body.submission_id, body.text, attachments, **extra)
                if (isinstance(result.get('admission_id'), str) and result['admission_id']
                        and result.get('submission_id') == body.submission_id
                        and result.get('status') in {'queued', 'started', 'unknown', 'terminal',
                                                     'accepted'}):
                    receipt = mobile_metadata(result, body.submission_id, identity)
                    if signal_scope is not None:
                        receipt['signals_version'] = 1
                    if original_binding is not None:
                        receipt['owner_binding'] = original_binding
                    if 'expected_documents' in unknown:
                        receipt['expected_documents'] = unknown['expected_documents']
                        if receipt.get('documents') != unknown['expected_documents']:
                            receipt['status'] = 'unknown'
                            receipt['native_status'] = 'unknown'
                else:
                    receipt = unknown
            except PermissionError:
                raise
            except Exception:
                receipt = unknown
            with store.transaction() as db:
                current()
                authorize_dispatch(request, device)
                db.execute('UPDATE receipts SET result=? WHERE profile=? AND id=?',
                           (json.dumps(receipt), store.profile, body.submission_id))
            delivery.finished(signal_scope,body.submission_id)
            return receipt

    @app.get(prefix + '/submissions/{identity}')
    async def receipt(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            with store.lock:
                exists = store.db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
                ).fetchone()
                row = (
                    store.db.execute(
                        'SELECT profile_ref, session_id, fingerprint, result_json '
                        'FROM addressed_text_intents_v1 WHERE device=? AND submission_id=?',
                        (device, identity),
                    ).fetchone()
                    if exists
                    else None
                )
            if row is None or row['profile_ref'] != ref:
                raise HTTPException(404, 'receipt unknown; do not replay with a new ID')
            cached = json.loads(row['result_json'])
            aid = cached.get('admission_id')
            if isinstance(aid, str) and aid and cached.get('status') != 'terminal':
                try:
                    refreshed = await backend.receipt_local_profile(
                        ref, cached.get('session_id') or row['session_id'], identity, aid, authorize=current
                    )
                except PermissionError:
                    raise
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                except Exception:
                    try:
                        current()
                    except lp.LocalProfilesError as exc:
                        raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                    return JSONResponse(cached, headers={'Cache-Control': 'no-store'})
                with store.transaction() as db:
                    cur_row = db.execute(
                        'SELECT result_json FROM addressed_text_intents_v1 '
                        'WHERE device=? AND submission_id=? AND fingerprint=?',
                        (device, identity, row['fingerprint']),
                    ).fetchone()
                    if cur_row is not None:
                        try:
                            cur_val = json.loads(cur_row['result_json'])
                        except Exception:
                            cur_val = None
                        if isinstance(cur_val, dict) and cur_val.get('status') == 'terminal' and refreshed.get('status') != 'terminal':
                            return JSONResponse(cur_val, headers={'Cache-Control': 'no-store'})
                    db.execute(
                        'UPDATE addressed_text_intents_v1 SET result_json=?, updated_at=? WHERE device=? AND submission_id=? AND fingerprint=?',
                        (json.dumps(refreshed), time.time(), device, identity, row['fingerprint']),
                    )
                if isinstance(refreshed, dict) and refreshed.get('status') == 'terminal':
                    active_subs = getattr(app.state, 'active_profile_submissions', None)
                    if isinstance(active_subs, dict):
                        active_subs.pop((ref, cached.get('session_id') or row['session_id'], identity), None)
                return JSONResponse(refreshed, headers={'Cache-Control': 'no-store'})
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            return JSONResponse(cached, headers={'Cache-Control': 'no-store'})
        signals = (request.headers.get('x-hermes-mobile-signals') == '1'
                   or request.headers.get('x-hermes-mobile-read-budget-ms') is not None)
        return await read_receipt(identity,request,device,signals=signals)

    async def read_receipt(identity, request, device, *, signals=False, target=None):
        current, _ = authority_fence(request,device)
        current()
        with store.lock:
            row = store.db.execute('SELECT * FROM receipts WHERE profile=? AND id=? '
                                   'AND device=?', (store.profile, identity, device)).fetchone()
        if not row:
            if signals:raise failure(404,'SIGNALS_REF_UNAVAILABLE')
            raise HTTPException(404, 'receipt unknown; do not replay with a new ID')
        cached = json.loads(row['result'])
        if cached.get('signals_version') == 1 and type(cached.get('signals_version')) is int:
            signals = True
        if signals:
            if type(cached.get('signals_version')) is not int or cached['signals_version'] != 1:
                raise failure(404,'SIGNALS_REF_UNAVAILABLE')
            if tuple(cached.get('owner_binding') or ()) != reference_binding():
                raise failure(409,'SIGNALS_OWNER_CHANGED')
            if target is not None and (target['session_id'] != row['session']
                    or target['admission_id'] != cached.get('admission_id')):
                raise failure(409,'SIGNALS_CORRELATION')
        refresh = getattr(backend, 'receipt', None)
        aid, sid = cached.get('admission_id'), row['session']
        if not callable(refresh) or not isinstance(aid, str) or not aid:
            return cached
        if cached.get('owner_binding') is None:
            return {**cached, 'reply': None, 'receipt_refresh_unknown': True,
                    'authority_verified': False}
        # Only this device/profile's reserved admission; never scan session history.
        reply = None
        unknown = False
        metadata = cached
        current, _ = authority_fence(request, device)
        try:
            if cached.get('owner_binding') is not None and tuple(cached['owner_binding']) != reference_binding():
                raise HTTPException(409, 'receipt owner changed')
            call = lambda: invoke_caller_mutation('receipt', request, device, current, sid, aid)
            try:
                fresh = await bounded(call,read_deadline(request,required=True),current) if signals else await call()
            finally:
                current()
            current()
            if (fresh.get('session_id') != sid or fresh.get('admission_id') != aid
                    or fresh.get('source') != 'canonical_prompt_receipt'
                    or fresh.get('status') not in {'queued', 'started', 'unknown', 'terminal'}):
                raise ValueError('uncorrelated receipt')
            for key in ('execution_generation', 'authority_epoch'):
                value = fresh.get(key)
                if value is not None and (type(value) is not int or value < 0):
                    raise ValueError('invalid receipt generation')
                if signals and (value is not None and value > 9007199254740991
                        or cached.get(key) is not None and cached[key] != value):
                    raise failure(409,'SIGNALS_CORRELATION')
            if signals and target is not None and fresh.get('execution_generation') != target['generation']:
                raise failure(409,'SIGNALS_CORRELATION')
            if 'expected_documents' in cached and fresh.get('documents') != cached['expected_documents']:
                raise ValueError('canonical PDF admission evidence mismatch')
            metadata = mobile_metadata(fresh, identity, sid)
            if signals:
                metadata['signals_version'] = 1
                if cached.get('native_status') == 'terminal' and fresh.get('status') != 'terminal':
                    metadata = dict(cached)
            if 'expected_documents' in cached:
                metadata['expected_documents'] = cached['expected_documents']
            if cached.get('owner_binding') is not None:
                if tuple(cached['owner_binding']) != reference_binding():
                    raise HTTPException(409, 'receipt owner changed')
                metadata['owner_binding'] = cached['owner_binding']
            text = fresh.get('final_response')
            if (not signals and fresh.get('status') == 'terminal' and fresh.get('outcome') == 'completed'
                    and isinstance(text, str) and text.strip()):
                reply = {'submission_id': identity, 'session_id': sid, 'admission_id': aid,
                         'final': True, 'text': text, 'source': 'canonical_prompt_receipt'}
        except PermissionError:
            authorize_dispatch(request, device)
            raise
        except HTTPException as error:
            current()
            if signals:
                if isinstance(error.detail,dict):raise
                raise failure(error.status_code, 'SIGNALS_SCOPE_CHANGED' if error.status_code == 403 else 'SIGNALS_UNAVAILABLE') from None
            if error.status_code != 503:
                raise
            unknown = True
        except Exception:
            current()
            if signals:raise failure(503,'SIGNALS_UNAVAILABLE') from None
            unknown = True
        current()
        with store.transaction() as db:
            # Exact original bearer is a lease, not a durable device identity.
            authorize_dispatch(request, device)
            if signals:
                latest = db.execute('SELECT result FROM receipts WHERE profile=? AND id=? AND device=?',
                    (store.profile,identity,device)).fetchone()
                latest = json.loads(latest['result'])
                if latest.get('native_status') == 'terminal':
                    if (metadata.get('native_status') == 'terminal'
                            and metadata.get('outcome') == latest.get('outcome')):
                        # A later exact receipt may add an upstream commit witness,
                        # but may never erase/replace a previously proved terminal.
                        for key in ('persisted_turn','execution_generation','authority_epoch'):
                            if latest.get(key) is None and metadata.get(key) is not None:
                                latest[key] = metadata[key]
                    metadata = latest
            db.execute('UPDATE receipts SET result=? WHERE profile=? AND id=? AND device=?',
                       (json.dumps(metadata), store.profile, identity, device))
        if signals:
            if metadata.get('native_status') == 'terminal':delivery.terminal(device,identity)
            return metadata
        result = {**metadata, 'reply': reply}
        if unknown:
            result['receipt_refresh_unknown'] = True
        return result

    @app.get(prefix + '/requests')
    async def requests(request: Request, session_id: str | None = None, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            if not session_id:
                raise HTTPException(422, 'session_id required for profile requests')
            current = request.state.local_profile_authorize
            try:
                current()
                state_data = await backend.state_local_profile(ref, session_id, authorize=current)
                current()
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            _remember_watched_profile_session(ref, session_id, device)
            from .notifications import dispatch_events, request_reference
            result = []
            push_events = []
            for pending in state_data.get('pending', []):
                if not isinstance(pending, dict) or pending.get('kind') not in {'approval', 'tool_approval', 'clarify'}:
                    continue
                pid = pending.get('prompt_id')
                egen = pending.get('execution_generation')
                nref = request_reference(f'profile:{ref}', session_id, pid, egen)
                ev_kind = 'clarify' if pending.get('kind') == 'clarify' else 'approval'
                p_lbl, c_title = (
                    backend.get_push_context(ref, session_id)
                    if hasattr(backend, 'get_push_context')
                    else (None, None)
                )
                remember_profile_push_ref(
                    nref,
                    ref,
                    session_id,
                    ev_kind,
                    prompt_id=pid,
                    device=device,
                    chat_title=c_title,
                    profile_label=p_lbl,
                )
                result.append({**pending, 'session_id': session_id, 'profile_ref': ref, 'notification_ref': nref})
                if hub and hub.configured and pending.get('kind') in {'approval', 'tool_approval', 'clarify'}:
                    push_events.append({
                        'session_id': f'{ref}:{session_id}',
                        'identity': f'{egen}:{pid}',
                        'event': ev_kind,
                        'request_ref': nref,
                        'target_device': device,
                    })
            if push_events and hub and hub.configured:
                with suppress(Exception):
                    await asyncio.to_thread(
                        dispatch_events,
                        store,
                        hub,
                        push_events,
                        require_local_profiles_pc=getattr(backend, 'local_profiles_pc', None),
                    )
            try:
                current()
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            body = {
                'requests': result,
                'execution_generation': state_data.get('execution_generation'),
                'execution_state': state_data.get('execution_state', 'unknown'),
                'profile_ref': ref,
                'coverage': 'explicit-target',
                'has_more': False,
            }
            if state_data.get('active_tool'):
                body['active_tool'] = state_data['active_tool']
            if state_data.get('stage'):
                body['stage'] = state_data['stage']
            if state_data.get('streaming_text'):
                body['streaming_text'] = state_data['streaming_text']
            return JSONResponse(body, headers={'Cache-Control': 'no-store'})
        current, recheck = authority_fence(request, device)
        exact_owner = callable(getattr(backend, 'exact_session_access', None))
        if callable(getattr(backend, 'capabilities', None)):
            caps = await invoke('capabilities', guard=current)
            current()
            if caps.get('configured') is not True or caps.get('connected') is not True:
                raise HTTPException(503, 'backend unavailable')
        if exact_owner:
            sessions = ([{'session_id': session_id}] if session_id is not None else
                        [{'session_id': sid} for sid in list(watched_sessions)])
        else:
            # Compatibility for the old bounded producer only; never scan native
            # paged inventory and resume all history to resolve one explicit tap.
            sessions = await invoke('list_sessions', guard=current)
            current()
            if session_id is not None:
                sessions = [row for row in sessions if row.get('session_id') == session_id]
                if not sessions:
                    raise HTTPException(404, 'session not available')
        result = []
        for item in sessions:
            identity = item['session_id']
            if exact_owner:
                await session(identity, current)
                snapshot = await invoke_caller_mutation('snapshot', request, device, current, identity)
                current()
                if snapshot.get('session_id') != identity:
                    raise HTTPException(409, 'request target changed')
                pending_items = snapshot.get('pending', [])
                await recheck(identity)
            else:
                pending_items = await invoke('pending', identity, guard=current)
                current()
            authorize_dispatch(request, device)
            watch(identity)
            binding = reference_binding()
            for pending in pending_items:
                from .notifications import request_reference
                if pending.get('kind') not in {'approval', 'clarify'}:
                    continue
                ref = request_reference(store.profile, identity, pending.get('prompt_id'),
                    pending.get('execution_generation'), binding=binding)
                store.push_reference(ref, identity, pending.get('execution_generation'),
                    prompt_id=pending.get('prompt_id'), binding=binding)
                result.append({**pending, 'session_id': identity,
                               'notification_ref': ref})
        if not exact_owner and sessions:
            # Legacy membership is only valid for its bounded inventory; pin it
            # again after pending reads, not merely before a permissive producer.
            rows = await invoke('list_sessions', guard=current)
            visible = {row.get('session_id') for row in rows}
            if any(item['session_id'] not in visible for item in sessions):
                raise HTTPException(404, 'session not available')
        authorize_dispatch(request, device)
        return {'requests': result, 'coverage': 'explicit-target' if session_id is not None else 'mobile-observed-targets',
                'has_more': session_id is None}

    @app.post(prefix + '/requests/{identity}/decisions')
    async def decide(identity: str, body: Decision, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            if body.choice not in ('once', 'deny'):
                raise HTTPException(403, 'desktop required')
            if not lp.valid_addressed_write_params(
                lp.DECIDE,
                {
                    'session_id': body.session_id,
                    'execution_generation': body.execution_generation,
                    'prompt_id': identity,
                    'choice': body.choice,
                },
            ):
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            async with _session_writer(ref, body.session_id):
                try:
                    current()
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                with store.transaction() as db:
                    _ensure_addressed_decisions_table(db)
                    found = db.execute(
                        'SELECT 1 FROM addressed_decisions_v1 WHERE profile_ref=? '
                        'AND session_id=? AND execution_generation=? AND prompt_id=?',
                        (ref, body.session_id, body.execution_generation, identity),
                    ).fetchone()
                    if found:
                        raise HTTPException(409, 'already attempted; refresh PC state')
                    db.execute(
                        'INSERT INTO addressed_decisions_v1 VALUES(?,?,?,?,?,?,?)',
                        (device, ref, body.session_id, body.execution_generation, identity, body.choice, '{}'),
                    )
                dispatch_state = {'dispatched': False}
                completed = False
                import inspect
                decide_kwargs: dict[str, object] = {'authorize': current}
                try:
                    if '_dispatch_state' in inspect.signature(backend.decide_local_profile).parameters:
                        decide_kwargs['_dispatch_state'] = dispatch_state
                except (TypeError, ValueError):
                    pass
                try:
                    try:
                        result = await backend.decide_local_profile(
                            ref, body.session_id, body.execution_generation, identity, body.choice, **decide_kwargs
                        )
                    except lp.LocalProfilesError as exc:
                        raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                    with store.transaction() as db:
                        db.execute(
                            'UPDATE addressed_decisions_v1 SET result_json=? WHERE profile_ref=? '
                            'AND session_id=? AND execution_generation=? AND prompt_id=?',
                            (json.dumps(result), ref, body.session_id, body.execution_generation, identity),
                        )
                    completed = True
                    return JSONResponse(result, headers={'Cache-Control': 'no-store'})
                finally:
                    if not completed and not dispatch_state['dispatched']:
                        with suppress(Exception), store.transaction() as db:
                            db.execute(
                                'DELETE FROM addressed_decisions_v1 WHERE profile_ref=? '
                                'AND session_id=? AND execution_generation=? AND prompt_id=?',
                                (ref, body.session_id, body.execution_generation, identity),
                            )
        fence, _ = authority_fence(request, device)
        await session(body.session_id, fence)
        async with writer:
            fence()
            pending = await invoke('pending', body.session_id, guard=fence)
            fence()
            current = next((p for p in pending if p.get('prompt_id') == identity
                            and p.get('execution_generation') == body.execution_generation), None)
            if not current:
                raise HTTPException(409, 'stale request')
            if (current.get('kind') not in ('approval', 'tool_approval')
                    or body.choice not in current.get('choices', [])):
                raise HTTPException(403, 'desktop required')
            with store.transaction() as db:
                authorize_dispatch(request, device)
                found = db.execute('SELECT 1 FROM decisions WHERE profile=? AND session=? '
                                   'AND generation=? AND prompt=?',
                                   (store.profile, body.session_id,
                                    body.execution_generation, identity)).fetchone()
                if found:
                    raise HTTPException(409, 'already attempted; refresh PC state')
                db.execute('INSERT INTO decisions VALUES(?,?,?,?)',
                           (store.profile, body.session_id, body.execution_generation, identity))
            result = await invoke_caller_mutation('decide', request, device, fence,
                body.session_id, body.execution_generation, identity, body.choice)
            fence()
            return result

    @app.post(prefix + '/requests/{identity}/clarify')
    async def clarify_request(identity: str, body: ClarifyAnswer, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        answer = body.answer.strip()
        if not answer:
            raise HTTPException(422, 'Wymagana niepusta odpowiedź clarify.')
        if not lp.valid_addressed_write_params(
            lp.CLARIFY,
            {
                'session_id': body.session_id,
                'execution_generation': body.execution_generation,
                'prompt_id': identity,
                'answer': answer,
            },
        ):
            raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with _session_writer(ref, body.session_id):
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            with store.transaction() as db:
                _ensure_addressed_decisions_table(db)
                found = db.execute(
                    'SELECT 1 FROM addressed_decisions_v1 WHERE profile_ref=? '
                    'AND session_id=? AND execution_generation=? AND prompt_id=?',
                    (ref, body.session_id, body.execution_generation, identity),
                ).fetchone()
                if found:
                    raise HTTPException(409, 'already attempted; refresh PC state')
                db.execute(
                    'INSERT INTO addressed_decisions_v1 VALUES(?,?,?,?,?,?,?)',
                    (device, ref, body.session_id, body.execution_generation, identity, 'clarify', '{}'),
                )
            dispatch_state = {'dispatched': False}
            completed = False
            import inspect
            clarify_kwargs: dict[str, object] = {'authorize': current}
            try:
                if '_dispatch_state' in inspect.signature(backend.clarify_local_profile).parameters:
                    clarify_kwargs['_dispatch_state'] = dispatch_state
            except (TypeError, ValueError):
                pass
            try:
                try:
                    result = await backend.clarify_local_profile(
                        ref, body.session_id, body.execution_generation, identity, answer, **clarify_kwargs,
                    )
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                with store.transaction() as db:
                    db.execute(
                        'UPDATE addressed_decisions_v1 SET result_json=? WHERE profile_ref=? '
                        'AND session_id=? AND execution_generation=? AND prompt_id=?',
                        (json.dumps(result), ref, body.session_id, body.execution_generation, identity),
                    )
                completed = True
                return JSONResponse(result, headers={'Cache-Control': 'no-store'})
            finally:
                if not completed and not dispatch_state['dispatched']:
                    with suppress(Exception), store.transaction() as db:
                        db.execute(
                            'DELETE FROM addressed_decisions_v1 WHERE profile_ref=? '
                            'AND session_id=? AND execution_generation=? AND prompt_id=?',
                            (ref, body.session_id, body.execution_generation, identity),
                        )

    @app.get(prefix + '/sessions/{identity}/controls')
    async def get_profile_session_controls(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        if (
            set(request.query_params) - {'refresh'}
            or len(request.query_params.getlist('refresh')) > 1
        ):
            raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
        raw_refresh = request.query_params.get('refresh')
        force_refresh = False
        if raw_refresh is not None:
            norm = raw_refresh.strip().lower()
            if norm not in ('0', '1', 'false', 'true'):
                raise HTTPException(422, {'code': 'LOCAL_PROFILES_INVALID_REQUEST'})
            force_refresh = norm in ('1', 'true')
        if force_refresh:
            _check_sliding_rate(controls_refresh_rate, device, 10, {'code': 'CONTROLS_RATE_LIMITED'})
        current = request.state.local_profile_authorize
        try:
            current()
            extra = {'force_refresh': True} if force_refresh else {}
            result = await backend.controls_local_profile(ref, identity, authorize=current, **extra)
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/sessions/{identity}/controls')
    async def update_profile_session_controls(
        identity: str,
        body: SessionControlsUpdate,
        request: Request,
        device=Depends(auth),
    ):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        _check_sliding_rate(controls_rate, device, 30, {'code': 'CONTROLS_RATE_LIMITED'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with writer:
            try:
                current()
                vis_kwargs = (
                    {
                        'visibility_action': body.visibility_action,
                        'visibility_provider': body.visibility_provider,
                        'visibility_model': body.visibility_model,
                    }
                    if body.visibility_action is not None
                    else {}
                )
                result = await backend.update_controls_local_profile(
                    ref,
                    identity,
                    model=body.model,
                    provider=body.provider,
                    reasoning_effort=body.reasoning_effort,
                    confirm=body.confirm,
                    authorize=current,
                    **vis_kwargs,
                )
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/sessions/{identity}/steer')
    async def steer_profile_session(
        identity: str,
        body: SessionSteerBody,
        request: Request,
        device=Depends(auth),
    ):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        _check_sliding_rate(controls_rate, device, 30, {'code': 'STEER_RATE_LIMITED'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with writer:
            try:
                current()
                result = await backend.steer_local_profile(
                    ref,
                    identity,
                    body.text,
                    body.execution_generation,
                    authorize=current,
                )
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/sessions/{identity}/compact')
    @app.post(prefix + '/sessions/{identity}/compress')
    async def compact_profile_session(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        _check_sliding_rate(compress_rate, device, 6, {'code': 'COMPRESS_RATE_LIMITED'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with _session_writer(ref, identity):
            try:
                current()
                result = await backend.compact_local_profile(ref, identity, authorize=current)
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/sessions/{identity}/mutate')
    async def mutate_profile_session(identity: str, body: SafeProfileMutate, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        if body.operation in ('archive', 'delete'):
            raise HTTPException(403, {'code': 'MOBILE_DESTRUCTIVE_FORBIDDEN',
                                      'message': 'Akcje Archiwizuj i Usuń są niedostępne na telefonie.'})
        if body.operation not in ('rename', 'sidebar'):
            raise HTTPException(403, {'code': 'BLOCKED_PROFILE_METHOD'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with _session_writer(ref, identity):
            try:
                current()
                result = await backend.mutate_local_profile(
                    ref,
                    identity,
                    body.operation,
                    title=body.title.strip() if isinstance(body.title, str) else None,
                    pinned=body.pinned,
                    authorize=current,
                )
            except PermissionError:
                raise
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            if body.operation == 'sidebar' and type(body.pinned) is bool:
                pin_ids = [identity]
                inner = result.get('result') if isinstance(result, dict) else None
                resolved_sid = inner.get('session_id') if isinstance(inner, dict) else None
                if isinstance(resolved_sid, str) and resolved_sid and resolved_sid != identity:
                    pin_ids.append(resolved_sid)
                _record_addressed_pin(ref, pin_ids, body.pinned)
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/sessions/{identity}/interrupt')
    async def interrupt(identity: str, body: Generation, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            async with _session_writer(ref, identity):
                try:
                    current()
                    result = await backend.interrupt_local_profile(
                        ref, identity, body.execution_generation, authorize=current
                    )
                except PermissionError:
                    raise
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                return JSONResponse(result, headers={'Cache-Control': 'no-store'})
        current, _ = authority_fence(request, device)
        await session(identity, current)
        async with writer:
            current()
            snap = await invoke('snapshot', identity, guard=current)
            current()
            if snap.get('execution_generation') != body.execution_generation:
                raise HTTPException(409, 'stale generation')
            with store.transaction():
                authorize_dispatch(request, device)
            result = await invoke_caller_mutation('interrupt', request, device, current,
                identity, body.execution_generation)
            current()
            return result

    @app.post(prefix + '/uploads')
    async def upload(request: Request, device=Depends(auth)):
        _check_sliding_rate(upload_rate, device, 30, {'code': 'UPLOAD_RATE_LIMITED'})
        from .uploads import read_upload, read_upload_with_filename
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            session_id, content_type, data, raw_filename = await read_upload_with_filename(request)
            from .attachments import validate_attachment_bytes
            try:
                mime, safe_name, _ = validate_attachment_bytes(content_type, data, raw_filename)
            except ValueError as exc:
                err_code = str(exc)
                if err_code == 'ZIP_ARCHIVE_LIMIT_EXCEEDED':
                    raise HTTPException(
                        413,
                        {
                            'code': 'ZIP_ARCHIVE_LIMIT_EXCEEDED',
                            'message': 'archive exceeds central-directory limits (max 2000 entries or 100 MiB uncompressed)',
                        },
                    ) from None
                if err_code == 'UNSAFE_ZIP_MEMBER':
                    raise HTTPException(
                        422,
                        {
                            'code': 'UNSAFE_ZIP_MEMBER',
                            'message': 'archive contains an unsafe member path',
                        },
                    ) from None
                if err_code in ('FILE_TOO_LARGE', 'IMAGE_DIMENSIONS_EXCEEDED'):
                    raise HTTPException(413, 'file exceeds transfer or dimension limit') from None
                raise HTTPException(415, 'unsupported or mismatched file type') from None
            if mime in ('image/png', 'image/jpeg') and getattr(backend, '_allow_images', True) is False:
                raise HTTPException(503, {'code': 'BLOCKED_SDK_FEATURE_UNAVAILABLE'})
            async with writer:
                try:
                    current()
                except lp.LocalProfilesError as exc:
                    raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
                result = staging.put(device, session_id, mime, data, lambda: authorize_dispatch(request, device))
                try:
                    with store.transaction() as db:
                        _ensure_addressed_uploads_schema(db)
                        db.execute(
                            'INSERT OR REPLACE INTO addressed_uploads_v1 VALUES(?,?,?,?,?,?,?)',
                            (result['artifact_id'], device, ref, session_id, mime, result['sha256'], safe_name),
                        )
                except BaseException:
                    with suppress(Exception):
                        staging.delete(result['artifact_id'], device, lambda: None)
                    raise
            return JSONResponse(
                {**result, 'session_id': session_id, 'profile_ref': ref, 'filename': safe_name, 'admitted': False},
                headers={'Cache-Control': 'no-store'},
            )
        current, _ = authority_fence(request, device)
        session_id, content_type, data = await read_upload(request)
        current()
        await session(session_id, current)
        mime = ('application/pdf' if data.startswith(b'%PDF-') else
                'image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else
                'image/jpeg' if data.startswith(b'\xff\xd8\xff') else None)
        if not mime or content_type != mime:
            raise HTTPException(415, 'unsupported or mismatched file type')
        if mime in ('image/png', 'image/jpeg'):
            from .reply_media import validate_image_dimensions
            if not validate_image_dimensions(data, mime):
                raise HTTPException(413, 'file exceeds transfer or dimension limit')
        file_caps = await invoke('capabilities', guard=current) if mime == 'application/pdf' else {}
        current()
        if mime == 'application/pdf' and file_caps.get('document_admission') is True:
            from .documents import MAX_DOCUMENT_BYTES
            cap = file_caps.get('max_document_bytes')
            if type(cap) is not int or not 0 < len(data) <= min(cap, MAX_DOCUMENT_BYTES):
                raise HTTPException(413, 'PDF exceeds canonical transfer limit')
        async with writer:
            current()
            result = staging.put(device, session_id, mime, data,
                                 lambda: authorize_dispatch(request, device))
        return {**result, 'session_id': session_id, 'admitted': False,
                'document_admission_available': file_caps.get('document_admission') is True if mime == 'application/pdf' else None}

    @app.get(prefix + '/artifacts/{identity}')
    async def artifact(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
            with store.lock:
                exists = store.db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_uploads_v1'"
                ).fetchone()
                u_row = (
                    store.db.execute(
                        'SELECT profile_ref, session_id, mime, sha256 FROM addressed_uploads_v1 '
                        'WHERE artifact_id=? AND device=?',
                        (identity, device),
                    ).fetchone()
                    if exists
                    else None
                )
            if u_row is None or u_row['profile_ref'] != ref:
                raise HTTPException(404, 'artifact not found for this profile')
            _, data = staging.read(identity, device)
            from .attachments import _MIME_DEFAULT_EXT
            extension = _MIME_DEFAULT_EXT.get(u_row['mime'], '.bin')
            from .artifact_http import artifact_response
            return artifact_response(request, data, mime=u_row['mime'], sha256=u_row['sha256'],
                filename='artifact' + extension, session_id=u_row['session_id'], artifact_id=identity)
        if identity.startswith('exp_'):
            current, recheck = authority_fence(request, device)
            ref, data = await published_call('read', identity, device)
            current()
            await recheck(ref.get('session_id'))
            mime = ref.get('mime')
            if mime not in PUBLISHED_MIME_EXT:
                raise HTTPException(415, 'unsupported published file type')
            if (ref.get('artifact_id') != identity or not isinstance(data, bytes) or
                    type(ref.get('size')) is not int or not 0 < len(data) <= 10 * 1024 * 1024 or
                    len(data) != ref['size'] or hashlib.sha256(data).hexdigest() != ref.get('sha256')):
                raise HTTPException(409, 'published file integrity failure')
            name = ref.get('display_name', '')
            if (not isinstance(name, str) or not 0 < len(name) <= 120 or not name.isascii() or
                    any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _.-' for c in name)):
                name = 'artifact' + PUBLISHED_MIME_EXT[mime]
            authorize_dispatch(request, device)
            from .artifact_http import artifact_response
            return artifact_response(request, data, mime=mime, sha256=ref['sha256'],
                filename=name, session_id=ref['session_id'], artifact_id=identity)
        row, data = staging.read(identity, device)
        current, recheck = authority_fence(request, device)
        await recheck(row['session'])
        current()
        authorize_dispatch(request, device)
        extension = {'application/pdf': '.pdf', 'image/png': '.png', 'image/jpeg': '.jpg'}[row['mime']]
        from .artifact_http import artifact_response
        return artifact_response(request, data, mime=row['mime'], sha256=row['sha256'],
            filename='artifact' + extension, session_id=row['session'], artifact_id=identity)

    @app.delete(prefix + '/artifacts/{identity}')
    async def delete_artifact(identity: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is not None:
            current = request.state.local_profile_authorize
            try:
                current()
            except lp.LocalProfilesError as exc:
                raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        async with writer:
            if ref is not None:
                with store.lock:
                    exists = store.db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_uploads_v1'"
                    ).fetchone()
                    u_row = (
                        store.db.execute(
                            'SELECT profile_ref FROM addressed_uploads_v1 WHERE artifact_id=? AND device=?',
                            (identity, device),
                        ).fetchone()
                        if exists
                        else None
                    )
                if u_row is None or u_row['profile_ref'] != ref:
                    raise HTTPException(404, 'artifact not found')
            res = staging.delete(identity, device, lambda: authorize_dispatch(request, device))
            with store.transaction() as db:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_uploads_v1'"
                ).fetchone()
                if exists:
                    db.execute('DELETE FROM addressed_uploads_v1 WHERE artifact_id=?', (identity,))
            return res

    exported_media_dir = Path(staging.root).parent / 'exported-media'
    reply_media = ReplyMediaRegistry(allowed_roots=default_allowed_roots([exported_media_dir]))
    app.state.reply_media = reply_media
    if hasattr(backend, 'on_profile_workspace_roots_discovered'):
        backend.on_profile_workspace_roots_discovered = reply_media.set_profile_workspace_roots
        ws_fn = getattr(backend, 'discovered_profile_workspace_roots', None)
        if callable(ws_fn):
            for pref, ws_roots in ws_fn().items():
                reply_media.set_profile_workspace_roots(pref, ws_roots)
    if hasattr(backend, 'on_profile_workspace_roots_synced'):
        backend.on_profile_workspace_roots_synced = reply_media.sync_profile_workspace_roots
    if hasattr(backend, 'on_profile_media_roots_synced'):
        backend.on_profile_media_roots_synced = reply_media.sync_profile_media_roots
        pm_fn = getattr(backend, 'discovered_profile_media_roots', None)
        if callable(pm_fn):
            reply_media.sync_profile_media_roots(pm_fn())
    push_test_rate: dict[str, list[float]] = {}

    @app.get(prefix + '/projects')
    async def get_profile_projects(request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        current = request.state.local_profile_authorize
        try:
            current()
            if callable(getattr(backend, 'list_projects_local_profile', None)):
                result = await backend.list_projects_local_profile(ref, authorize=current)
            else:
                result = {'profile_ref': ref, 'projects': []}
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get(prefix + '/skills')
    async def get_profile_skills(request: Request, session_id: str | None = None, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(409, {'code': 'BLOCKED_PROFILE_METHOD'})
        current = request.state.local_profile_authorize
        try:
            current()
            if hasattr(backend, 'skills_local_profile'):
                result = await backend.skills_local_profile(ref, session_id=session_id, authorize=current)
            else:
                result = {'profile_ref': ref, 'skills': [], 'count': 0}
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get(prefix + '/reply-media/{media_id}')
    async def get_reply_media(media_id: str, request: Request, device=Depends(auth)):
        ref = getattr(request.state, 'local_profile_ref', None)
        if ref is None:
            raise HTTPException(403, {'code': 'BLOCKED_PROFILE_ROUTE'})
        current = request.state.local_profile_authorize
        try:
            current()
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        try:
            entry, data = await asyncio.to_thread(
                reply_media.read, media_id, profile_ref=ref, device_id=device,
            )
        except ReplyMediaError as exc:
            raise HTTPException(exc.status_code, {'code': exc.code}) from None
        except (KeyError, OSError):
            raise HTTPException(404, {'code': 'MEDIA_NOT_FOUND'}) from None
        try:
            current()
        except PermissionError:
            raise
        except lp.LocalProfilesError as exc:
            raise HTTPException(lp.ERROR_STATUS[exc.code], {'code': exc.code}) from None
        from .artifact_http import artifact_response
        return artifact_response(
            request, data, mime=entry['mime'], sha256=entry['sha256'],
            filename=entry['filename'], session_id=entry['session_id'], artifact_id=media_id,
        )

    @app.put(prefix + '/push-token')
    async def push_token(body: PushToken, request: Request, device=Depends(auth)):
        # Legacy compatibility no-op: notifications now travel over the direct
        # Tailscale WebSocket, so no third-party token is ever stored.
        authorize_dispatch(request, device)
        return {'registered': True, 'push_configured': bool(hub and hub.configured),
                'transport': 'direct_ws', 'delivered': False}

    @app.get(prefix + '/push/preferences')
    async def push_preferences_get(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        return JSONResponse(store.get_push_preferences(device), headers={'Cache-Control': 'no-store'})

    @app.put(prefix + '/push/preferences')
    async def push_preferences_put(body: PushPreferencesUpdate, request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        try:
            saved = store.set_push_preferences(
                device, enabled=body.enabled, scope=body.scope,
                allowed_profiles=body.allowed_profiles, allowed_projects=body.allowed_projects)
        except ValueError:
            raise HTTPException(400, {'code': 'INVALID_PUSH_PREFERENCES'}) from None
        return JSONResponse(saved, headers={'Cache-Control': 'no-store'})

    @app.post(prefix + '/push-test')
    async def push_test(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        now = time.monotonic()
        if len(push_test_rate) > 256:
            stale = [k for k, vals in push_test_rate.items() if not any(now - t < 60 for t in vals)]
            for k in stale:
                push_test_rate.pop(k, None)
            while len(push_test_rate) >= 256:
                push_test_rate.pop(next(iter(push_test_rate)), None)
        recent = [t for t in push_test_rate.get(device, []) if now - t < 60]
        if len(recent) >= 5:
            raise HTTPException(429, {'code': 'PUSH_TEST_RATE_LIMITED'}, headers={'Retry-After': '60'})
        push_test_rate[device] = recent + [now]
        if not (hub and hub.configured):
            raise HTTPException(409, {'code': 'PUSH_NOT_CONFIGURED'})
        try:
            res = await asyncio.to_thread(hub.publish, device, 'test', None, kind='test')
        except Exception:
            raise HTTPException(502, {'code': 'PUSH_SEND_FAILED'}) from None
        return {'sent': True, 'transport': 'direct_ws',
                'delivered_live': bool(res.get('delivered_live', False))}

    @app.websocket(prefix + '/notifications/stream')
    async def notifications_stream(websocket: WebSocket):
        if websocket.url.scheme != 'wss' and not (
            allow_loopback_http and (websocket.url.hostname or '') in ('127.0.0.1', 'localhost', '::1')
        ):
            await websocket.close(code=4403)
            return
        headers = websocket.scope.get('headers') or ()
        if lp.HEADER in websocket.headers or any(k.lower() == b'origin' for k, _ in headers):
            await websocket.close(code=4403)
            return
        value = websocket.headers.get('authorization', '')
        raw_since = websocket.query_params.get('since', '0')
        try:
            if not value.startswith('Bearer '):
                raise PermissionError('unauthorized')
            token = value[7:]
            device, _token_scope = store.authenticate_stream(token)
        except PermissionError:
            await websocket.close(code=4401)
            return
        if re.fullmatch(r'[0-9]{1,16}', raw_since) is None or int(raw_since) > 10**15:
            await websocket.close(code=4400)
            return
        if not (hub and hub.configured):
            await websocket.accept()
            await websocket.close(code=4410)
            return
        await websocket.accept()
        backlog, queue, unsubscribe = hub.subscribe(device, since=int(raw_since), include_grant_rev=True)
        receiver = getter = None
        code = 1000

        def _grant_allows(grant_rev) -> bool:
            if grant_rev is None:
                return True
            lp_pc = getattr(backend, 'local_profiles_pc', None)
            if not lp_pc:
                return False
            return store.local_profiles_revision(device, lp_pc) == grant_rev

        try:
            backlog_revoked = False
            for item in backlog:
                try:
                    store.authenticate_stream(token)
                except PermissionError:
                    code = 4401
                    backlog_revoked = True
                    break
                payload, grant_rev = item if isinstance(item, tuple) else (item, None)
                if not _grant_allows(grant_rev):
                    continue
                async with asyncio.timeout(10.0):
                    await websocket.send_text(json.dumps(payload, separators=(',', ':')))
            if backlog_revoked:
                return
            receiver = asyncio.create_task(websocket.receive())
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({receiver, getter}, timeout=25.0,
                                             return_when=asyncio.FIRST_COMPLETED)
                try:
                    store.authenticate_stream(token)
                except PermissionError:
                    code = 4401
                    break
                if receiver in done:
                    message = receiver.result()
                    if message.get('type') == 'websocket.disconnect':
                        break
                    receiver = asyncio.create_task(websocket.receive())  # ignore client chatter
                if getter in done:
                    item = getter.result()
                    getter = None
                    if item is None:
                        code = 4409
                        break
                    if isinstance(item, tuple) and len(item) == 2 and item[0] == '__close__':
                        code = int(item[1])
                        break
                    payload, grant_rev = item if isinstance(item, tuple) else (item, None)
                    if _grant_allows(grant_rev):
                        async with asyncio.timeout(10.0):
                            await websocket.send_text(json.dumps(payload, separators=(',', ':')))
                elif not done:
                    getter.cancel()
                    with suppress(asyncio.CancelledError):
                        await getter
                    getter = None
                    async with asyncio.timeout(10.0):
                        await websocket.send_text('{"type":"ping"}')
                else:
                    getter.cancel()
                    with suppress(asyncio.CancelledError):
                        await getter
                    getter = None
        except Exception:  # disconnects and send failures end the stream quietly
            code = 1011 if code == 1000 else code
        finally:
            unsubscribe()
            for task in (receiver, getter):
                if task is not None:
                    task.cancel()
                    with suppress(BaseException):
                        await task
            with suppress(Exception):
                await websocket.close(code=code)

    app_updates = AppUpdateStore(
        Path(ota_dir) if ota_dir is not None else Path(__file__).resolve().parents[3] / '.private' / 'ota'
    )
    app.state.app_updates = app_updates

    @app.get(prefix + '/app-update/latest')
    async def app_update_latest(request: Request, device=Depends(auth)):
        authorize_dispatch(request, device)
        meta = await asyncio.to_thread(app_updates.latest)
        return JSONResponse(meta, headers={'Cache-Control': 'no-store'})

    @app.get(prefix + '/app-update/apk')
    async def app_update_apk(request: Request, sha256: str | None = Query(default=None), device=Depends(auth)):
        authorize_dispatch(request, device)
        _check_sliding_rate(ota_apk_rate, device, 10, {'code': 'OTA_RATE_LIMITED'})
        try:
            meta, data = await asyncio.to_thread(app_updates.read_apk, sha256)
        except FileNotFoundError:
            raise HTTPException(404, {'code': 'UPDATE_NOT_AVAILABLE'}) from None
        except ValueError as exc:
            if str(exc) == 'VERSION_MISMATCH':
                raise HTTPException(409, {'code': 'UPDATE_VERSION_CHANGED'}) from None
            raise HTTPException(409, {'code': 'UPDATE_INTEGRITY_FAILED'}) from None
        except OSError:
            raise HTTPException(409, {'code': 'UPDATE_INTEGRITY_FAILED'}) from None
        from .artifact_http import artifact_response
        return artifact_response(
            request,
            data,
            mime='application/vnd.android.package-archive',
            sha256=meta['apk_sha256'],
            filename=meta['apk_filename'],
            session_id='app-update',
            artifact_id=meta['apk_sha256'][:16],
        )

    @app.get(prefix + '/bootstrap-apk')
    async def bootstrap_apk(request: Request, t: str = Query(..., min_length=20, max_length=128)):
        ok, bound_sha256 = store.consume_apk_bootstrap_token(t)
        if not ok:
            raise HTTPException(403, {'code': 'APK_BOOTSTRAP_INVALID'})
        try:
            meta, data = await asyncio.to_thread(app_updates.read_apk, bound_sha256)
        except FileNotFoundError:
            raise HTTPException(404, {'code': 'UPDATE_NOT_AVAILABLE'}) from None
        except (ValueError, OSError):
            raise HTTPException(409, {'code': 'UPDATE_INTEGRITY_FAILED'}) from None
        from .artifact_http import artifact_response
        return artifact_response(
            request,
            data,
            mime='application/vnd.android.package-archive',
            sha256=meta['apk_sha256'],
            filename=meta['apk_filename'],
            session_id='app-update',
            artifact_id=meta['apk_sha256'][:16],
        )

    @app.websocket(prefix + '/live')
    async def live_stream(websocket: WebSocket):
        if websocket.url.scheme != 'wss' and not (
            allow_loopback_http and (websocket.url.hostname or '') in ('127.0.0.1', 'localhost', '::1')
        ):
            await websocket.close(code=4403)
            return
        headers = websocket.scope.get('headers') or ()
        if lp.HEADER in websocket.headers or any(k.lower() == b'origin' for k, _ in headers):
            await websocket.close(code=4403)
            return
        value = websocket.headers.get('authorization', '')
        if not value.startswith('Bearer '):
            await websocket.close(code=4401)
            return
        token = value[7:]
        if token.startswith('wk1_'):
            await websocket.close(code=4403)
            return
        try:
            device = store.authenticate(token)
        except PermissionError:
            await websocket.close(code=4401)
            return
        lp_pc = getattr(backend, 'local_profiles_pc', None)
        grant_rev = store.local_profiles_revision(device, lp_pc) if lp_pc else None
        if grant_rev is None or getattr(backend, 'local_profiles_available', None) is not True:
            await websocket.close(code=4403)
            return
        await websocket.accept()
        queue, set_target, unsubscribe = live_hub.subscribe(device)
        receiver = getter = None
        code = 1000
        last_auth_check_mono = time.monotonic()
        try:
            receiver = asyncio.create_task(websocket.receive())
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {receiver, getter}, timeout=25.0, return_when=asyncio.FIRST_COMPLETED,
                )
                now_mono = time.monotonic()
                # Check SQLite auth at least every 1.0s (and on every client control frame or timeout);
                # immediate lock/logout/revoke already injects ('__close__', 4401) synchronously.
                if (receiver in done) or (not done) or (now_mono - last_auth_check_mono >= 1.0):
                    try:
                        if store.authenticate(token) != device:
                            code = 4401
                            break
                    except PermissionError:
                        code = 4401
                        break
                    if store.local_profiles_revision(device, lp_pc) != grant_rev:
                        code = 4403
                        break
                    last_auth_check_mono = now_mono
                if receiver in done:
                    message = receiver.result()
                    if message.get('type') == 'websocket.disconnect':
                        break
                    raw_txt = message.get('text')
                    if isinstance(raw_txt, str) and len(raw_txt) <= 2048:
                        with suppress(ValueError, TypeError):
                            ctrl = json.loads(raw_txt)
                            if isinstance(ctrl, dict):
                                ctype = ctrl.get('type')
                                if ctype in ('subscribe', 'resync'):
                                    p_ref = ctrl.get('profile_ref')
                                    s_id = ctrl.get('session_id')
                                    if isinstance(p_ref, str) and lp.valid_ref(p_ref) and lp.literal(s_id):
                                        if ctype == 'subscribe':
                                            set_target(p_ref, s_id)
                                        snap_fn = getattr(backend, 'get_live_session_snapshot', None)
                                        if callable(snap_fn):
                                            for snap_ev in snap_fn(p_ref, s_id):
                                                async with asyncio.timeout(10.0):
                                                    await websocket.send_text(
                                                        json.dumps(snap_ev, separators=(',', ':'), ensure_ascii=False)
                                                    )
                                elif ctype == 'unsubscribe':
                                    set_target(None, None)
                                elif ctype == 'ping':
                                    async with asyncio.timeout(10.0):
                                        await websocket.send_text('{"type":"pong"}')
                    receiver = asyncio.create_task(websocket.receive())
                if getter in done:
                    item = getter.result()
                    getter = None
                    if isinstance(item, tuple) and len(item) == 2 and item[0] == '__close__':
                        code = int(item[1])
                        break
                    if isinstance(item, dict):
                        async with asyncio.timeout(10.0):
                            await websocket.send_text(json.dumps(item, separators=(',', ':'), ensure_ascii=False))
                elif not done:
                    getter.cancel()
                    with suppress(asyncio.CancelledError):
                        await getter
                    getter = None
                    async with asyncio.timeout(10.0):
                        await websocket.send_text('{"type":"ping"}')
                else:
                    getter.cancel()
                    with suppress(asyncio.CancelledError):
                        await getter
                    getter = None
        except Exception:
            code = 1011 if code == 1000 else code
        finally:
            unsubscribe()
            for task in (receiver, getter):
                if task is not None:
                    task.cancel()
                    with suppress(BaseException):
                        await task
            with suppress(Exception):
                await websocket.close(code=code)

    wake_active_rate: dict[str, list[float]] = {}

    @app.get(prefix + '/wake-active-sessions')
    async def wake_active_sessions(request: Request):
        clen = request.headers.get('content-length')
        if (
            request.headers.get('transfer-encoding')
            or (clen and clen.strip() not in ('0', ''))
            or bool(getattr(request, '_body', b''))
        ):
            raise HTTPException(400, {'code': 'WAKE_ACTIVE_BODY_FORBIDDEN'})
        wake_tok = getattr(request.state, 'wake_preview_token', None)
        device = getattr(request.state, 'wake_preview_device', None)
        if device is None:
            device = await auth(request)
            authorize_dispatch(request, device)
        else:
            try:
                if not wake_tok or store.authenticate_wake(wake_tok) != device:
                    raise HTTPException(401, 'unauthorized')
            except PermissionError:
                raise HTTPException(401, 'unauthorized') from None
        _check_sliding_rate(wake_active_rate, device, 120, {'code': 'WAKE_ACTIVE_RATE_LIMITED'})
        if not getattr(backend, 'local_profiles_available', False):
            return JSONResponse({'sessions': []}, headers={'Cache-Control': 'no-store'})
        cur_rev = store.local_profiles_revision(device, backend.local_profiles_pc)
        if cur_rev is None:
            raise HTTPException(403, {'code': 'LOCAL_PROFILES_GRANT_REQUIRED'})
        sessions_list = _filter_non_sealed_active_sessions(device)
        return JSONResponse({'sessions': sessions_list}, headers={'Cache-Control': 'no-store'})

    wake_preview_rate: dict[str, list[float]] = {}

    @app.get(prefix + '/wake-preview/{reference}')
    async def wake_preview_ref(reference: str, request: Request):
        clen = request.headers.get('content-length')
        if (
            request.headers.get('transfer-encoding')
            or (clen and clen.strip() not in ('0', ''))
            or bool(getattr(request, '_body', b''))
        ):
            raise HTTPException(400, {'code': 'WAKE_PREVIEW_BODY_FORBIDDEN'})
        wake_tok = getattr(request.state, 'wake_preview_token', None)
        device = getattr(request.state, 'wake_preview_device', None)
        if device is None:
            device = await auth(request)
            authorize_dispatch(request, device)
        else:
            try:
                if not wake_tok or store.authenticate_wake(wake_tok) != device:
                    raise HTTPException(401, 'unauthorized')
            except PermissionError:
                raise HTTPException(401, 'unauthorized') from None
        _check_sliding_rate(wake_preview_rate, device, 60, {'code': 'WAKE_PREVIEW_RATE_LIMITED'})
        if not re.fullmatch(r'[0-9a-f]{64}', reference):
            raise HTTPException(422, {'code': 'PUSH_REF_INVALID'})
        if not getattr(backend, 'local_profiles_available', False):
            raise HTTPException(403, {'code': 'LOCAL_PROFILES_GRANT_REQUIRED'})
        cur_rev = store.local_profiles_revision(device, backend.local_profiles_pc)
        if cur_rev is None:
            raise HTTPException(403, {'code': 'LOCAL_PROFILES_GRANT_REQUIRED'})
        with profile_push_refs_lock:
            entry = profile_push_refs.get((reference, device))
            if entry is None:
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if entry.get('device') is not None and entry['device'] != device:
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if entry.get('grant_rev') is None or entry['grant_rev'] != cur_rev:
                profile_push_refs.pop((reference, device), None)
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if time.time() - entry['created_at'] > 3600:
                profile_push_refs.pop((reference, entry.get('device')), None)
                raise HTTPException(410, {'code': 'PUSH_REF_EXPIRED'})
            entry = dict(entry)
        p_lbl = entry.get('profile_label')
        c_title = entry.get('chat_title')
        is_sealed = entry['profile_ref'] in store.get_sealed_profiles(device)
        if is_sealed:
            if not p_lbl and hasattr(backend, 'get_push_context'):
                ctx_lbl, _ctx_title = backend.get_push_context(entry['profile_ref'], entry['session_id'])
                p_lbl = p_lbl or ctx_lbl
            # Sealed profile redaction: expose ONLY profile_label (never chat_title, session_id, or profile_ref).
            sealed_body: dict[str, object] = {'sealed': True}
            if isinstance(p_lbl, str) and p_lbl.strip():
                sealed_body['profile_label'] = p_lbl.strip()[:40]
            return JSONResponse(sealed_body, headers={'Cache-Control': 'no-store'})
        if (not p_lbl or not c_title) and hasattr(backend, 'get_push_context'):
            ctx_lbl, ctx_title = backend.get_push_context(entry['profile_ref'], entry['session_id'])
            p_lbl = p_lbl or ctx_lbl
            c_title = c_title or ctx_title
        body = {
            'sealed': False,
            'profile_ref': entry['profile_ref'],
            'session_id': entry['session_id'],
        }
        if isinstance(p_lbl, str) and p_lbl.strip():
            body['profile_label'] = p_lbl.strip()[:40]
        if isinstance(c_title, str) and c_title.strip():
            body['chat_title'] = c_title.strip()[:80]
        return JSONResponse(body, headers={'Cache-Control': 'no-store'})

    delivery = MobileDelivery(store,backend,initialize_authority,authority_fence,invoke_caller_mutation)
    app.state.mobile_delivery = delivery
    @app.get(prefix + '/profile-push-ref/{reference}')
    async def resolve_profile_push_ref(reference: str, device=Depends(auth)):
        if not re.fullmatch(r'[0-9a-f]{64}', reference):
            raise HTTPException(422, {'code': 'PUSH_REF_INVALID'})
        if not getattr(backend, 'local_profiles_available', False):
            raise HTTPException(403, {'code': 'LOCAL_PROFILES_GRANT_REQUIRED'})
        cur_rev = store.local_profiles_revision(device, backend.local_profiles_pc)
        if cur_rev is None:
            raise HTTPException(403, {'code': 'LOCAL_PROFILES_GRANT_REQUIRED'})
        with profile_push_refs_lock:
            entry = profile_push_refs.get((reference, device))
            if entry is None:
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if entry.get('device') is not None and entry['device'] != device:
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if entry.get('grant_rev') is None or entry['grant_rev'] != cur_rev:
                profile_push_refs.pop((reference, device), None)
                raise HTTPException(404, {'code': 'PUSH_REF_UNAVAILABLE'})
            if time.time() - entry['created_at'] > 3600:
                profile_push_refs.pop((reference, entry.get('device')), None)
                raise HTTPException(410, {'code': 'PUSH_REF_EXPIRED'})
            entry = dict(entry)
        p_lbl = entry.get('profile_label')
        c_title = entry.get('chat_title')
        if (not p_lbl or not c_title) and hasattr(backend, 'get_push_context'):
            ctx_lbl, ctx_title = backend.get_push_context(entry['profile_ref'], entry['session_id'])
            p_lbl = p_lbl or ctx_lbl
            c_title = c_title or ctx_title
        body = {
            'profile_ref': entry['profile_ref'],
            'session_id': entry['session_id'],
            'kind': entry['kind'],
            'prompt_id': entry.get('prompt_id'),
        }
        if p_lbl:
            body['profile_label'] = p_lbl
        if c_title:
            body['chat_title'] = c_title
        return JSONResponse(body, headers={'Cache-Control': 'no-store'})

    app.state.watched_profile_sessions = watched_profile_sessions
    app.state.profile_push_refs = profile_push_refs
    app.state.remember_profile_push_ref = remember_profile_push_ref
    app.state.reply_media = reply_media
    app.state.active_profile_submissions = active_profile_submissions
    app.state.persist_terminal_addressed_intent = persist_terminal_addressed_intent

    @app.websocket(prefix + '/events')
    async def events(websocket: WebSocket):
        if lp.HEADER in websocket.headers or any(
            k.lower() == b'origin' for k, _ in (websocket.scope.get('headers') or ())
        ):
            await websocket.close(code=4403)
            return
        await delivery.endpoint(websocket)

    from .feature_api import register_feature_routes
    register_feature_routes(app, prefix, backend=backend, store=store, writer=writer,
        auth=auth, authority_fence=authority_fence, invoke_caller_mutation=invoke_caller_mutation,
        authorize_dispatch=authorize_dispatch, wire_snapshot=wire_snapshot,
        exact_receipt=read_receipt, delivery=delivery)
    from .voice_http import register_voice_routes
    voice_http = register_voice_routes(app, prefix, auth=auth, authority_fence=authority_fence,
        session=session, authorize_dispatch=authorize_dispatch, store=store,
        invoke_caller_mutation=invoke_caller_mutation, backend=backend)
    app.state.voice_http = voice_http
    return app
