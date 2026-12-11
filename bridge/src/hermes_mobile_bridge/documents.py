"""Private typed PDF transfer; staging acknowledgement is NEVER admission proof."""
import base64
import binascii
import hashlib
import re

MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
DOCUMENT_MIME = 'application/pdf'


def valid_document_wire(params):
    if (not isinstance(params, dict) or set(params) !=
            {'profile', 'session_id', 'content_base64', 'filename', 'mime'}
            or params.get('profile') != 'default' or params.get('mime') != DOCUMENT_MIME
            or params.get('filename') != 'mobile.pdf'):
        return False
    from .session_metadata_gate import literal
    if not literal(params.get('session_id')) or not isinstance(params.get('content_base64'), str):
        return False
    value = params['content_base64']
    if len(value) > 4 * ((MAX_DOCUMENT_BYTES + 2) // 3):
        return False
    try:
        data = base64.b64decode(value, validate=True)
        return (0 < len(data) <= MAX_DOCUMENT_BYTES and data.startswith(b'%PDF-')
                and base64.b64encode(data).decode('ascii') == value)
    except (ValueError, binascii.Error):
        return False


def document_params(ref, session_id):
    data = ref.get('data')
    if (not isinstance(data, bytes) or not 0 < len(data) <= MAX_DOCUMENT_BYTES
            or not data.startswith(b'%PDF-') or ref.get('session_id') != session_id
            or ref.get('mime') != DOCUMENT_MIME or type(ref.get('size')) is not int
            or ref['size'] != len(data) or ref.get('sha256') != hashlib.sha256(data).hexdigest()):
        raise ValueError('PDF integrity/scope/size')
    return {'session_id': session_id, 'content_base64': base64.b64encode(data).decode('ascii'),
            'filename': 'mobile.pdf', 'mime': DOCUMENT_MIME}


def staged_ref(raw, ref, session_id):
    path = raw.get('path')
    if (raw.get('session_id') != session_id or raw.get('staged') is not True
            or raw.get('mime') != DOCUMENT_MIME or raw.get('filename') != 'mobile.pdf'
            or type(raw.get('size')) is not int or raw['size'] != ref['size']
            or raw.get('sha256') != ref['sha256'] or not isinstance(path, str)
            or not path or len(path) > 4096 or any(ord(c) < 32 for c in path)):
        raise ValueError('native document staging unconfirmed')
    return {'path': path, 'mime': DOCUMENT_MIME}


def receipt_documents(value):
    """Actual AdmissionDocument DTO from canonical.py; never retain native paths."""
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError('invalid canonical documents')
    result = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {'mime', 'filename', 'sha256', 'size'}
                or row.get('mime') != DOCUMENT_MIME or not isinstance(row.get('filename'), str)
                or not row['filename'] or len(row['filename']) > 255
                or any(c in row['filename'] for c in ('/', '\\'))
                or any(ord(c) < 32 for c in row['filename'])
                or type(row.get('size')) is not int or not 0 < row['size'] <= MAX_DOCUMENT_BYTES
                or not isinstance(row.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
            raise ValueError('invalid canonical document evidence')
        result.append(dict(row))
    return result


def verify_admitted_documents(raw, refs):
    expected = [{'mime': DOCUMENT_MIME, 'filename': 'mobile.pdf',
                 'sha256': ref['sha256'], 'size': ref['size']}
                for ref in refs if ref['mime'] == DOCUMENT_MIME]
    if expected and receipt_documents(raw.get('documents')) != expected:
        raise ValueError('canonical admission PDF evidence mismatch')
