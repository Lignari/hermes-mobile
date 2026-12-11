"""Direct, serverless background notifications over the private Tailscale channel.

Replaces the former third-party push transport. The hub only ever carries content-free
wake signals (constant marker, optional opaque request reference, event kind and a
sequence number). The phone keeps one authenticated, TLS-pinned WebSocket open and
learns details only by asking the Bridge after a wake.
"""
import asyncio
import hashlib
import json
import re
import threading
import time
from collections import deque
from contextlib import suppress

VALID_EVENTS = ('approval', 'clarify', 'input', 'completed', 'failed', 'unknown', 'test')
MAX_DEVICES = 64
MAX_BUFFER_PER_DEVICE = 32
EVENT_TTL_SECONDS = 900  # docs/PRD.md: transport lifetime, not approval lifetime
MAX_CONNECTIONS_PER_DEVICE = 2
QUEUE_SIZE = 32


def request_reference(profile, session_id, prompt_id, generation, *, binding=None, device=None):
    values = [profile, session_id, prompt_id, generation]
    if binding is not None:
        values.append(list(binding))
    if device is not None:
        if not isinstance(device, str) or not device or binding is None:
            raise ValueError("device-bound reference requires owner")
        values.append(device)
    raw = json.dumps(values, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def make_wake_payload(event, request_ref=None, *, kind=None, seq=None):
    """Strict allowlist: nothing but a wake marker, opaque ref, kind and sequence."""
    if event not in VALID_EVENTS:
        raise ValueError('unsupported push event')
    data = {'wake': '1'}
    if request_ref is not None:
        if not isinstance(request_ref, str) or not re.fullmatch('[0-9a-f]{64}', request_ref):
            raise ValueError('invalid opaque request reference')
        data['request_ref'] = request_ref
    if kind is not None:
        if kind not in VALID_EVENTS:
            raise ValueError('unsupported push kind')
        data['kind'] = kind
    if seq is not None:
        if type(seq) is not int or seq < 1:
            raise ValueError('invalid sequence')
        data['seq'] = seq
    return data


def _put_latest(queue, item):
    """Runs on the subscriber's loop. Never blocks; drops the oldest entry when full."""
    while True:
        try:
            queue.put_nowait(item)
            return
        except asyncio.QueueFull:
            with suppress(asyncio.QueueEmpty):
                queue.get_nowait()


class DirectNotificationHub:
    """Per-device bounded wake buffer plus live WebSocket subscribers. No credentials."""

    configured = True

    def __init__(self):
        self._lock = threading.Lock()
        # Epoch-based start keeps sequence numbers monotonic across Bridge restarts.
        self._seq = int(time.time()) * 1000
        self._buffers = {}  # device -> deque[(seq, expires_monotonic, payload)]
        self._subs = {}  # device -> list[(loop, queue)]

    def _prune_locked(self, now):
        for device in list(self._buffers):
            buffer = self._buffers[device]
            while buffer and buffer[0][1] <= now:
                buffer.popleft()
            if not buffer and not self._subs.get(device):
                del self._buffers[device]
        while len(self._buffers) > MAX_DEVICES:
            victim = next((d for d in self._buffers if not self._subs.get(d)),
                          next(iter(self._buffers)))
            del self._buffers[victim]

    def publish(self, device_id, event, request_ref=None, *, kind=None, grant_rev=None):
        if not isinstance(device_id, str) or not device_id:
            raise ValueError('device required')
        now = time.monotonic()
        with self._lock:
            self._seq += 1
            seq = self._seq
            payload = make_wake_payload(event, request_ref, kind=kind, seq=seq)
            self._prune_locked(now)
            buffer = self._buffers.setdefault(device_id, deque(maxlen=MAX_BUFFER_PER_DEVICE))
            buffer.append((seq, now + EVENT_TTL_SECONDS, payload, grant_rev))
            subscribers = list(self._subs.get(device_id, ()))
        delivered = 0
        for loop, queue, wants_rev in subscribers:
            item = (payload, grant_rev) if wants_rev else payload
            try:
                loop.call_soon_threadsafe(_put_latest, queue, item)
                delivered += 1
            except RuntimeError:  # loop already closed; unsubscribe will clean up
                pass
        return {'accepted': True, 'delivered_live': delivered > 0, 'seq': seq}

    def clear_device(self, device_id: str) -> None:
        evicted = []
        with self._lock:
            self._buffers.pop(device_id, None)
            evicted = list(self._subs.pop(device_id, ()))
        for old_loop, old_queue, _wants_rev in evicted:
            with suppress(RuntimeError):
                old_loop.call_soon_threadsafe(_put_latest, old_queue, None)

    def close_all_streams(self, code: int = 4408) -> int:
        """Gracefully close all active notification WebSockets with an explicit close code (e.g. 4408 = Hermes stopped)."""
        sentinel = ('__close__', int(code))
        targets = []
        with self._lock:
            for subs in self._subs.values():
                targets.extend(subs)
        signaled = 0
        for sub_loop, sub_queue, _wants_rev in targets:
            with suppress(RuntimeError):
                sub_loop.call_soon_threadsafe(_put_latest, sub_queue, sentinel)
                signaled += 1
        return signaled

    def send_test(self, device_id):
        res = self.publish(device_id, 'test', kind='test')
        return {'sent': True, 'transport': 'direct_ws',
                'delivered_live': res['delivered_live'], 'seq': res['seq']}

    def subscribe(self, device_id, *, since=0, include_grant_rev: bool = False):
        """Call on the event loop. Returns (backlog, queue, unsubscribe)."""
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        now = time.monotonic()
        evicted = []
        with self._lock:
            self._prune_locked(now)
            if include_grant_rev:
                backlog = [(payload, grant_rev) for seq, expires, payload, grant_rev in self._buffers.get(device_id, ())
                           if seq > since and expires > now]
            else:
                backlog = [payload for seq, expires, payload, _grant_rev in self._buffers.get(device_id, ())
                           if seq > since and expires > now]
            subs = self._subs.setdefault(device_id, [])
            while len(subs) >= MAX_CONNECTIONS_PER_DEVICE:
                evicted.append(subs.pop(0))
            entry = (loop, queue, include_grant_rev)
            subs.append(entry)
        for old_loop, old_queue, _wants_rev in evicted:
            with suppress(RuntimeError):
                old_loop.call_soon_threadsafe(_put_latest, old_queue, None)

        def unsubscribe():
            with self._lock:
                subs_now = self._subs.get(device_id)
                if subs_now is not None:
                    if entry in subs_now:
                        subs_now.remove(entry)
                    if not subs_now:
                        self._subs.pop(device_id, None)

        return backlog, queue, unsubscribe


_PUSH_EVENTS_TTL_SECONDS = 14 * 86400.0


def dispatch_events(
    store,
    hub,
    events,
    *,
    require_local_profiles_pc: str | None = None,
    require_grant_rev: str | None = None,
    make_device_event=None,
):
    """At-most-once wakeups per (device, identity). Crashes never silently replay."""
    from .store import digest

    if hub is None or not getattr(hub, 'configured', False):
        return 0
    now_ts = time.time()
    if hasattr(store, 'prune_push_events'):
        store.prune_push_events(ttl_seconds=_PUSH_EVENTS_TTL_SECONDS)
    with store.lock:
        devices = store.db.execute('SELECT id FROM devices WHERE profile=? AND status=?',
                                   (store.profile, 'approved')).fetchall()
    count = 0
    for event in events:
        identity = digest(event['session_id'] + ':' + event['identity'])
        for device in devices:
            target_device = event.get('target_device')
            if target_device is not None and device['id'] != target_device:
                continue
            grant_rev = None
            if require_local_profiles_pc is not None:
                grant_rev = store.local_profiles_revision(device['id'], require_local_profiles_pc)
                if grant_rev is None:
                    continue
                if require_grant_rev is not None and grant_rev != require_grant_rev:
                    continue
            if hasattr(store, 'allows_push') and not store.allows_push(device['id'], event):
                continue
            with store.transaction() as db:
                current = db.execute('SELECT id FROM devices WHERE id=? AND profile=? '
                                     'AND status=?',
                                     (device['id'], store.profile, 'approved')).fetchone()
                if not current:
                    continue
                if event['event'] in ('completed', 'failed'):
                    existing_terminal = db.execute(
                        "SELECT 1 FROM push_events WHERE profile=? AND device=? AND identity=? AND event IN ('completed','failed')",
                        (store.profile, device['id'], identity),
                    ).fetchone()
                    if existing_terminal:
                        continue
                changed = db.execute(
                    'INSERT OR IGNORE INTO push_events(profile, device, identity, event, created_at) VALUES(?,?,?,?,?)',
                    (store.profile, device['id'], identity, event['event'], now_ts),
                ).rowcount
            if not changed:
                continue
            dev_event = make_device_event(device['id'], event) if callable(make_device_event) else event
            if type(hub) is DirectNotificationHub:
                result = hub.publish(device['id'], dev_event['event'], request_ref=dev_event.get('request_ref'),
                                     kind=dev_event.get('kind') or dev_event['event'], grant_rev=grant_rev)
            else:
                result = hub.publish(device['id'], dev_event['event'], request_ref=dev_event.get('request_ref'),
                                     kind=dev_event.get('kind') or dev_event['event'])
            if result.get('accepted'):
                count += 1
    return count
