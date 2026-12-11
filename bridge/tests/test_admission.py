import asyncio

import pytest
from fastapi import HTTPException

from hermes_mobile_bridge.admission import BoundedWriter


def test_writer_enforces_actual_capacity_and_wait_timeout():
    async def run():
        writer = BoundedWriter(capacity=2, timeout=0.05)
        async def waiter():
            async with writer:
                raise AssertionError('A queued writer entered while the owner was held')
        async with writer:
            waiting = asyncio.create_task(waiter())
            await asyncio.sleep(0)
            with pytest.raises(HTTPException) as full:
                async with writer:
                    pass
            assert full.value.status_code == 429
            with pytest.raises(HTTPException) as timed_out:
                await waiting
            assert timed_out.value.status_code == 503
        assert writer.pending == 0
        async with writer:
            assert writer.pending == 1
        assert writer.pending == 0
    asyncio.run(run())


def test_cancelled_waiter_does_not_leak_a_slot_or_mutex():
    async def run():
        writer = BoundedWriter(capacity=2, timeout=1)
        async def waiter():
            async with writer:
                raise AssertionError('Cancelled waiter must not dispatch')
        async with writer:
            waiting = asyncio.create_task(waiter())
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert writer.pending == 1
        async with writer:
            assert writer.pending == 1
        assert writer.pending == 0
    asyncio.run(run())
