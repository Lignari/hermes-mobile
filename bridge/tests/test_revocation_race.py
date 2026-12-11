"""Regressions for independent review H1. Synthetic backend, real ASGI/SQLite."""
import asyncio

import httpx
import pytest

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


@pytest.mark.parametrize('operation', ['submission', 'once', 'deny'])
@pytest.mark.parametrize('change', ['revoke', 'replacement', 'expiry', 'rotation'])
def test_waiting_mutation_revalidates_device_before_dispatch(tmp_path, operation, change):
    async def run():
        entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        class Backend:
            async def list_sessions(self):
                if entered.is_set():
                    queued.set()
                return [{'session_id': 's1'}]

            async def submit(self, sid, mid, text, attachments):
                calls.append(mid)
                if mid == 'first':
                    entered.set()
                    await release.wait()
                return {'submission_id': mid, 'admission_id': mid, 'status': 'queued'}

            async def pending(self, sid):
                return [{'prompt_id': 'p1', 'execution_generation': 7,
                         'kind': 'approval', 'choices': ['once', 'deny']}]

            async def decide(self, *args):
                calls.append('decision')
                return {'status': 'resolved'}

        store = Store(tmp_path / 'metadata.db')
        invite = store.invite()
        device = store.request_pairing(invite, 'synthetic-test-phone')
        store.approve_pairing(device)
        bundle = store.poll_pairing(device, invite)
        token = bundle['access_token']
        app = create_app(store, Backend(), tmp_path / 'files')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                    base_url='https://test.invalid',
                    headers={'Authorization': 'Bearer ' + token}) as client:
                first = asyncio.create_task(client.post('/mobile/v1/sessions/s1/submissions',
                    json={'submission_id': 'first', 'text': 'synthetic'}))
                await asyncio.wait_for(entered.wait(), 2)
                if operation == 'submission':
                    second = asyncio.create_task(client.post('/mobile/v1/sessions/s1/submissions',
                        json={'submission_id': 'after', 'text': 'synthetic'}))
                else:
                    second = asyncio.create_task(client.post('/mobile/v1/requests/p1/decisions',
                        json={'session_id': 's1', 'execution_generation': 7, 'choice': operation}))
                if operation != 'submission':
                    await asyncio.wait_for(queued.wait(), 2)
                await asyncio.sleep(0.05)
                assert not second.done()
                if change == 'revoke':
                    store.revoke(device)
                elif change == 'replacement':
                    # Replacement revokes its target explicitly, never every peer.
                    store.revoke(device)
                    new_invite = store.invite()
                    replacement = store.request_pairing(new_invite, 'replacement')
                    store.approve_pairing(replacement)
                elif change == 'expiry':
                    with store.transaction() as db:
                        db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (device,))
                else:
                    store.refresh(bundle['refresh_token'])
                with pytest.raises(PermissionError):
                    store.authenticate(token)
                release.set()
                await first
                result = await asyncio.wait_for(second, 2)
                assert result.status_code == 401
                assert calls == ['first']  # Already dispatched work is not cancelled.
                assert store.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] == 1
        finally:
            release.set()
            store.close()

    asyncio.run(run())
