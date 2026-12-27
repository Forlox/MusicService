import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Authentication import Auth


def test_keycloak_clients_are_isolated_between_threads():
    barrier = Barrier(2)
    admin = Auth.AdminClient()
    openid = Auth.OpenIDClient()

    def get_clients():
        first = (admin.identity, openid.identity)
        barrier.wait()
        assert first == (admin.identity, openid.identity)
        return first

    class Client:
        def __init__(self, **kwargs):
            self.identity = object()

    with patch.object(Auth, 'KeycloakAdmin', Client), patch.object(Auth, 'KeycloakOpenID', Client):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: get_clients(), range(2)))

    assert first[0] is not second[0]
    assert first[1] is not second[1]


def test_login_does_not_block_independent_request():
    import asyncio
    from threading import Event
    import httpx
    from fastapi import FastAPI
    from api.api import get_token, keycloak_openid

    started = Event()
    release = Event()
    application = FastAPI()
    application.add_api_route('/token', get_token, methods=['POST'])

    @application.get('/check')
    async def check():
        return {'ok': True}

    def slow_login(**kwargs):
        started.set()
        assert release.wait(5)
        return {'access_token': 'token'}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url='http://test') as client:
            task = asyncio.create_task(client.post('/token', auth=('name', 'password')))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                response = await asyncio.wait_for(client.get('/check'), 2)
                assert response.json() == {'ok': True}
            finally:
                release.set()
            assert (await task).status_code == 200

    with patch.object(keycloak_openid, 'token', side_effect=slow_login):
        asyncio.run(run())


def test_locked_database_returns_retryable_response(tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient
    from api.api import app
    from Database import get_connection
    from Authentication.Auth import get_current_user
    from Queue.Queue import Queue

    path = tmp_path / 'database.db'
    first = sqlite3.connect(path, check_same_thread=False)
    second = sqlite3.connect(path, timeout=0, check_same_thread=False)
    first.execute('CREATE TABLE tracks (id INTEGER PRIMARY KEY)')
    Queue(first).create_sql_tables()
    first.execute('BEGIN IMMEDIATE')
    app.dependency_overrides[get_connection] = lambda: second
    app.dependency_overrides[get_current_user] = lambda: {'sub': 'user'}
    try:
        response = TestClient(app).post('/queue/', json=[])
    finally:
        app.dependency_overrides.clear()
        first.rollback()
        first.close()
        second.close()

    assert response.status_code == 503
    assert response.headers['retry-after'] == '1'


def test_issuance_rejects_revocation_after_authentication():
    from Authentication.StreamingToken import user_generation, revoke_user_tokens, create_stream_token
    generation = user_generation('race')
    revoke_user_tokens('race')

    assert create_stream_token('race', 1, generation=generation) is None
