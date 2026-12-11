"""Strict image admission regressions; isolated L1 only."""
import asyncio

import httpx
import pytest
from test_api import SyntheticBackend
from test_hermes_adapter import owner
from test_image_vertical import private_ref

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.hermes_adapter import BackendUnavailable
from hermes_mobile_bridge.store import Store


@pytest.mark.parametrize('text', ['', ' \t\n'])
def test_blank_image_rejected_before_receipt_and_artifact_transition(tmp_path, text):
    async def scenario():
        store = Store(tmp_path / 'metadata.db')
        invitation = store.invite()
        device = store.request_pairing(invitation, 'fixture')
        store.approve_pairing(device)
        token = store.poll_pairing(device, invitation)['access_token']
        backend = SyntheticBackend()
        calls = []

        async def caps():
            return {'attachments': True, 'image_attachments': True}

        async def submit(*args):
            calls.append(args)
            raise AssertionError('invalid input dispatched')

        backend.capabilities, backend.submit = caps, submit
        app = create_app(store, backend, tmp_path / 'files')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://test.invalid') as client:
                headers = {'Authorization': 'Bearer ' + token}
                png_fixture = (
                    b'\x89PNG\r\n\x1a\n'
                    + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
                    + b'fixture'
                )
                upload = await client.post('/mobile/v1/uploads', headers=headers, data={'session_id': 's1'},
                    files={'file': ('fixture.png', png_fixture, 'image/png')})
                ref = upload.json()['artifact_id']
                result = await client.post('/mobile/v1/sessions/s1/submissions', headers=headers,
                    json={'submission_id': 'blank', 'text': text, 'attachments': [ref]})
                assert result.status_code == 422
                assert calls == []
                with store.transaction() as db:
                    assert db.execute("SELECT COUNT(*) FROM receipts WHERE id='blank'").fetchone()[0] == 0
                    assert db.execute('SELECT lifecycle FROM artifacts WHERE id=?', (ref,)).fetchone()[0] == 'staged'
                assert (await client.delete('/mobile/v1/artifacts/' + ref, headers=headers)).status_code == 200
        finally:
            store.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('text', ['', ' \t', None, 12])
def test_adapter_invalid_text_never_dispatches(text):
    async def scenario():
        async with owner() as (backend, calls):
            backend._images_enabled = True
            with pytest.raises(BackendUnavailable):
                await backend.submit('s:original', 'invalid', text, [private_ref()])
            assert not any(c['method'] in {'image.attach_bytes', 'prompt.submit', 'session.resume'} for c in calls)
    asyncio.run(scenario())
