"""Authenticated live-session WebSocket fan-out hub for WSS /mobile/v1/live (FR-056)."""
from __future__ import annotations

import asyncio
import threading
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

MAX_LIVE_CONNECTIONS_PER_DEVICE = 3
LIVE_QUEUE_SIZE = 128


def _put_live_latest(queue: asyncio.Queue, item: Any) -> None:
    """Enqueue on subscriber loop without blocking; prioritize close sentinels and evict oldest delta if full."""
    if isinstance(item, tuple) and len(item) == 2 and item[0] == '__close__':
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        with suppress(asyncio.QueueFull):
            queue.put_nowait(item)
        return
    while True:
        try:
            queue.put_nowait(item)
            return
        except asyncio.QueueFull:
            with suppress(asyncio.QueueEmpty):
                queue.get_nowait()


@dataclass
class _LiveSubscriber:
    device_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    subscribed: tuple[str, str] | None = None


class LiveSessionHub:
    """In-memory bounded fan-out hub for unlocked full-Bearer live UI streams.

    Never stores message history and never accepts wake-only (``wk1_*``) tokens.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list[_LiveSubscriber]] = {}

    def subscribe(self, device_id: str) -> tuple[asyncio.Queue, Any, Any]:
        """Register one WebSocket subscriber on the running event loop.

        Returns ``(queue, set_target, unsubscribe)``.
        """
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=LIVE_QUEUE_SIZE)
        sub = _LiveSubscriber(device_id=device_id, loop=loop, queue=queue)
        evicted: list[_LiveSubscriber] = []
        with self._lock:
            entries = self._subs.setdefault(device_id, [])
            while len(entries) >= MAX_LIVE_CONNECTIONS_PER_DEVICE:
                evicted.append(entries.pop(0))
            entries.append(sub)
        for old in evicted:
            with suppress(RuntimeError):
                old.loop.call_soon_threadsafe(_put_live_latest, old.queue, ('__close__', 4409))

        def set_target(profile_ref: str | None, session_id: str | None) -> None:
            with self._lock:
                if profile_ref and session_id:
                    sub.subscribed = (profile_ref, session_id)
                else:
                    sub.subscribed = None

        def unsubscribe() -> None:
            with self._lock:
                entries_now = self._subs.get(device_id)
                if entries_now is not None:
                    with suppress(ValueError):
                        entries_now.remove(sub)
                    if not entries_now:
                        self._subs.pop(device_id, None)

        return queue, set_target, unsubscribe

    def publish(self, event: dict[str, Any]) -> int:
        """Broadcast one sanitized live event to matching connected subscribers."""
        if not isinstance(event, dict):
            return 0
        ev_type = event.get('type')
        pref = event.get('profile_ref')
        sid = event.get('session_id')
        target = (pref, sid) if isinstance(pref, str) and isinstance(sid, str) else None
        recipients: list[_LiveSubscriber] = []
        with self._lock:
            for entries in self._subs.values():
                for sub in entries:
                    if ev_type == 'list_update':
                        recipients.append(sub)
                    elif ev_type in ('chat_delta', 'chat_ops'):
                        if target is not None and sub.subscribed == target:
                            recipients.append(sub)
                    elif ev_type == 'chat_refresh':
                        if target is None or sub.subscribed is None or sub.subscribed == target:
                            recipients.append(sub)
                    else:
                        recipients.append(sub)
        delivered = 0
        payload = dict(event)
        for sub in recipients:
            try:
                sub.loop.call_soon_threadsafe(_put_live_latest, sub.queue, payload)
                delivered += 1
            except RuntimeError:
                pass
        return delivered

    def close_device(self, device_id: str, code: int = 4401) -> int:
        """Terminate all active live WebSockets for one device (lock/logout/revoke)."""
        with self._lock:
            targets = list(self._subs.pop(device_id, ()))
        closed = 0
        sentinel = ('__close__', int(code))
        for sub in targets:
            with suppress(RuntimeError):
                sub.loop.call_soon_threadsafe(_put_live_latest, sub.queue, sentinel)
                closed += 1
        return closed

    def close_all(self, code: int = 1012) -> int:
        """Gracefully close all connected live WebSockets (shutdown/restart)."""
        with self._lock:
            targets = [sub for entries in self._subs.values() for sub in entries]
            self._subs.clear()
        closed = 0
        sentinel = ('__close__', int(code))
        for sub in targets:
            with suppress(RuntimeError):
                sub.loop.call_soon_threadsafe(_put_live_latest, sub.queue, sentinel)
                closed += 1
        return closed
