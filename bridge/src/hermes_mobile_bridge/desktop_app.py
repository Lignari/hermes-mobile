"""Application-owned Mobile listener; no Core discovery, bootstrap or lifecycle control."""
import asyncio
import concurrent.futures
import contextlib
import errno
import functools
import ipaddress
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sqlite3
import ssl
import stat
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType

from .device_auth import is_mobile_bootstrap
from .installation_options import normalize_github_repo

ROOT = Path(__file__).resolve().parents[3]
REQUIRED_COMMON_FIELDS = {'version', 'profile', 'project_root', 'python_executable', 'server_script',
    'expected_profile_id', 'hostname', 'bind', 'port', 'data_dir', 'tls_cert', 'tls_key',
    'voice_enabled', 'allow_mutations', 'allow_images', 'allow_local_exports'}
FIELDS = REQUIRED_COMMON_FIELDS | {'channel_gates_file'}
OPTIONAL_FIELDS = frozenset({
    'backend_mode',
    'voice_studio_dir',
    'allow_cloud_voice',
    'reply_media_allow_workspace',
    'reply_media_workspace_max_age_seconds',
    'apk_release_url',
    'github_updates_repo',
    'check_github_updates',
})
BACKEND_MODES = frozenset({'stock'})
# Retired Firebase fields from v0.2.38 configs: accepted, ignored, never opened.
LEGACY_OPTIONAL_FIELDS = frozenset({'fcm_project', 'fcm_credentials'})
FULL_FEATURES = ('mobile_metadata_read_available', 'mobile_presentation_available',
    'mobile_layout_available', 'mobile_unread_readback_available',
    'mobile_clarify_response_available', 'mobile_inventory_available',
    'mobile_history_available', 'sessions_pagination_available',
    'history_pagination_available', 'mobile_document_admission_available',
    'mobile_cancel_available', 'image_attachments')


def full_sdk_state(caps):
    features = {key: caps.get(key) is True for key in FULL_FEATURES}
    missing = [key for key, enabled in features.items() if not enabled]
    return features, missing


def _scope_header(scope, name: bytes) -> str:
    target = name.lower()
    for k, v in scope.get('headers') or ():
        if k.lower() == target:
            return v.decode('latin-1').strip()
    return ''


def install_host_guard(app, allowed_hosts: set[str]):
    from fastapi.responses import JSONResponse

    normalized = frozenset(h.strip().lower() for h in allowed_hosts if h and h.strip())

    class _HostHeaderGuardMiddleware:
        def __init__(self, asgi_app):
            self.app = asgi_app

        async def __call__(self, scope, receive, send):
            stype = scope.get('type')
            if stype not in ('http', 'websocket'):
                return await self.app(scope, receive, send)
            host = _scope_header(scope, b'host').lower()
            if host not in normalized:
                if stype == 'websocket':
                    await send({'type': 'websocket.close', 'code': 4403})
                    return
                resp = JSONResponse({'detail': 'invalid host header'}, status_code=400,
                                    headers={'Cache-Control': 'no-store'})
                await resp(scope, receive, send)
                return
            return await self.app(scope, receive, send)

    app.add_middleware(_HostHeaderGuardMiddleware)


def install_full_scope_guard(app, store, link, state, *, backend_mode='stock'):
    from fastapi.responses import JSONResponse

    class _FullScopeGuardMiddleware:
        def __init__(self, asgi_app):
            self.app = asgi_app

        async def __call__(self, scope, receive, send):
            stype = scope.get('type')
            if stype not in ('http', 'websocket'):
                return await self.app(scope, receive, send)
            path = scope.get('path') or ''
            if backend_mode == 'stock' and state.get('mobile_ready') and getattr(link, 'connected', False):
                state['generation'] = link.generation
            if stype == 'websocket':
                if path.startswith('/mobile/v1/') and (
                        not state['mobile_ready'] or state['generation'] != link.generation):
                    authorization = _scope_header(scope, b'authorization')
                    try:
                        if not authorization.startswith('Bearer '):
                            raise PermissionError('unauthorized')
                        if path == '/mobile/v1/notifications/stream' and hasattr(store, 'authenticate_stream'):
                            store.authenticate_stream(authorization[7:])
                        else:
                            store.authenticate(authorization[7:])
                    except PermissionError:
                        await send({'type': 'websocket.close', 'code': 4401})
                        return
                    if path == '/mobile/v1/notifications/stream':
                        close_code = 4408 if state.get('bridge') == 'stopping' else 1012
                    else:
                        close_code = 1013
                    # Accept authenticated WS first so ASGI does not convert pre-accept close into HTTP 403.
                    await send({'type': 'websocket.accept'})
                    await send({'type': 'websocket.close', 'code': close_code})
                    return
                return await self.app(scope, receive, send)
            method = scope.get('method') or 'GET'
            # Pairing/refresh establish device authentication, not conversation access.
            bootstrap = is_mobile_bootstrap(method, path)
            if path.startswith('/mobile/v1/') and not bootstrap and (
                    not state['mobile_ready'] or state['generation'] != link.generation):
                authorization = _scope_header(scope, b'authorization')
                is_wake_active = method == 'GET' and path == '/mobile/v1/wake-active-sessions'
                try:
                    if not authorization.startswith('Bearer '):
                        raise PermissionError('unauthorized')
                    tok = authorization[7:]
                    if is_wake_active and tok.startswith('wk1_') and hasattr(store, 'authenticate_wake'):
                        store.authenticate_wake(tok)
                    else:
                        store.authenticate(tok)
                except PermissionError:
                    resp = JSONResponse({'detail': 'unauthorized'}, status_code=401,
                                        headers={'Cache-Control': 'no-store'})
                    await resp(scope, receive, send)
                    return
                if is_wake_active:
                    resp = JSONResponse({'sessions': []}, status_code=200,
                                        headers={'Cache-Control': 'no-store'})
                    await resp(scope, receive, send)
                    return
                if method == 'POST' and path in ('/mobile/v1/logout', '/mobile/v1/device-auth/lock'):
                    return await self.app(scope, receive, send)
                if method == 'DELETE' and path == '/mobile/v1/device-auth/wake-token':
                    return await self.app(scope, receive, send)
                if method == 'PUT' and path == '/mobile/v1/device-auth/sealed-profiles':
                    return await self.app(scope, receive, send)
                if method == 'GET' and path in ('/mobile/v1/app-update/latest', '/mobile/v1/app-update/apk'):
                    return await self.app(scope, receive, send)
                if method == 'GET' and path in ('/mobile/v1/capabilities', '/mobile/v1/pc-health'):
                    return await self.app(scope, receive, send)
                if method in ('GET', 'PUT') and path == '/mobile/v1/push/preferences' and getattr(link, 'local_profiles_available', False):
                    return await self.app(scope, receive, send)
                resp = JSONResponse({'detail': {'code': 'STOCK_HERMES_UNAVAILABLE'}},
                                    status_code=503, headers={'Cache-Control': 'no-store'})
                await resp(scope, receive, send)
                return
            return await self.app(scope, receive, send)

    app.add_middleware(_FullScopeGuardMiddleware)


def _regular(path, *, directory=False):
    p = Path(path)
    if not p.is_absolute() or '..' in p.parts:
        raise ValueError('absolute regular application path required')
    for item in (p, *p.parents):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('redirected application path refused')
    if not (p.is_dir() if directory else p.is_file()):
        raise ValueError('application path type invalid')
    if not directory and p.stat().st_nlink != 1:
        raise ValueError('hardlinked application file refused')
    return p


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate application configuration field')
        result[key] = value
    return result


def load_config(path, *, project_root=ROOT):
    p = _regular(path)
    if p.stat().st_size > 16384:
        raise ValueError('application configuration too large')
    try:
        value = json.loads(p.read_bytes().decode('utf-8'), object_pairs_hook=_pairs)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('invalid application configuration') from exc
    if not isinstance(value, dict):
        raise ValueError('unsupported application configuration')
    unknown = set(value) - FIELDS - OPTIONAL_FIELDS - LEGACY_OPTIONAL_FIELDS
    if unknown:
        raise ValueError('unsupported application configuration')
    backend_mode = value.get('backend_mode', 'stock')
    if not isinstance(backend_mode, str) or backend_mode not in BACKEND_MODES:
        raise ValueError('unsupported backend_mode')
    required_fields = REQUIRED_COMMON_FIELDS
    if (not required_fields <= set(value) or
            any(not isinstance(value[k], str) for k in LEGACY_OPTIONAL_FIELDS if k in value) or
            type(value['version']) is not int or value['version'] != 1 or
            value['profile'] != 'default'):
        raise ValueError('unsupported application configuration')
    for key in ('voice_enabled', 'allow_mutations', 'allow_images', 'allow_local_exports'):
        if type(value[key]) is not bool:
            raise ValueError('explicit boolean application gates required')
    for opt_bool in ('allow_cloud_voice', 'reply_media_allow_workspace', 'check_github_updates'):
        if opt_bool in value and type(value[opt_bool]) is not bool:
            raise ValueError(f'{opt_bool} must be boolean')
    if 'reply_media_workspace_max_age_seconds' in value:
        max_age = value['reply_media_workspace_max_age_seconds']
        if type(max_age) is not int or not 60 <= max_age <= 30 * 86400:
            raise ValueError('reply_media_workspace_max_age_seconds out of range')
    if 'voice_studio_dir' in value and value['voice_studio_dir'] is not None and not isinstance(value['voice_studio_dir'], str):
        raise ValueError('voice_studio_dir must be a string path or null')
    if 'apk_release_url' in value and value['apk_release_url'] is not None and not isinstance(value['apk_release_url'], str):
        raise ValueError('apk_release_url must be a string URL or null')
    if 'github_updates_repo' in value:
        value['github_updates_repo'] = normalize_github_repo(value['github_updates_repo'])
    if value['allow_images'] and not value['allow_mutations']:
        raise ValueError('images require explicit mutation consent')
    home = value['expected_profile_id']
    if (not isinstance(home, str) or not 1 <= len(home) <= 4096 or
            any(ord(c) < 32 or ord(c) == 127 for c in home)):
        raise ValueError('literal canonical profile required')
    if type(value['port']) is not int or not 1 <= value['port'] <= 65535:
        raise ValueError('invalid listener port')
    try:
        address = ipaddress.ip_address(value['bind'])
    except (ValueError, TypeError) as exc:
        raise ValueError('invalid private listener address') from exc
    if not (address.version == 4 and address in ipaddress.ip_network('100.64.0.0/10')):
        raise ValueError('explicit private tailnet bind required')
    if (not isinstance(value['hostname'], str) or not value['hostname'].endswith('.ts.net') or
            any(c in value['hostname'] for c in '/:?#@\r\n ')):
        raise ValueError('literal tailnet hostname required')
    root = _regular(value['project_root'], directory=True)
    if root != Path(project_root):
        raise ValueError('foreign application root refused')
    expected = {'python_executable': root/'bridge/.venv/Scripts/python.exe',
                'server_script': root/'tools/desktop_port_server.py',
                'data_dir': root/'.private/bridge'}
    for key, target in expected.items():
        if Path(value[key]) != target:
            raise ValueError('foreign application resource refused')
        _regular(value[key], directory=key == 'data_dir')
    for key in ('tls_cert', 'tls_key'):
        _regular(value[key])
    if 'channel_gates_file' in value:
        _regular(value['channel_gates_file'])
    return MappingProxyType(value)


_TRANSIENT_BIND_WINERRORS = frozenset({10049, 10050, 10051})
_PERMANENT_BIND_WINERRORS = frozenset({10013, 10048})


def _is_permanent_bind_error(exc: OSError) -> bool:
    winerror = getattr(exc, 'winerror', None)
    if winerror in _PERMANENT_BIND_WINERRORS:
        return True
    return exc.errno in (errno.EADDRINUSE, errno.EACCES)


def _is_transient_bind_error(exc: OSError) -> bool:
    if _is_permanent_bind_error(exc):
        return False
    winerror = getattr(exc, 'winerror', None)
    if winerror in _TRANSIENT_BIND_WINERRORS:
        return True
    return exc.errno in (errno.EADDRNOTAVAIL, errno.ENETDOWN, errno.ENETUNREACH)


async def _sleep_with_stop(seconds: float, stop_event: threading.Event | None) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while True:
        if stop_event is not None and stop_event.is_set():
            raise asyncio.CancelledError('shutdown requested during tailnet wait')
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(min(0.2, remaining))


async def wait_and_bind_tailnet_listener(
    hostname: str,
    host: str,
    port: int,
    *,
    stop_event: threading.Event | None = None,
    should_abort=None,
    timeout_seconds: float | None = 180.0,
    retry_interval: float = 2.0,
    retry_in_use_seconds: float = 0.0,
    on_waiting=None,
    getaddrinfo=socket.getaddrinfo,
    socket_factory=socket.socket,
) -> socket.socket:
    """Wait for Tailscale DNS + interface on boot, then bind strictly to (host, port)."""
    deadline = (time.monotonic() + max(0.0, timeout_seconds)) if timeout_seconds is not None else None
    in_use_deadline = (time.monotonic() + max(0.0, retry_in_use_seconds)) if retry_in_use_seconds > 0 else None
    notified = False
    last_error: Exception | None = None
    while True:
        if (stop_event is not None and stop_event.is_set()) or (callable(should_abort) and should_abort()):
            raise asyncio.CancelledError('shutdown requested during tailnet wait')
        try:
            resolved = {item[4][0] for item in getaddrinfo(hostname, port, socket.AF_INET)}
            if resolved != {host}:
                raise ValueError('tailnet name and explicit bind disagree')
        except (socket.gaierror, OSError, ValueError) as exc:
            last_error = exc
        else:
            listener = socket_factory(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind((host, port))
                listener.listen(128)
                return listener
            except OSError as exc:
                with contextlib.suppress(OSError):
                    listener.close()
                if _is_permanent_bind_error(exc):
                    if in_use_deadline is not None and time.monotonic() < in_use_deadline:
                        last_error = exc
                    else:
                        raise
                elif not _is_transient_bind_error(exc):
                    raise
                else:
                    last_error = exc
            except BaseException:
                with contextlib.suppress(OSError):
                    listener.close()
                raise

        if deadline is not None and time.monotonic() >= deadline:
            assert last_error is not None
            raise last_error
        if not notified:
            notified = True
            if on_waiting is not None:
                on_waiting(last_error)
        await _sleep_with_stop(retry_interval, stop_event)


def _configure_bridge_file_logging(data_dir: Path) -> None:
    """Attach a bounded rotating file logger for sanitized structural diagnostics (zero tokens/prompts)."""
    root_logger = logging.getLogger('hermes_mobile_bridge')
    log_path = data_dir / 'bridge.log'
    for existing in list(root_logger.handlers):
        if isinstance(existing, logging.handlers.RotatingFileHandler) and Path(existing.baseFilename) == log_path:
            return
    with contextlib.suppress(OSError):
        data_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=2,
            encoding='utf-8',
        )
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
        root_logger.addHandler(handler)
        if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
            root_logger.setLevel(logging.INFO)


def install_stdio_shutdown(server, loop, stream, *, stop_event=None, on_stop=None):
    """An inherited anonymous pipe, not a public command or approval transport."""
    def reader():
        try:
            frame = stream.readline(17)
            # A malformed parent frame fails closed as well; it is never executed.
            if frame not in (b'', b'stop\n'):
                frame = b''
        except (OSError, ValueError):
            frame = b''
        if stop_event is not None:
            stop_event.set()
        if callable(on_stop):
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(on_stop)
                return
        target = server() if callable(server) else server
        if target is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(setattr, target, 'should_exit', True)
    thread = threading.Thread(target=reader, name='mobile-parent-stdin', daemon=True)
    thread.start()
    return thread


def _install_windows_proactor_noise_filter(loop):
    """Silence harmless Windows Proactor WinError 10054 on abrupt peer disconnect."""
    prev = loop.get_exception_handler()

    def handler(current_loop, context):
        exc = context.get('exception')
        if isinstance(exc, ConnectionResetError) and getattr(exc, 'winerror', None) == 10054:
            return
        if prev is not None:
            prev(current_loop, context)
        else:
            current_loop.default_exception_handler(context)

    loop.set_exception_handler(handler)
    return prev


_LOGGER = logging.getLogger(__name__)


def _create_stock_live_dispatcher(
    store,
    app,
    link,
    loop,
    bg_dispatch_tasks: set,
    pending_terminal_events: dict,
    *,
    closing_flag: dict[str, bool] | None = None,
    executor: concurrent.futures.ThreadPoolExecutor | None = None,
):
    """Build the production StockHermesBackend.on_live_event callback with bounded queue and proper scope."""
    from .notifications import dispatch_events, request_reference

    state_flag = closing_flag if closing_flag is not None else {'closing': False}

    def _schedule_bg_dispatch(payload: list[dict], make_dev_event) -> None:
        if state_flag.get('closing') and not state_flag.get('draining'):
            return
        hub_client = getattr(app.state, 'notification_hub', None)
        if not hub_client or not hub_client.configured:
            return

        def _on_done(done_task: asyncio.Task) -> None:
            bg_dispatch_tasks.discard(done_task)
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                _LOGGER.warning('Background notification dispatch failed: %r', exc)
            if (not state_flag.get('closing') or state_flag.get('draining')) and pending_terminal_events and len(bg_dispatch_tasks) < 64:
                next_key = next(iter(pending_terminal_events))
                next_payload, next_maker = pending_terminal_events.pop(next_key)
                _schedule_bg_dispatch(next_payload, next_maker)

        with contextlib.suppress(RuntimeError):
            call = functools.partial(
                dispatch_events,
                store,
                hub_client,
                payload,
                require_local_profiles_pc=link.local_profiles_pc,
                make_device_event=make_dev_event,
            )
            if executor is not None:
                task = asyncio.ensure_future(loop.run_in_executor(executor, call), loop=loop)
            else:
                task = loop.create_task(asyncio.to_thread(call))
            bg_dispatch_tasks.add(task)
            task.add_done_callback(_on_done)

    def _on_stock_live_event(ev) -> bool:
        if state_flag.get('closing'):
            return False
        hub_client = getattr(app.state, 'notification_hub', None)
        if not hub_client or not hub_client.configured:
            return True
        pref = ev.get('profile_ref')
        sid = ev.get('session_id')
        pid = ev.get('prompt_id') or f'ev-{int(time.time())}'
        egen = ev.get('execution_generation', 0)
        kind = ev.get('kind')
        if not pref or not sid or kind not in ('approval', 'clarify', 'completed', 'failed'):
            return True
        profile_label = ev.get('profile_label')
        chat_title = ev.get('chat_title')
        if (not profile_label or not chat_title) and hasattr(link, 'get_push_context'):
            p_lbl, c_title = link.get_push_context(pref, sid)
            profile_label = profile_label or p_lbl
            chat_title = chat_title or c_title
        push_meta = link.get_push_metadata(pref, sid) if hasattr(link, 'get_push_metadata') else {}
        remember_ref = getattr(app.state, 'remember_profile_push_ref', None)

        def _make_device_event(dev_id: str, base_event: dict) -> dict:
            dev_ref = request_reference(
                f'profile:{pref}',
                sid,
                pid,
                egen,
                binding=(link.local_profiles_pc, pref),
                device=dev_id,
            )
            if callable(remember_ref):
                remember_ref(
                    dev_ref,
                    pref,
                    sid,
                    kind,
                    prompt_id=ev.get('prompt_id'),
                    device=dev_id,
                    chat_title=chat_title,
                    profile_label=profile_label,
                )
            return {**base_event, 'request_ref': dev_ref}

        payload = [{
            'profile_ref': pref,
            'profile_name': ev.get('profile_name') or push_meta.get('profile_name'),
            'project_id': ev.get('project_id') if ev.get('project_id') is not None else push_meta.get('project_id'),
            'project_name': ev.get('project_name') if ev.get('project_name') is not None else push_meta.get('project_name'),
            'pinned': ev.get('pinned') if ev.get('pinned') is not None else push_meta.get('pinned', False),
            'last_active': ev.get('last_active') if ev.get('last_active') is not None else push_meta.get('last_active'),
            'metadata_unknown': bool(push_meta.get('metadata_unknown')),
            'session_id': f'{pref}:{sid}',
            'identity': f'{egen}:{pid}',
            'event': kind,
        }]
        if len(bg_dispatch_tasks) >= 64:
            if kind in ('completed', 'failed'):
                term_key = (pref, sid, kind, egen, pid)
                if len(pending_terminal_events) < 512 or term_key in pending_terminal_events:
                    pending_terminal_events[term_key] = (payload, _make_device_event)
                    return True
                _LOGGER.warning('Terminal notification queue saturated (512); deferring %s/%s/%s', pref, sid, kind)
                return False
            return False
        _schedule_bg_dispatch(payload, _make_device_event)
        return True

    return _on_stock_live_event


def _acquire_bridge_instance_lock(data_dir: Path):
    """Acquire a non-blocking OS-enforced exclusive lock on data_dir/bridge.lock.

    Returns the open locked file handle, or None if another Bridge instance already holds it.
    """
    _regular(data_dir, directory=True)
    if os.name != 'nt' and hasattr(os, 'geteuid'):
        euid = os.geteuid()
        resolved_data = Path(data_dir).resolve()
        dir_st = os.lstat(resolved_data)
        if dir_st.st_uid != euid or (dir_st.st_mode & 0o022) != 0:
            raise ValueError('Refused bridge.lock directory with untrusted owner or group/world write permissions')
        for anc in resolved_data.parents:
            anc_st = os.lstat(anc)
            if anc_st.st_uid not in (euid, 0):
                raise ValueError('Refused bridge.lock ancestor directory with untrusted owner')
            if (anc_st.st_mode & 0o022) != 0 and (anc_st.st_mode & stat.S_ISVTX) == 0:
                raise ValueError('Refused bridge.lock ancestor directory with group/world write permissions without sticky bit')
    lock_path = Path(data_dir) / 'bridge.lock'
    try:
        pre_st = lock_path.lstat()
    except FileNotFoundError:
        pre_st = None
    if pre_st is not None:
        if (
            stat.S_ISLNK(pre_st.st_mode)
            or bool(getattr(pre_st, 'st_file_attributes', 0) & 0x400)
            or not stat.S_ISREG(pre_st.st_mode)
            or pre_st.st_nlink != 1
        ):
            raise ValueError('Refused non-regular or linked bridge.lock')
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(lock_path), flags, 0o600)
    handle = os.fdopen(fd, 'r+b')
    try:
        f_st = os.fstat(handle.fileno())
        p_st = lock_path.lstat()
        if (
            not stat.S_ISREG(f_st.st_mode)
            or f_st.st_nlink != 1
            or stat.S_ISLNK(p_st.st_mode)
            or bool(getattr(p_st, 'st_file_attributes', 0) & 0x400)
            or f_st.st_dev != p_st.st_dev
            or f_st.st_ino != p_st.st_ino
        ):
            raise ValueError('Refused replaced or linked bridge.lock')
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN, errno.EWOULDBLOCK) or getattr(exc, 'winerror', None) in (33, 36):
                    handle.close()
                    return None
                raise
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    handle.close()
                    return None
                raise
        return handle
    except BaseException:
        with contextlib.suppress(OSError):
            handle.close()
        raise


def _release_bridge_instance_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == 'nt':
            import msvcrt
            with contextlib.suppress(OSError):
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        with contextlib.suppress(OSError):
            handle.close()


async def serve(config_path, *, desktop_stdio=False, stdin=None, follow_hermes=False, _instance_lock_held=False):
    """Start one listener using the current configuration."""
    await _serve_config(load_config(config_path), desktop_stdio=desktop_stdio, stdin=stdin,
                        follow_hermes=follow_hermes, _instance_lock_held=_instance_lock_held)


async def _serve_config(config, *, desktop_stdio=False, stdin=None, follow_hermes=False, _instance_lock_held=False):
    """Use the same validated snapshot for presence checks and the listener until restart."""
    import uvicorn

    from .cli import stock_application, validate_server
    from .notifications import DirectNotificationHub
    from .store import Store

    backend_mode = config.get('backend_mode', 'stock')
    host = config['bind']
    tls = {'cert': config['tls_cert'], 'key': config['tls_key'], 'hostname': config['hostname']}
    validate_server(host, tls)

    data_dir = Path(config['data_dir'])
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_handle = None
    if not _instance_lock_held:
        lock_handle = _acquire_bridge_instance_lock(data_dir)
        if lock_handle is None:
            if not desktop_stdio:
                print('Hermes Mobile Bridge juz dziala w tle (aktywna blokada instancji) — pomijam duplikat.', flush=True)
            return
    try:
        await _serve_locked(
            config,
            backend_mode=backend_mode,
            host=host,
            data_dir=data_dir,
            desktop_stdio=desktop_stdio,
            stdin=stdin,
            follow_hermes=follow_hermes,
            uvicorn_mod=uvicorn,
            stock_application_fn=stock_application,
            notification_hub_cls=DirectNotificationHub,
            store_cls=Store,
        )
    finally:
        _release_bridge_instance_lock(lock_handle)


async def _serve_locked(
    config,
    *,
    backend_mode,
    host,
    data_dir: Path,
    desktop_stdio: bool,
    stdin,
    follow_hermes: bool,
    uvicorn_mod,
    stock_application_fn,
    notification_hub_cls,
    store_cls,
):
    uvicorn = uvicorn_mod
    stock_application = stock_application_fn
    DirectNotificationHub = notification_hub_cls
    Store = store_cls
    out = data_dir / 'status.json'
    out.parent.mkdir(parents=True, exist_ok=True)

    def write_status(value):
        temporary = out.with_name(f'.{out.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as handle:
                handle.write(json.dumps(value, ensure_ascii=False, indent=2))
            os.replace(temporary, out)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def safe_write_status(value):
        try:
            write_status(value)
        except OSError as exc:
            _LOGGER.warning('Failed writing bridge status file: %r', exc)

    base = {'pid': os.getpid(), 'started_at': datetime.now(UTC).isoformat(),
        'bind': host, 'port': config['port'], 'runtime_policy': 'canonical-home-v1',
        'expected_profile_id': config['expected_profile_id'], 'Core_lifecycle_invoked': False}

    stop_event = threading.Event()
    server_holder = [None]
    graceful_stop_hook = [None]
    if desktop_stdio:
        import sys
        install_stdio_shutdown(
            lambda: server_holder[0],
            asyncio.get_running_loop(),
            stdin or sys.stdin.buffer,
            stop_event=stop_event,
            on_stop=lambda: graceful_stop_hook[0]() if graceful_stop_hook[0] is not None else (
                setattr(server_holder[0], 'should_exit', True) if server_holder[0] is not None else None
            ),
        )

    def on_waiting(exc):
        safe_write_status({
            **base,
            'bridge': 'waiting_for_tailnet',
            'configured': False,
            'connected': False,
            'mobile_ready': False,
            'wait_error_type': type(exc).__name__,
        })

    abort_tailnet_wait = None
    if follow_hermes:
        from .stock_control import is_hermes_gateway_present
        _hermes_home_for_wait = Path(config['expected_profile_id'])
        abort_tailnet_wait = lambda: not is_hermes_gateway_present(_hermes_home_for_wait)

    _configure_bridge_file_logging(data_dir)
    try:
        listener = await wait_and_bind_tailnet_listener(
            config['hostname'],
            host,
            config['port'],
            stop_event=stop_event,
            should_abort=abort_tailnet_wait,
            timeout_seconds=None,
            retry_in_use_seconds=130.0 if follow_hermes else 15.0,
            on_waiting=on_waiting,
        )
    except asyncio.CancelledError:
        safe_write_status({**base, 'bridge': 'stopped', 'configured': False, 'connected': False, 'mobile_ready': False})
        return
    except Exception as exc:
        safe_write_status({
            **base,
            'bridge': 'error',
            'configured': False,
            'connected': False,
            'mobile_ready': False,
            'error_type': type(exc).__name__,
        })
        raise
    if not desktop_stdio:
        print(
            f"Hermes Mobile Bridge ({backend_mode}) nasluchuje na https://{config['hostname']}:{config['port']} (Ctrl+C aby zatrzymac)",
            flush=True,
        )
    loop = asyncio.get_running_loop()
    prev_exc_handler = _install_windows_proactor_noise_filter(loop) if os.name == 'nt' else None
    store = None
    voice = None
    app = None
    dispatch_executor: concurrent.futures.ThreadPoolExecutor | None = None
    try:
        db_path = data_dir / 'metadata.sqlite3'
        if db_path.exists():
            _regular(db_path)
        elif db_path.is_symlink():
            raise ValueError('Refused symlinked metadata.sqlite3')
        store = Store(db_path, 'default')
        from .stock_control import load_or_create_pc_identity
        hermes_home = Path(config['expected_profile_id'])
        pc_id, legacy_pc = load_or_create_pc_identity(data_dir, legacy_home=hermes_home)
        store.migrate_pc_identity(legacy_pc, pc_id)
        from .voice_providers import (
            ElevenLabsClient,
            RoutedVoiceProcessor,
            VoiceProviderStore,
            load_elevenlabs_api_key,
            load_elevenlabs_voice_id,
        )
        local_voice_processor = None
        if config['voice_enabled']:
            from .voice_studio import VoiceStudioProcessor
            local_voice_processor = VoiceStudioProcessor(studio_dir=config.get('voice_studio_dir') or None)
        provider_store = VoiceProviderStore(
            data_dir / 'voice-providers-v1.json',
            ROOT,
            allow_cloud_voice=bool(config.get('allow_cloud_voice', False)),
            data_dir=data_dir,
            local_available_probe=(
                local_voice_processor.is_available if local_voice_processor is not None else (lambda: False)
            ),
        )
        if config['voice_enabled']:
            from .voice_inbox import VoiceInbox
            # This new directory inherits the previously verified private bridge ACL.
            root = data_dir / 'voice-inbox-v1'
            root.mkdir(mode=0o700, exist_ok=True)
            _regular(root, directory=True)
            elevenlabs = ElevenLabsClient(
                lambda: load_elevenlabs_api_key(ROOT, data_dir=data_dir),
                voice_id_loader=lambda: load_elevenlabs_voice_id(ROOT),
            )
            routed_processor = RoutedVoiceProcessor(
                local_voice_processor,
                provider_store,
                elevenlabs,
            )
            voice = VoiceInbox(root, routed_processor, max_payloads=64, evict_oldest_completed=True)
        artifacts_dir = data_dir / 'artifacts'
        if artifacts_dir.exists():
            _regular(artifacts_dir, directory=True)
        app = stock_application(
            store,
            artifacts_dir,
            config['expected_profile_id'],
            allow_mutations=config['allow_mutations'],
            allow_images=config['allow_images'],
            notification_hub=DirectNotificationHub(),
            voice_inbox=voice,
            pc_id=pc_id,
            tls_cert_path=config['tls_cert'],
            started_at_mono=time.monotonic(),
        )
        app.state.voice_provider_store = provider_store
        if 'github_updates_repo' in config or 'check_github_updates' in config:
            app.state.app_updates.configure_github(
                repo=config.get('github_updates_repo'),
                enabled=bool(config.get('check_github_updates', True)),
            )
        if 'reply_media_allow_workspace' in config:
            app.state.reply_media._allow_workspace = bool(config['reply_media_allow_workspace'])
        if 'reply_media_workspace_max_age_seconds' in config:
            app.state.reply_media._workspace_max_age_seconds = max(60, int(config['reply_media_workspace_max_age_seconds']))
        link = app.state.backend
        app.state.desktop_link = link
        loop = asyncio.get_running_loop()

        bg_dispatch_tasks: set[asyncio.Task] = set()
        pending_terminal_events: dict = {}
        dispatcher_closing: dict[str, bool] = {'closing': False}
        dispatch_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='hermes-push')

        link.on_live_event = _create_stock_live_dispatcher(
            store,
            app,
            link,
            loop,
            bg_dispatch_tasks,
            pending_terminal_events,
            closing_flag=dispatcher_closing,
            executor=dispatch_executor,
        )
        state = {
            'bridge': 'starting',
            'backend_mode': 'stock',
            'configured': link.configured,
            'connected': False,
            'generation': link.generation,
            'full_sdk': False,
            'mobile_ready': False,
            'features': {},
            'missing': [],
        }
        app.state.voice_provider_store = provider_store

        install_full_scope_guard(app, store, link, state, backend_mode=backend_mode)
        install_host_guard(app, {
            config['hostname'].lower(),
            host.lower(),
            f"{config['hostname'].lower()}:{config['port']}",
            f"{host.lower()}:{config['port']}",
        })

        from fastapi import HTTPException, Request
        root_health_rate: dict[str, list[float]] = {}

        @app.get('/health')
        async def health(request: Request):
            client_ip = request.client.host if request.client else 'unknown'
            now_mono = time.monotonic()
            if len(root_health_rate) > 256:
                stale = [k for k, v in root_health_rate.items() if not any(now_mono - t < 60 for t in v)]
                for k in stale:
                    root_health_rate.pop(k, None)
                while len(root_health_rate) >= 256:
                    root_health_rate.pop(next(iter(root_health_rate)), None)
            recent = [t for t in root_health_rate.get(client_ip, []) if now_mono - t < 60]
            if len(recent) >= 60:
                raise HTTPException(429, 'health rate limit', headers={'Retry-After': '60'})
            root_health_rate[client_ip] = recent + [now_mono]
            return {key: state[key] for key in ('bridge', 'configured', 'connected', 'mobile_ready')}

        async def _drain_background_dispatches(timeout_s: float = 2.0) -> None:
            dispatcher_closing['closing'] = True
            dispatcher_closing['draining'] = True
            drain_deadline = time.monotonic() + timeout_s
            while (bg_dispatch_tasks or pending_terminal_events) and time.monotonic() < drain_deadline:
                if not bg_dispatch_tasks and pending_terminal_events:
                    hub_client = getattr(app.state, 'notification_hub', None)
                    if not hub_client or not hub_client.configured:
                        break
                    from .notifications import dispatch_events as _drain_dispatch
                    while pending_terminal_events and len(bg_dispatch_tasks) < 64:
                        next_key = next(iter(pending_terminal_events))
                        next_payload, next_maker = pending_terminal_events.pop(next_key)
                        call = functools.partial(
                            _drain_dispatch,
                            store,
                            hub_client,
                            next_payload,
                            require_local_profiles_pc=link.local_profiles_pc,
                            make_device_event=next_maker,
                        )
                        t = asyncio.ensure_future(loop.run_in_executor(dispatch_executor, call), loop=loop)
                        bg_dispatch_tasks.add(t)
                        t.add_done_callback(bg_dispatch_tasks.discard)
                if bg_dispatch_tasks:
                    rem = max(0.05, drain_deadline - time.monotonic())
                    await asyncio.wait(list(bg_dispatch_tasks), timeout=rem)
            dispatcher_closing['draining'] = False
            pending_terminal_events.clear()
            if bg_dispatch_tasks:
                pending_bg = list(bg_dispatch_tasks)
                for t in pending_bg:
                    t.cancel()
                await asyncio.gather(*pending_bg, return_exceptions=True)

        approval_watcher_ref: list[asyncio.Task | None] = [None]
        shutdown_started = {'active': False}
        shutdown_tasks: set[asyncio.Task] = set()

        async def _graceful_shutdown_before_exit(close_code: int = 4408) -> None:
            if shutdown_started['active']:
                return
            shutdown_started['active'] = True
            state['bridge'] = 'stopping'
            dispatcher_closing['closing'] = True
            aw = approval_watcher_ref[0]
            if aw is not None and not aw.done():
                aw.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await aw
            await _drain_background_dispatches(timeout_s=2.0)
            await asyncio.sleep(0.15)
            hub = getattr(app.state, 'notification_hub', None)
            if hub is not None and hasattr(hub, 'close_all_streams'):
                hub.close_all_streams(close_code)
            live_hub = getattr(app.state, 'live_hub', None)
            if live_hub is not None and hasattr(live_hub, 'close_all'):
                live_hub.close_all(1012)
            await asyncio.sleep(0.25)
            srv = server_holder[0]
            if srv is not None:
                srv.should_exit = True

        def _trigger_stdio_graceful_stop() -> None:
            if shutdown_started['active']:
                return
            t = loop.create_task(_graceful_shutdown_before_exit(1012))
            shutdown_tasks.add(t)
            t.add_done_callback(shutdown_tasks.discard)

        graceful_stop_hook[0] = _trigger_stdio_graceful_stop

        async def observe():
            from .stock_control import probe_hermes_gateway_presence

            previous = None
            offline_polls = 0
            unconnected_polls = 0
            while True:
                try:
                    caps = await link.capabilities()
                    if backend_mode == 'stock':
                        is_connected = caps.get('connected') is True
                        state.update(
                            bridge='running',
                            backend_mode='stock',
                            configured=link.configured,
                            generation=link.generation,
                            connected=is_connected,
                            features={},
                            missing=[],
                            full_sdk=False,
                            mobile_ready=is_connected,
                        )
                    else:
                        features, missing = full_sdk_state(caps)
                        state.update(bridge='running', backend_mode='desktop_link', configured=link.configured,
                            generation=link.generation,
                            connected=caps.get('connected') is True, features=features,
                            missing=missing, full_sdk=not missing,
                            mobile_ready=caps.get('connected') is True and not missing)
                    public = {**base, **state, 'generation': link.generation,
                        'runtime_binding': link._expected_runtime}
                except Exception as exc:
                    state.update(bridge='running', configured=link.configured, connected=False,
                        mobile_ready=False, full_sdk=False,
                        missing=[] if backend_mode == 'stock' else list(FULL_FEATURES), features={})
                    public = {**base, **state, 'status_error_type': type(exc).__name__}
                if public != previous:
                    safe_write_status(public)
                    previous = public
                if follow_hermes:
                    if state['connected']:
                        offline_polls = 0
                        unconnected_polls = 0
                    else:
                        presence = probe_hermes_gateway_presence(hermes_home)
                        if presence in ('present', 'inconclusive'):
                            offline_polls = 0
                            unconnected_polls += 1
                            if unconnected_polls == 4:
                                hub = getattr(app.state, 'notification_hub', None)
                                if hub is not None and hasattr(hub, 'close_all_streams'):
                                    hub.close_all_streams(1012)
                        else:
                            offline_polls += 1
                            if offline_polls >= 2:
                                await _graceful_shutdown_before_exit(4408)
                                return
                await asyncio.sleep(2)

        uv_cfg = uvicorn.Config(app, host=host, port=config['port'],
            ssl_certfile=config['tls_cert'], ssl_keyfile=config['tls_key'],
            ssl_version=ssl.PROTOCOL_TLS_SERVER,
            proxy_headers=False, access_log=False, log_level='warning', use_colors=False,
            workers=1, ws_max_size=8*1024*1024, ws_max_queue=16, timeout_keep_alive=305,
            timeout_graceful_shutdown=5)
        uv_cfg.load()
        from .tls_info import inspect_tls_cert_detailed
        loaded_tls_meta, loaded_tls_sha = inspect_tls_cert_detailed(config.get('tls_cert'))
        app.state.loaded_tls_meta = loaded_tls_meta
        app.state.loaded_tls_sha256 = loaded_tls_sha
        if uv_cfg.ssl is not None and hasattr(ssl, 'TLSVersion'):
            uv_cfg.ssl.minimum_version = ssl.TLSVersion.TLSv1_3
        server = uvicorn.Server(uv_cfg)
        server_holder[0] = server
        if stop_event.is_set():
            server.should_exit = True
        observer = asyncio.create_task(observe())

        async def watch_profile_approvals():
            from .notifications import dispatch_events, request_reference

            hub_client = app.state.notification_hub
            watch_cursor = 0
            while True:
                await asyncio.sleep(4)
                try:
                    if hasattr(store, 'prune_push_events'):
                        try:
                            await loop.run_in_executor(dispatch_executor, store.prune_push_events)
                        except (OSError, RuntimeError, sqlite3.Error) as exc:
                            _LOGGER.warning('Periodic push_events prune failed: %r', exc)
                    if not hub_client.configured or not getattr(link, 'local_profiles_available', False):
                        continue
                    active_subs = getattr(app.state, 'active_profile_submissions', {})
                    now_sub_mono = time.monotonic()
                    now_sub_wall = time.time()
                    for k_old, v_old in list(active_subs.items()):
                        is_expired = (
                            (now_sub_mono - float(v_old['created_mono']) > 1800.0)
                            if 'created_mono' in v_old
                            else (now_sub_wall - float(v_old.get('created_at', 0.0)) > 1800.0)
                        )
                        if is_expired:
                            active_subs.pop(k_old, None)
                    managed_sessions = {(k[0], k[1]) for k in active_subs if isinstance(k, tuple) and len(k) >= 2}
                    sub_items = list(active_subs.items())
                    sub_cursor = getattr(app.state, '_active_sub_poll_cursor', 0)
                    if sub_items:
                        start_idx = sub_cursor % len(sub_items)
                        rotated = sub_items[start_idx:] + sub_items[:start_idx]
                        batch = rotated[:12]
                        app.state._active_sub_poll_cursor = (start_idx + len(batch)) % max(1, len(sub_items))
                    else:
                        batch = []
                        app.state._active_sub_poll_cursor = 0
                    persist_terminal = getattr(app.state, 'persist_terminal_addressed_intent', None)
                    for sub_key, info in batch:
                        pref, sid, sub_id = sub_key
                        dev = info.get('device')
                        aid = info.get('admission_id')
                        expected_rev = info.get('grant_rev')
                        cur_rev_before = store.local_profiles_revision(dev, link.local_profiles_pc) if dev else None
                        if not dev or not aid or cur_rev_before is None or (expected_rev is not None and cur_rev_before != expected_rev):
                            active_subs.pop(sub_key, None)
                            continue
                        try:
                            rec = await link.receipt_local_profile(pref, sid, sub_id, aid, authorize=lambda: None)
                        except Exception:
                            continue
                        if isinstance(rec, dict) and rec.get('status') == 'terminal':
                            if callable(persist_terminal):
                                with contextlib.suppress(Exception):
                                    await loop.run_in_executor(
                                        dispatch_executor,
                                        persist_terminal,
                                        dev,
                                        sub_id,
                                        pref,
                                        sid,
                                        rec,
                                    )
                            cur_rev_after = store.local_profiles_revision(dev, link.local_profiles_pc)
                            active_subs.pop(sub_key, None)
                            if cur_rev_after is None or cur_rev_after != cur_rev_before:
                                continue
                            outcome = rec.get('outcome')
                            ev_kind = 'completed' if outcome == 'completed' else 'failed'
                            rec_egen = rec.get('execution_generation')
                            if type(rec_egen) is int and rec_egen >= 0:
                                notif_identity = f'{rec_egen}:turn-{rec_egen}'
                                ref_prompt_id = f'turn-{rec_egen}'
                                ref_egen = rec_egen
                            else:
                                notif_identity = f'sub:{sub_id}'
                                ref_prompt_id = f'sub:{sub_id}'
                                ref_egen = 0
                            nref = request_reference(
                                f'profile:{pref}', sid, ref_prompt_id, ref_egen,
                                binding=(link.local_profiles_pc, pref), device=dev,
                            )
                            remember_ref = getattr(app.state, 'remember_profile_push_ref', None)
                            p_lbl, c_title = link.get_push_context(pref, sid) if hasattr(link, 'get_push_context') else (None, None)
                            push_meta = link.get_push_metadata(pref, sid) if hasattr(link, 'get_push_metadata') else {}
                            if callable(remember_ref):
                                remember_ref(
                                    nref,
                                    pref,
                                    sid,
                                    ev_kind,
                                    device=dev,
                                    chat_title=c_title,
                                    profile_label=p_lbl,
                                    grant_rev=cur_rev_after,
                                )
                            try:
                                await loop.run_in_executor(
                                    dispatch_executor,
                                    functools.partial(
                                        dispatch_events,
                                        store,
                                        hub_client,
                                        [{
                                            'profile_ref': pref,
                                            'profile_name': push_meta.get('profile_name'),
                                            'project_id': push_meta.get('project_id'),
                                            'project_name': push_meta.get('project_name'),
                                            'pinned': push_meta.get('pinned', False),
                                            'metadata_unknown': bool(push_meta.get('metadata_unknown')),
                                            'session_id': f'{pref}:{sid}',
                                            'identity': notif_identity,
                                            'event': ev_kind,
                                            'request_ref': nref,
                                            'target_device': dev,
                                            'last_active': push_meta.get('last_active'),
                                        }],
                                        require_local_profiles_pc=link.local_profiles_pc,
                                        require_grant_rev=cur_rev_after,
                                    ),
                                )
                            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                                _LOGGER.warning('Submission terminal dispatch failed: %r', exc)
                        else:
                            cur_rev_after = store.local_profiles_revision(dev, link.local_profiles_pc)
                            if cur_rev_after is None or cur_rev_after != cur_rev_before:
                                active_subs.pop(sub_key, None)
                    if state.get('mobile_ready') and hasattr(link, 'sync_active_sessions_for_notifications'):
                        with contextlib.suppress(Exception):
                            await link.sync_active_sessions_for_notifications(
                                skip_completion_sessions=managed_sessions,
                            )
                        bcast = getattr(app.state, 'broadcast_activity_wake', None)
                        if callable(bcast):
                            with contextlib.suppress(Exception):
                                await loop.run_in_executor(dispatch_executor, bcast)
                    watched_store = getattr(app.state, 'watched_profile_sessions', {})
                    now_watch = time.time()
                    active_watched = []
                    for watch_key, watch_val in list(watched_store.items()):
                        if isinstance(watch_key, tuple) and len(watch_key) == 3:
                            pref, sid, dev = watch_key
                            if isinstance(watch_val, (int, float)) and now_watch - float(watch_val) > 1800.0:
                                watched_store.pop(watch_key, None)
                                continue
                        else:
                            pref, sid = watch_key
                            dev = watch_val
                        if store.local_profiles_revision(dev, link.local_profiles_pc) is None:
                            watched_store.pop(watch_key, None)
                            continue
                        active_watched.append((pref, sid, dev))
                    if active_watched:
                        start = watch_cursor % len(active_watched)
                        rotated = active_watched[start:] + active_watched[:start]
                        batch = rotated[:8]
                        watch_cursor = (start + len(batch)) % len(active_watched)
                    else:
                        batch = []
                        watch_cursor = 0
                    for pref, sid, dev in batch:
                        rev_before = store.local_profiles_revision(dev, link.local_profiles_pc)
                        if rev_before is None:
                            continue
                        try:
                            state_data = await link.state_local_profile(
                                pref, sid, authorize=lambda: None,
                            )
                        except Exception:
                            continue
                        if store.local_profiles_revision(dev, link.local_profiles_pc) != rev_before:
                            continue
                        push_events = []
                        remember_ref = getattr(app.state, 'remember_profile_push_ref', None)
                        # Best-effort routing metadata for per-device push filters (FR-053).
                        routing = {'profile_ref': pref}
                        for meta_key in ('profile_name', 'project_id', 'project_name', 'pinned', 'last_active'):
                            if isinstance(state_data, dict) and state_data.get(meta_key) is not None:
                                routing[meta_key] = state_data.get(meta_key)
                        p_lbl, c_title = link.get_push_context(pref, sid) if hasattr(link, 'get_push_context') else (None, None)
                        for pending in state_data.get('pending', []):
                            if not isinstance(pending, dict) or pending.get('kind') not in {'approval', 'tool_approval', 'clarify'}:
                                continue
                            pid = pending.get('prompt_id')
                            egen = pending.get('execution_generation')
                            nref = request_reference(
                                f'profile:{pref}', sid, pid, egen,
                                binding=(link.local_profiles_pc, pref), device=dev,
                            )
                            ev_kind = 'clarify' if pending.get('kind') == 'clarify' else 'approval'
                            if callable(remember_ref):
                                remember_ref(
                                    nref,
                                    pref,
                                    sid,
                                    ev_kind,
                                    prompt_id=pid,
                                    device=dev,
                                    chat_title=c_title,
                                    profile_label=p_lbl,
                                    grant_rev=rev_before,
                                )
                            push_events.append({
                                **routing,
                                'session_id': f'{pref}:{sid}',
                                'identity': f'{egen}:{pid}',
                                'event': ev_kind,
                                'request_ref': nref,
                                'target_device': dev,
                            })
                        if push_events:
                            try:
                                await loop.run_in_executor(
                                    dispatch_executor,
                                    functools.partial(
                                        dispatch_events,
                                        store,
                                        hub_client,
                                        push_events,
                                        require_local_profiles_pc=link.local_profiles_pc,
                                        require_grant_rev=rev_before,
                                    ),
                                )
                            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                                _LOGGER.warning('Watched profile dispatch failed: %r', exc)
                except sqlite3.OperationalError as exc:
                    _LOGGER.warning('Transient SQLite error in watch_profile_approvals; backing off: %r', exc)
                    await asyncio.sleep(2)
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    _LOGGER.warning('Error in watch_profile_approvals iteration: %r', exc)

        approval_watcher = asyncio.create_task(watch_profile_approvals())
        approval_watcher_ref[0] = approval_watcher

        def _log_watcher_done(task: asyncio.Task) -> None:
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    _LOGGER.warning('watch_profile_approvals exited unexpectedly: %r', exc)

        approval_watcher.add_done_callback(_log_watcher_done)
        try:
            await server.serve(sockets=[listener])
        finally:
            dispatcher_closing['closing'] = True
            observer.cancel()
            approval_watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await observer
            with contextlib.suppress(asyncio.CancelledError):
                await approval_watcher
            await _drain_background_dispatches(timeout_s=2.0)
    finally:
        if os.name == 'nt':
            loop.set_exception_handler(prev_exc_handler)
        if dispatch_executor is not None:
            await loop.run_in_executor(None, dispatch_executor.shutdown, True)
        if app is not None:
            await app.state.desktop_link.close()
        if voice is not None:
            voice.close()
        if store is not None:
            store.close()
        listener.close()
        safe_write_status({**base, 'bridge': 'stopped', 'connected': False, 'mobile_ready': False})


async def serve_following_hermes(config_path, *, poll_interval: float = 2.0):
    """Autonomous P2 lifecycle: keep :8443 closed while stock Hermes is off, start on Hermes launch, stop on Hermes exit."""
    from .stock_control import is_hermes_gateway_present

    config = load_config(config_path)
    hermes_home = Path(config['expected_profile_id'])
    data_dir = Path(config['data_dir'])
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_handle = _acquire_bridge_instance_lock(data_dir)
    if lock_handle is None:
        print('Hermes Mobile Bridge juz dziala w tle (aktywna blokada instancji) — pomijam duplikat.', flush=True)
        return
    out = data_dir / 'status.json'

    def write_status(bridge_state: str):
        payload = {
            'pid': os.getpid(),
            'started_at': datetime.now(UTC).isoformat(),
            'bind': config['bind'],
            'port': config['port'],
            'runtime_policy': 'canonical-home-v1',
            'expected_profile_id': config['expected_profile_id'],
            'Core_lifecycle_invoked': False,
            'bridge': bridge_state,
            'configured': True,
            'connected': False,
            'mobile_ready': False,
        }
        temporary = out.with_name(f'.{out.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
            os.replace(temporary, out)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    _configure_bridge_file_logging(data_dir)
    announced_waiting = False
    error_backoff = max(2.0, poll_interval)
    try:
        while True:
            if not is_hermes_gateway_present(hermes_home):
                if not announced_waiting:
                    with contextlib.suppress(OSError):
                        write_status('waiting_for_hermes')
                    print(
                        'Hermes Mobile Bridge (tryb autonomiczny): oczekiwanie na uruchomienie Hermesa Desktop (port zamkniety).',
                        flush=True,
                    )
                    announced_waiting = True
                error_backoff = max(2.0, poll_interval)
                await asyncio.sleep(max(0.5, poll_interval))
                continue
            announced_waiting = False
            try:
                await _serve_config(config, follow_hermes=True, _instance_lock_held=True)
                error_backoff = max(2.0, poll_interval)
                print(
                    'Hermes Desktop zostal zamkniety — zatrzymano Bridge i zamknieto port.',
                    flush=True,
                )
                await asyncio.sleep(max(0.5, poll_interval))
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except (OSError, RuntimeError, TimeoutError, ValueError, sqlite3.Error) as exc:
                _LOGGER.warning(
                    'serve_following_hermes caught %s; retrying in %.1fs',
                    type(exc).__name__,
                    error_backoff,
                )
                with contextlib.suppress(OSError):
                    write_status('error')
                await asyncio.sleep(error_backoff)
                error_backoff = min(30.0, error_backoff * 2.0)
    finally:
        with contextlib.suppress(OSError):
            write_status('stopped')
        _release_bridge_instance_lock(lock_handle)
