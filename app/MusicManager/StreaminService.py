from pathlib import Path
import mimetypes
import logging
import os
import stat
import re
from MusicManager.FileManager import MUSIC_DIR
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024

class FileResponse(StreamingResponse):
    def __init__(self, file, start, end, **kwargs):
        self.file = file
        super().__init__(_file_iterator(file, start, end), **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.file.close()


def _file_iterator(file, start: int, end: int):
    try:
        file.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = file.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        file.close()


def _number(value, limit):
    value = value.lstrip('0') or '0'
    bound = str(limit)
    if len(value) > len(bound) or (len(value) == len(bound) and value > bound):
        return limit + 1
    return int(value)


def _greater(first, second):
    first = first.lstrip('0') or '0'
    second = second.lstrip('0') or '0'
    return len(first) > len(second) or (len(first) == len(second) and first > second)


def stream_file(path: str, request: Request):
    file_path = Path(path)
    try:
        file_path = file_path.resolve()
        if not file_path.is_relative_to(MUSIC_DIR.resolve()):
            raise HTTPException(status_code=404, detail="Track not found")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Track not found")
        file = file_path.open('rb')
        try:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise HTTPException(status_code=404, detail="Track not found")
            file_size = info.st_size
        except BaseException:
            file.close()
            raise
    except OSError:
        raise HTTPException(status_code=404, detail="Track not found")

    try:
        media_type, _ = mimetypes.guess_type(file_path.name)
        media_type = media_type or "application/octet-stream"
        ranges = request.headers.getlist("range")
        header = ranges[0] if len(ranges) == 1 else ""
        match = re.fullmatch(r'bytes=([0-9]*)-([0-9]*)', header, re.IGNORECASE)
        start = 0
        end = file_size - 1
        partial = False

        if match:
            first, last = match.groups()
            if first and last and _greater(first, last):
                match = None
            elif not first and not last:
                match = None
            elif first:
                start = _number(first, file_size)
                if last:
                    end = min(_number(last, file_size), file_size - 1)
                partial = True
            else:
                suffix = _number(last, file_size)
                start = max(file_size - suffix, 0)
                partial = True

        if partial and (file_size == 0 or start >= file_size):
            file.close()
            raise HTTPException(status_code=416, detail="Range not satisfiable",
                                headers={"Content-Range": f"bytes */{file_size}", "Accept-Ranges": "bytes"})

        headers = {"Content-Length": str(end - start + 1), "Accept-Ranges": "bytes"}
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

        return FileResponse(
            file, start, end,
            status_code=206 if partial else 200,
            media_type=media_type,
            headers=headers
        )
    except BaseException:
        file.close()
        raise
