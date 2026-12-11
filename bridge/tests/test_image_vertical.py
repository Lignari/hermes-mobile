"""Isolated canonical image tracer; no live credentials or model calls."""
import asyncio
import hashlib

import pytest
from test_hermes_adapter import owner

from hermes_mobile_bridge.hermes_adapter import BackendUnavailable
from hermes_mobile_bridge.images import MAX_IMAGE_BYTES, attached_ref, image_params


def test_png_native_path_is_explicit_and_not_returned():
    async def scenario():
        data = b'\x89PNG\r\n\x1a\nsynthetic'
        async with owner(overrides={'image.attach_bytes': {
            'attached': True, 'path': '/owner/safe.png', 'mime': 'image/png', 'bytes': len(data)
        }}) as (backend, calls):
            backend._images_enabled = True
            result = await backend.submit('s:original', 'image-id', 'opis', [{
                'data': data, 'mime': 'image/png', 'size': len(data),
                'sha256': hashlib.sha256(data).hexdigest(), 'session_id': 's:original',
            }])
            submitted = next(c for c in calls if c['method'] == 'prompt.submit')
            assert submitted['params']['attachments'] == [{'path': '/owner/safe.png', 'mime': 'image/png'}]
            assert '/owner/' not in str(result)
            await backend.close()
    asyncio.run(scenario())


def private_ref():
    data = b'\xff\xd8\xffsynthetic'
    return dict(data=data, size=len(data), mime='image/jpeg', session_id='s:original',
                sha256=hashlib.sha256(data).hexdigest())


@pytest.mark.parametrize('key,value', [('session_id', 'foreign'), ('sha256', 'bad'),
                                       ('mime', 'image/png'), ('size', 1), ('data', b'%PDF-')])
def test_integrity_and_scope_rejected(key, value):
    ref = private_ref()
    ref[key] = value
    with pytest.raises(ValueError):
        image_params(ref, 's:original')


@pytest.mark.parametrize('change', [{'attached': False}, {'mime': 'application/pdf'},
                                    {'bytes': 0}, {'path': ''}, {'path': 'bad\npath'}])
def test_unconfirmed_native_result_rejected(change):
    ref = private_ref()
    raw = dict(attached=True, mime=ref['mime'], bytes=ref['size'], path='/native/only')
    raw.update(change)
    with pytest.raises(ValueError):
        attached_ref(raw, ref)


def test_base64_limit_fits_closed_frame():
    import json
    data = b'\xff\xd8\xff' + b'x' * (MAX_IMAGE_BYTES - 3)
    ref = dict(data=data, mime='image/jpeg', size=len(data), session_id='s'*256,
               sha256=hashlib.sha256(data).hexdigest())
    params = image_params(ref, ref['session_id'])
    frame = dict(type='request', id='f'*128, method='image.attach_bytes',
                 params={**params, 'profile': 'default'})
    assert len(json.dumps(frame).encode()) < 8*1024*1024
    ref['data'] += b'x'
    with pytest.raises(ValueError):
        image_params(ref, ref['session_id'])


def test_gate_and_lost_acceptance_never_submit():
    async def scenario():
        for enabled in (False, True):
            async with owner(overrides={'image.attach_bytes': {'attached': False}}) as (backend, calls):
                backend._images_enabled = enabled
                with pytest.raises(BackendUnavailable):
                    await backend.submit('s:original', 'bad-image', 'opis', [private_ref()])
                assert not any(c['method'] == 'prompt.submit' for c in calls)
    asyncio.run(scenario())
