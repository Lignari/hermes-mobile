import asyncio

import httpx
from test_api import SyntheticBackend

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


def test_third_concurrent_upload_is_rejected_before_body_parsing(tmp_path):
    async def run():
        store = Store(tmp_path / 'metadata.db')
        invitation = store.invite()
        device = store.request_pairing(invitation, 'phone')
        store.approve_pairing(device)
        token = store.poll_pairing(device, invitation)['access_token']
        entered, release = asyncio.Event(), asyncio.Event()
        backend = SyntheticBackend()
        seen = 0
        async def held_inventory():
            nonlocal seen
            seen += 1
            if seen >= 2:
                entered.set()
            await release.wait()
            return [{'session_id': 's1', 'state': 'idle'}]
        # Legacy access uses authoritative membership, not a permissive snapshot.
        # Hold that real gate to occupy both bounded upload slots.
        backend.list_sessions = held_inventory
        app = create_app(store, backend, tmp_path / 'files')
        tasks = []
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                    base_url='https://test.invalid',
                    headers={'Authorization': 'Bearer ' + token}) as client:
                async def upload():
                    return await client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                        files={'file': ('test.pdf', b'%PDF-1.7 synthetic', 'application/pdf')})
                tasks = [asyncio.create_task(upload()), asyncio.create_task(upload())]
                await asyncio.wait_for(entered.wait(), 2)
                response = await asyncio.wait_for(upload(), 0.5)
                assert response.status_code == 429
                assert seen == 2
                release.set()
                results = await asyncio.gather(*tasks)
                assert all(result.status_code == 200 for result in results)
                assert (await upload()).status_code == 200
        finally:
            release.set()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            store.close()
    asyncio.run(run())
