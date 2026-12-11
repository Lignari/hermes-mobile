"""FIFO mutation admission with explicit capacity and a finite queue deadline."""
import asyncio

from fastapi import HTTPException


class BoundedWriter:
    def __init__(self, capacity=32, timeout=15):
        if capacity < 1 or timeout <= 0:
            raise ValueError('writer limits must be positive')
        self.capacity, self.timeout = capacity, timeout
        self.pending = 0
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        if self.pending >= self.capacity:
            raise HTTPException(429, {'code': 'BRIDGE_QUEUE_FULL', 'upstream_attempted': False})
        self.pending += 1
        try:
            async with asyncio.timeout(self.timeout):
                await self._lock.acquire()
        except TimeoutError:
            self.pending -= 1
            raise HTTPException(503, {'code': 'BRIDGE_QUEUE_TIMEOUT',
                                      'upstream_attempted': False}) from None
        except BaseException:
            self.pending -= 1
            raise
        return self

    async def __aexit__(self, *exc):
        self._lock.release()
        self.pending -= 1
