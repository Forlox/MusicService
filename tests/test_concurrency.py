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


def test_failed_deactivation_cannot_be_undone_by_concurrent_sync(tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from unittest.mock import Mock
    from keycloak.exceptions import KeycloakError
    from Users.Users import Users
    from Users.UserManager import UserManager

    path = tmp_path / 'accounts.db'
    first = sqlite3.connect(path, check_same_thread=False)
    second = sqlite3.connect(path, check_same_thread=False)
    first.row_factory = second.row_factory = sqlite3.Row
    Users(first).create_sql_tables()
    Users(first).create_local_user('user', 'name', is_active=True)
    update = UserManager(first)
    sync = UserManager(second)
    update.keycloak = Mock()
    sync.keycloak = Mock()
    update.keycloak.get_user.return_value = {'enabled': True}
    sync.keycloak.get_users.return_value = [{'id': 'user', 'username': 'name', 'enabled': True}]
    sync.keycloak.get_client_id.return_value = 'client'
    sync.keycloak.get_composite_realm_roles_of_user.return_value = []
    sync.keycloak.get_composite_client_roles_of_user.return_value = []
    started = Event()
    release = Event()

    def fail_update(*args):
        started.set()
        assert release.wait(5)
        raise KeycloakError('failure', response_code=503)

    update.keycloak.update_user.side_effect = fail_update
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            changing = pool.submit(update.update_user, 'user', enabled=False)
            assert started.wait(2)
            syncing = pool.submit(sync.sync_all_users)
            release.set()
            try:
                changing.result(timeout=5)
                assert False
            except Exception as error:
                assert error.status_code == 503
            syncing.result(timeout=5)
        row = Users(second).get_user_by_keycloak_id('user')
        assert not row['is_active']
        assert row['is_uncertain']
    finally:
        release.set()
        first.close()
        second.close()


def test_stream_closes_database_before_starting_response():
    from unittest.mock import Mock
    from api.routers import stream_router
    sql = Mock()

    def stream(path, request):
        sql.close.assert_called_once()
        return 'response'

    with patch.object(stream_router, 'verify_stream_token', return_value={'user_id': 'user'}), \
         patch.object(stream_router, 'check_active_user'), \
         patch.object(stream_router.music, 'get_track_file_path_by_id', return_value='path'), \
         patch.object(stream_router, 'stream_file', side_effect=stream):
        result = stream_router.play_stream(1, Mock(), 'token', sql)
    assert result == 'response'


def test_revoke_happens_after_local_deactivation(tmp_path):
    import sqlite3
    from unittest.mock import Mock
    from Users.Users import Users
    from Users import UserManager as managers
    from Authentication.StreamingToken import user_generation, create_stream_token

    path = tmp_path / 'accounts.db'
    writer = sqlite3.connect(path)
    reader = sqlite3.connect(path)
    writer.row_factory = reader.row_factory = sqlite3.Row
    Users(writer).create_sql_tables()
    Users(writer).create_local_user('user', 'name', is_active=True)
    manager = managers.UserManager(writer)
    manager.keycloak = Mock()
    manager.keycloak.get_user.side_effect = [{'enabled': True}, {'enabled': False}]
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.return_value = []
    generation = user_generation('user')
    revoke = managers.revoke_user_tokens

    def checked(user_id):
        assert not Users(reader).get_user_by_keycloak_id(user_id)['is_active']
        revoke(user_id)

    try:
        with patch.object(managers, 'revoke_user_tokens', side_effect=checked):
            manager.update_user('user', enabled=False)
        assert create_stream_token('user', 1, generation=generation) is None
    finally:
        writer.close()
        reader.close()


def test_admin_role_retry_reconciles_after_database_lock(tmp_path):
    import sqlite3
    import pytest
    from unittest.mock import Mock
    from fastapi import HTTPException
    from Users.Users import Users
    from Users.UserManager import UserManager

    path = tmp_path / 'accounts.db'
    connection = sqlite3.connect(path, timeout=0)
    blocker = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    Users(connection).create_sql_tables()
    Users(connection).create_local_user('user', 'name', is_active=True)
    manager = UserManager(connection)
    manager.keycloak = Mock()
    roles = []
    manager.keycloak.get_realm_roles.return_value = [{'name': 'admin'}]
    manager.keycloak.get_realm_roles_of_user.side_effect = lambda _: list(roles)
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.side_effect = lambda _: list(roles)
    manager.keycloak.get_composite_client_roles_of_user.return_value = []
    manager.keycloak.assign_realm_roles.side_effect = lambda **kwargs: roles.append({'name': 'admin'})
    manager.keycloak.delete_realm_roles_of_user.side_effect = lambda **kwargs: roles.clear()

    try:
        blocker.execute('BEGIN IMMEDIATE')
        with pytest.raises(HTTPException) as error:
            manager.assign_role('user', 'admin')
        assert error.value.status_code == 503
        blocker.rollback()
        assert manager.assign_role('user', 'admin') == 'already'
        assert Users(connection).get_user_by_keycloak_id('user')['is_admin'] == 1

        blocker.execute('BEGIN IMMEDIATE')
        with pytest.raises(HTTPException) as error:
            manager.remove_role('user', 'admin')
        assert error.value.status_code == 503
        blocker.rollback()
        assert manager.remove_role('user', 'admin') == 'already'
        assert Users(connection).get_user_by_keycloak_id('user')['is_admin'] == 0
    finally:
        blocker.close()
        connection.close()


def test_user_creation_and_sync_do_not_lose_local_user(tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from unittest.mock import Mock
    from Users.Users import Users
    from Users.UserManager import UserManager

    path = tmp_path / 'users.db'
    first = sqlite3.connect(path, check_same_thread=False)
    second = sqlite3.connect(path, check_same_thread=False)
    first.row_factory = second.row_factory = sqlite3.Row
    Users(first).create_sql_tables()
    sync = UserManager(first)
    create = UserManager(second)
    sync.keycloak = Mock()
    create.keycloak = Mock()
    snapshot = Event()
    release = Event()
    created = Event()
    sync.keycloak.get_users.return_value = []

    def get_client_id(*args):
        snapshot.set()
        assert release.wait(5)
        return 'client'

    sync.keycloak.get_client_id.side_effect = get_client_id
    create.keycloak.get_users.return_value = []
    create.keycloak.create_user.return_value = 'new-user'

    def create_user():
        try:
            return create.create_user('name', 'password')
        finally:
            created.set()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            syncing = pool.submit(sync.sync_all_users)
            assert snapshot.wait(2)
            creating = pool.submit(create_user)
            created.wait(0.3)
            release.set()
            syncing.result(timeout=5)
            creating.result(timeout=5)
        assert Users(first).get_user_by_keycloak_id('new-user') is not None
    finally:
        release.set()
        first.close()
        second.close()
