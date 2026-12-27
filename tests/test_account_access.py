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
    with patch.object(Auth.keycloak_openid, 'certs', return_value={'keys': []}):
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


def test_stream_link_checks_issuing_user_on_each_request(client):
    from Authentication.StreamingToken import create_stream_token, tokens
    from fastapi.responses import PlainTextResponse
    test_client, sql = client
    class Connection:
        def __getattr__(self, name):
            return getattr(sql, name)

        def close(self):
            pass

    app.dependency_overrides[get_connection] = lambda: Connection()
    token = create_stream_token('user', 1)
    try:
        with patch.object(Auth.keycloak_admin, 'get_user', create=True, side_effect=[{'enabled': True}, {'enabled': False}]), \
             patch('api.routers.stream_router.music.get_track_file_path_by_id', return_value='unused'), \
             patch('api.routers.stream_router.stream_file', return_value=PlainTextResponse('audio')):
            first = test_client.get(f'/stream/play/1?token={token}')
            second = test_client.get(f'/stream/play/1?token={token}')
            third = test_client.get(f'/stream/play/1?token={token}')
        assert first.status_code == 200
        assert second.status_code == 403
        assert third.status_code == 401
    finally:
        tokens.clear()


def test_account_change_revokes_existing_streams(client):
    from Authentication.StreamingToken import create_stream_token, verify_stream_token
    from Users.UserManager import UserManager
    _, sql = client
    token = create_stream_token('user', 1)
    manager = UserManager(sql)
    manager.keycloak = __import__('unittest.mock', fromlist=['Mock']).Mock()
    manager.keycloak.get_user.side_effect = [{'enabled': True}, {'enabled': False}]
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.return_value = []

    manager.update_user('user', enabled=False)

    assert verify_stream_token(token, 1) is False
    assert not Users(sql).get_user_by_keycloak_id('user')['is_active']


def test_failed_activation_leaves_account_inactive(client):
    from Authentication.StreamingToken import create_stream_token, verify_stream_token
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    token = create_stream_token('user', 1)
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.return_value = {'enabled': True}
    manager.keycloak.update_user.side_effect = KeycloakError('private', response_code=503)

    with pytest.raises(Exception) as error:
        manager.update_user('user', enabled=True)

    assert error.value.status_code == 503
    assert not Users(sql).get_user_by_keycloak_id('user')['is_active']
    assert verify_stream_token(token, 1) is False


def test_sync_uses_actual_realm_and_client_roles(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_users.return_value = [
        {'id': 'user', 'username': 'name', 'enabled': True, 'realmRoles': []},
        {'id': 'other', 'username': 'other', 'enabled': True, 'realmRoles': ['admin']},
    ]
    manager.keycloak.get_client_id.return_value = 'client-id'
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.side_effect = [[{'name': 'admin'}], []]

    manager.sync_all_users()

    assert Users(sql).get_user_by_keycloak_id('user')['is_admin'] == 1
    assert Users(sql).get_user_by_keycloak_id('other')['is_admin'] == 0


def test_failed_role_lookup_does_not_remove_local_users(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_users.return_value = [{'id': 'other', 'username': 'other', 'enabled': True}]
    manager.keycloak.get_client_id.return_value = 'client-id'
    manager.keycloak.get_composite_realm_roles_of_user.side_effect = KeycloakError('private', response_code=503)

    with pytest.raises(Exception) as error:
        manager.sync_all_users()

    assert error.value.status_code == 503
    assert Users(sql).get_user_by_keycloak_id('user') is not None


def test_startup_rejects_sync_that_finishes_after_deadline():
    from unittest.mock import Mock
    from Authentication import Keycloak
    now = [0]
    users = Mock()
    users.sync_all_users.side_effect = lambda **kwargs: now.__setitem__(0, 121)

    with patch.object(Keycloak, 'keycloak_admin', Mock()), \
         patch.object(Keycloak, 'configure_basic_scope'), \
         patch.object(Keycloak, 'configure_lightweight_tokens'), \
         patch.object(Keycloak, 'configure_token_settings'), \
         patch.object(Keycloak.time, 'monotonic', side_effect=lambda: now[0]):
        with pytest.raises(RuntimeError):
            Keycloak.configure_keycloak(users)


def test_old_admin_token_loses_revoked_role(client):
    test_client, _ = client
    token = {'sub': 'user', 'realm_access': {'roles': ['admin']}}
    with patch.object(Auth.keycloak_openid, 'decode_token', return_value=token), \
         patch.object(Auth.keycloak_admin, 'get_user', create=True, return_value={'enabled': True}), \
         patch('Users.UserManager.UserManager._user_roles', return_value=set()):
        response = test_client.get('/users/', headers={'Authorization': 'Bearer value'})
    assert response.status_code == 403


def test_live_role_does_not_elevate_old_token(client):
    test_client, _ = client
    token = {'sub': 'user', 'realm_access': {'roles': ['manage']}}
    with patch.object(Auth.keycloak_openid, 'decode_token', return_value=token), \
         patch.object(Auth.keycloak_admin, 'get_user', create=True, return_value={'enabled': True}), \
         patch('Users.UserManager.UserManager._user_roles', return_value={'manage', 'admin'}):
        response = test_client.get('/users/', headers={'Authorization': 'Bearer value'})
    assert response.status_code == 403


def test_malformed_bearer_is_unauthorized_and_key_failure_unavailable(client):
    test_client, _ = client
    malformed = test_client.get('/queue/', headers={'Authorization': 'Bearer malformed'})
    with patch.object(Auth.keycloak_openid, 'certs', side_effect=KeycloakError('private', response_code=503)):
        unavailable = test_client.get('/queue/', headers={'Authorization': 'Bearer malformed'})
    assert malformed.status_code == 401
    assert unavailable.status_code == 503


def test_activation_without_local_user_requires_reconciliation(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.return_value = {'enabled': False}

    with pytest.raises(Exception) as error:
        manager.update_user('missing', enabled=True)

    assert error.value.status_code == 409
    manager.keycloak.update_user.assert_not_called()


def test_delete_failure_revokes_links_and_does_not_report_success(client):
    from Authentication.StreamingToken import create_stream_token, verify_stream_token
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.return_value = {'enabled': True}
    manager.local.delete_local_user = Mock(side_effect=sqlite3.OperationalError('private'))
    token = create_stream_token('user', 1)

    with pytest.raises(Exception) as error:
        manager.delete_user('user')

    assert error.value.status_code == 500
    assert verify_stream_token(token, 1) is False
    assert not Users(sql).get_user_by_keycloak_id('user')['is_active']


def test_failed_role_lookup_during_activation_stays_inactive(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.return_value = {'enabled': True}
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.side_effect = KeycloakError('private', response_code=503)

    with pytest.raises(Exception) as error:
        manager.update_user('user', enabled=True)

    assert error.value.status_code == 503
    assert not Users(sql).get_user_by_keycloak_id('user')['is_active']


def test_local_update_reports_missing_user(client):
    _, sql = client
    with pytest.raises(ValueError):
        Users(sql).update_local_user('missing', is_active=True)


def test_failed_activation_readback_preserves_local_block(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.side_effect = [{'enabled': False}, KeycloakError('private', response_code=503)]
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.return_value = []

    with pytest.raises(Exception) as error:
        manager.update_user('user', enabled=True)

    assert error.value.status_code == 503
    row = Users(sql).get_user_by_keycloak_id('user')
    assert not row['is_active'] and row['is_uncertain']


def test_mismatched_activation_readback_preserves_local_block(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.return_value = {'enabled': False}
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.return_value = []

    with pytest.raises(Exception) as error:
        manager.update_user('user', enabled=True)

    assert error.value.status_code == 502
    row = Users(sql).get_user_by_keycloak_id('user')
    assert not row['is_active'] and row['is_uncertain']


def test_profile_update_returns_provider_data(client):
    from Users.UserManager import UserManager
    from unittest.mock import Mock
    _, sql = client
    manager = UserManager(sql)
    manager.keycloak = Mock()
    manager.keycloak.get_user.side_effect = [{'username': 'name'}, {'username': 'updated'}]
    manager.keycloak.get_client_id.return_value = 'client'
    manager.keycloak.get_composite_realm_roles_of_user.return_value = []
    manager.keycloak.get_composite_client_roles_of_user.return_value = []

    assert manager.update_user('user', username='updated') == {'username': 'updated'}
