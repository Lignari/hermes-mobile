"""Private bridge-to-owner image payloads; never mobile DTOs."""
import base64
import hashlib

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # base64 + bounded routing envelope fits existing 8 MiB
IMAGE_MIMES = ('image/png', 'image/jpeg')


def image_params(ref, session_id):
    data = ref.get('data')
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_IMAGE_BYTES:
        raise ValueError('image size')
    mime = ('image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else
            'image/jpeg' if data.startswith(b'\xff\xd8\xff') else None)
    if (ref.get('session_id') != session_id or mime is None or ref.get('mime') != mime
            or type(ref.get('size')) is not int or ref['size'] != len(data)
            or ref.get('sha256') != hashlib.sha256(data).hexdigest()):
        raise ValueError('image integrity/scope')
    ext = 'png' if mime == 'image/png' else 'jpg'
    return {'session_id': session_id, 'content_base64': base64.b64encode(data).decode('ascii'),
            'filename': 'mobile.' + ext, 'ext': ext}


def attached_ref(raw, ref):
    path = raw.get('path')
    if (raw.get('attached') is not True or raw.get('mime') != ref['mime']
            or type(raw.get('bytes')) is not int or raw['bytes'] != ref['size']
            or not isinstance(path, str) or not path or len(path) > 4096
            or any(ord(c) < 32 for c in path)):
        raise ValueError('native image acceptance unconfirmed')
    return {'path': path, 'mime': ref['mime']}
