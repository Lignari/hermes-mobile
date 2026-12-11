"""API ownership/retention producer seam, isolated encrypted temp staging."""
import asyncio

import httpx
from test_api import SyntheticBackend

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


def test_image_staging_private_bytes_and_unknown_retention(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'metadata.db')
        tokens = []
        for name in ('owner', 'foreign'):
            invitation = store.invite()
            device = store.request_pairing(invitation, name)
            store.approve_pairing(device)
            tokens.append(store.poll_pairing(device, invitation)['access_token'])
        # Synthetic ownership probe only: production pairing normally revokes the previous device.
        with store.transaction() as db:
            db.execute("UPDATE devices SET status='approved'")
        backend = SyntheticBackend()
        seen = []

        async def caps():
            return {'attachments': True, 'image_attachments': True}

        async def submit(sid, submission, text, refs):
            seen.append(refs)
            assert refs[0]['session_id'] == sid
            assert refs[0]['data'] == png_data
            raise TimeoutError('synthetic unknown; never retry')

        png_data = (
            b'\x89PNG\r\n\x1a\n'
            + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
            + b'synthetic'
        )
        backend.capabilities = caps
        backend.submit = submit
        app = create_app(store, backend, tmp_path / 'files')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url='https://test.invalid') as client:
                headers = {'Authorization': 'Bearer ' + tokens[0]}
                upload = await client.post('/mobile/v1/uploads', headers=headers,
                    data={'session_id': 's1'}, files={'file': ('not-a-path.png',
                    png_data, 'image/png')})
                assert upload.status_code == 200
                ref = upload.json()['artifact_id']
                payload = {'submission_id': 'image-attempt', 'text': 'opis', 'attachments': [ref]}
                foreign = await client.post('/mobile/v1/sessions/s1/submissions', json=payload,
                    headers={'Authorization': 'Bearer ' + tokens[1]})
                assert foreign.status_code == 404
                result = await client.post('/mobile/v1/sessions/s1/submissions', json=payload, headers=headers)
                assert result.status_code == 200 and result.json()['status'] == 'unknown'
                again = await client.post('/mobile/v1/sessions/s1/submissions', json=payload, headers=headers)
                assert again.json() == result.json() and len(seen) == 1
                assert (await client.delete('/mobile/v1/artifacts/' + ref, headers=headers)).status_code == 409
                assert (await client.get('/mobile/v1/artifacts/' + ref, headers=headers)).status_code == 200
        finally:
            store.close()
    asyncio.run(scenario())
