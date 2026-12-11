"""Bounded multipart staging that never spills plaintext to a temporary file."""
from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

MAX_FILE = 10 * 1024 * 1024
MAX_BODY = MAX_FILE + 65536


class BodyTooLarge(MultiPartException):
    pass


class MemoryParser(MultiPartParser):
    # The complete stream is independently bounded below this rollover threshold.
    # Default Starlette's 1 MiB spool would otherwise persist cleartext before DPAPI.
    spool_max_size = MAX_BODY


async def read_upload_with_filename(request):
    async def bounded():
        seen = 0
        async for chunk in request.stream():
            seen += len(chunk)
            if seen > MAX_BODY:
                raise BodyTooLarge('multipart limit exceeded')
            yield chunk

    try:
        parser = MemoryParser(request.headers, bounded(), max_files=1, max_fields=1,
                              max_part_size=4096)
        form = await parser.parse()
    except BodyTooLarge:
        raise HTTPException(413, 'file too large') from None
    except (MultiPartException, ValueError):
        raise HTTPException(400, 'invalid multipart upload') from None
    try:
        session = form.get('session_id')
        file = form.get('file')
        if not isinstance(session, str) or not 1 <= len(session) <= 128:
            raise HTTPException(422, 'session_id required')
        if not isinstance(file, UploadFile):
            raise HTTPException(422, 'file required')
        data = await file.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise HTTPException(413, 'file too large')
        return session, file.content_type, data, (file.filename or '')
    finally:
        await form.close()


async def read_upload(request):
    session, content_type, data, _ = await read_upload_with_filename(request)
    return session, content_type, data
