import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import StreaminService as streaming


@pytest.fixture
def player(tmp_path, monkeypatch):
    root = tmp_path / 'Music'
    root.mkdir()
    path = root / 'track.wav'
    path.write_bytes(b'0123456789')
    monkeypatch.setattr(streaming, 'MUSIC_DIR', root)
    app = FastAPI()

    @app.get('/')
    def play(request: Request):
        return streaming.stream_file(str(path), request)

    return TestClient(app), path


@pytest.mark.parametrize(('header', 'status', 'body', 'content_range'), [
    ('bytes=0-0', 206, b'0', 'bytes 0-0/10'),
    ('bytes=9-20', 206, b'9', 'bytes 9-9/10'),
    ('bytes=2-', 206, b'23456789', 'bytes 2-9/10'),
    ('bytes=-3', 206, b'789', 'bytes 7-9/10'),
    ('bytes=-99', 206, b'0123456789', 'bytes 0-9/10'),
    ('bytes=10-', 416, None, 'bytes */10'),
    ('bytes=-0', 416, None, 'bytes */10'),
    ('bytes=7-2', 200, b'0123456789', None),
    ('items=1-2', 200, b'0123456789', None),
    ('bytes=0-1,3-4', 200, b'0123456789', None),
    ('bytes=-', 200, b'0123456789', None),
    ('bytes=' + '9' * 5000 + '-', 416, None, 'bytes */10'),
    ('bytes=0-' + '9' * 5000, 206, b'0123456789', 'bytes 0-9/10'),
    ('bytes=-' + '9' * 5000, 206, b'0123456789', 'bytes 0-9/10'),
])
def test_ranges(player, header, status, body, content_range):
    client, _ = player
    response = client.get('/', headers={'Range': header})

    assert response.status_code == status
    assert response.headers.get('content-range') == content_range
    assert response.headers['accept-ranges'] == 'bytes'
    if body is not None:
        assert response.content == body
        assert int(response.headers['content-length']) == len(body)


def test_empty_file(player):
    client, path = player
    path.write_bytes(b'')

    full = client.get('/')
    ranged = client.get('/', headers={'Range': 'bytes=0-0'})

    assert full.status_code == 200 and full.content == b''
    assert full.headers['content-length'] == '0'
    assert ranged.status_code == 416 and ranged.headers['content-range'] == 'bytes */0'


def test_outside_library_and_missing_file_are_denied(player, tmp_path):
    client, path = player
    outside = tmp_path / 'outside.wav'
    outside.write_bytes(b'outside')
    with pytest.raises(Exception) as error:
        streaming.stream_file(str(outside), None)
    assert error.value.status_code == 404
    path.unlink()
    assert client.get('/').status_code == 404


def test_multiple_range_headers_are_ignored(player):
    client, _ = player
    response = client.get('/', headers=[('Range', 'bytes=0-0'), ('Range', 'bytes=2-3')])

    assert response.status_code == 200
    assert response.content == b'0123456789'


def test_range_unit_is_case_insensitive(player):
    client, _ = player
    response = client.get('/', headers={'Range': 'ByTeS=0-0'})

    assert response.status_code == 206
    assert response.content == b'0'


def test_stream_uses_open_file_after_path_changes(player, tmp_path, monkeypatch):
    from starlette.requests import Request
    _, path = player
    original = tmp_path / 'original.wav'
    original.write_bytes(b'original')
    real_open = Path.open
    handles = []

    def open_original(file_path, *args, **kwargs):
        handle = real_open(original, *args, **kwargs)
        handles.append(handle)
        return handle

    monkeypatch.setattr(Path, 'open', open_original)
    request = Request({'type': 'http', 'headers': []})
    response = streaming.stream_file(str(path), request)
    with real_open(path, 'wb') as changed:
        changed.write(b'replacement')

    import asyncio
    async def read():
        return b''.join([chunk async for chunk in response.body_iterator])

    assert asyncio.run(read()) == b'original'
    assert response.headers['content-length'] == '8'
    assert len(handles) == 1 and handles[0].closed


def test_unsatisfiable_range_closes_file(player, monkeypatch):
    from starlette.requests import Request
    _, path = player
    real_open = Path.open
    handles = []

    def capture(file_path, *args, **kwargs):
        handle = real_open(file_path, *args, **kwargs)
        handles.append(handle)
        return handle

    monkeypatch.setattr(Path, 'open', capture)
    request = Request({'type': 'http', 'headers': [(b'range', b'bytes=100-')]})
    with pytest.raises(Exception) as error:
        streaming.stream_file(str(path), request)
    assert error.value.status_code == 416
    assert handles[0].closed


def test_stream_closes_file_on_disconnect(player):
    import asyncio
    from starlette.requests import Request
    _, path = player
    scope = {'type': 'http', 'headers': [], 'asgi': {'spec_version': '2.4'}}
    response = streaming.stream_file(str(path), Request(scope))

    async def receive():
        return {'type': 'http.disconnect'}

    async def send(message):
        raise OSError('disconnected')

    with pytest.raises(Exception):
        asyncio.run(response(scope, receive, send))
    assert response.file.closed


def test_fifo_is_rejected_before_open(player, tmp_path, monkeypatch):
    import os
    if not hasattr(os, 'mkfifo'):
        pytest.skip('FIFO is not supported on this platform')
    _, path = player
    fifo = path.parent / 'fifo.wav'
    os.mkfifo(fifo)
    real_open = Path.open

    def reject_fifo(file_path, *args, **kwargs):
        assert file_path != fifo
        return real_open(file_path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', reject_fifo)
    with pytest.raises(Exception) as error:
        streaming.stream_file(str(fifo), None)
    assert error.value.status_code == 404
