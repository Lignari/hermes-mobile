"""Immutable single-range artifact responses. Never concatenate on validator mismatch."""
import hashlib
import urllib.parse

from fastapi import HTTPException
from fastapi.responses import Response

from .feature_contracts import artifact_range


def _content_disposition(filename: str) -> str:
    clean = ''.join(c for c in str(filename or 'file') if 32 <= ord(c) != 127 and c not in '"\\')
    clean = clean.strip() or 'file'
    ascii_fallback = ''.join(c if 32 <= ord(c) < 127 else '_' for c in clean)
    if ascii_fallback == clean:
        return f'attachment; filename="{ascii_fallback}"'
    encoded = urllib.parse.quote(clean, safe='')
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def artifact_response(request, data, *, mime, sha256, filename, session_id, artifact_id):
    if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != sha256:
        raise HTTPException(409, 'artifact integrity failure')
    size = len(data)
    etag = '"sha256-' + sha256 + '"'
    headers = {'ETag': etag, 'Accept-Ranges': 'bytes', 'X-Content-SHA256': sha256,
               'X-Artifact-Size': str(size), 'X-Content-Type-Options': 'nosniff',
               'Cache-Control': 'no-store', 'Content-Disposition': _content_disposition(filename)}
    # IDs stay in authenticated metadata; do not put arbitrary opaque IDs in HTTP
    # headers (Unicode/control/header-injection ambiguity). ETag binds exact bytes.
    if request.headers.get('if-match') not in (None, '*', etag):
        return Response(status_code=412, headers=headers)
    range_header = request.headers.get('range')
    if not range_header:
        if request.headers.get('if-none-match') == etag:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type=mime, headers={**headers, 'Content-Length': str(size)})
    if request.headers.get('if-range') not in (None, etag):
        # Deliberately do not downgrade to a 200 body a resume client might append.
        return Response(status_code=412, headers=headers)
    try:
        start, end = artifact_range(range_header, size)
    except (ValueError, OverflowError):
        return Response(status_code=416, headers={**headers, 'Content-Range': f'bytes */{size}'})
    if start > 0 and request.headers.get('if-range') != etag:
        return Response(status_code=428, headers=headers)
    part = data[start:end + 1]
    return Response(part, status_code=206, media_type=mime,
                    headers={**headers, 'Content-Range': f'bytes {start}-{end}/{size}',
                             'Content-Length': str(len(part))})
