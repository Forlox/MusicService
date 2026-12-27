import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from keycloak.exceptions import KeycloakError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from api.api import app
from Database import get_connection
from Users.Users import Users
from Authentication import Auth
from Users import interface


@pytest.fixture
def client():
    sql = sqlite3.connect(':memory:', check_same_thread=False)
    sql.row_factory = sqlite3.Row
    Users(sql).create_sql_tables()
    Users(sql).create_local_user('user', 'name', is_active=True)
    app.dependency_overrides[get_connection] = lambda: sql
    yield TestClient(app), sql
    app.dependency_overrides.clear()
    sql.close()


def test_active_status_checked_once_for_authenticated_route(client):
    test_client, _ = client
    token = {'sub': 'user', 'realm_access': {'roles': []}}
    with patch.object(Auth.keycloak_openid, 'decode_token', return_value=token) as decode, \
         patch.object(Auth.keycloak_admin, 'get_user', create=True, return_value={'enabled': True}) as get_user, \
         patch('api.routers.tracks_router.music.get_track_list', return_value=[]):
        response = test_client.get('/tracks/', headers={'Authorization': 'Bearer value'})

    assert response.status_code == 200
    assert decode.call_count == 1
    assert get_user.call_count == 1


@pytest.mark.parametrize('remote', [{'enabled': False}, {}, None])
def test_disabled_remote_account_denied(client, remote):
    test_client, _ = client
    with patch.object(Auth.keycloak_openid, 'decode_token', return_value={'sub': 'user'}), \
         patch.object(Auth.keycloak_admin, 'get_user', create=True, return_value=remote):
        response = test_client.get('/queue/', headers={'Authorization': 'Bearer value'})
    assert response.status_code == 403


def test_provider_outage_denies_account(client):
    test_client, _ = client
    with patch.object(Auth.keycloak_openid, 'decode_token', return_value={'sub': 'user'}), \
         patch.object(Auth.keycloak_admin, 'get_user', create=True, side_effect=KeycloakError('private', response_code=503)):
        response = test_client.get('/queue/', headers={'Authorization': 'Bearer value'})
    assert response.status_code == 503


def test_client_admin_and_only_admin_can_change_enabled(client):
    _, sql = client
    ordinary = {'sub': 'user', 'realm_access': {'roles': []}}
    admin = {'sub': 'other', 'resource_access': {Auth.KEYCLOAK_CLIENT_ID: {'roles': ['admin']}}}
    with pytest.raises(Exception) as error:
        interface.update_user(sql, 'user', ordinary, enabled=True)
    assert error.value.status_code == 403
    with patch('Users.interface.UserManager.update_user', return_value={'enabled': False}) as update:
        assert interface.set_active(sql, 'user', admin, False) == {'enabled': False}
    update.assert_called_once_with('user', enabled=False)
