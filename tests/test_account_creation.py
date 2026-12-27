import logging
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from keycloak.exceptions import KeycloakError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Users.UserManager import UserManager


@pytest.fixture
def manager():
    sql = sqlite3.connect(':memory:')
    manager = UserManager(sql)
    manager.local.create_sql_tables()
    manager.keycloak = Mock()
    manager.keycloak.get_users.return_value = []
    manager.keycloak.create_user.return_value = 'id'
    yield manager
    sql.close()


def test_create_user_creates_disabled_account(manager):
    result = manager.create_user('name', 'secret12')

    assert result['id'] == 'id'
    assert result['enabled'] is False
    assert manager.local.get_user_by_keycloak_id('id') is not None
    manager.keycloak.set_user_password.assert_called_once_with('id', 'secret12', temporary=False)


def test_password_failure_removes_remote_account_without_exposing_error(manager, caplog):
    manager.keycloak.set_user_password.side_effect = KeycloakError('secret12 provider detail', response_code=503)

    with caplog.at_level(logging.ERROR), pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == 503
    assert 'secret12' not in str(error.value.detail) + caplog.text
    manager.keycloak.delete_user.assert_called_once_with('id')
    assert manager.local.get_user_by_keycloak_id('id') is None


def test_local_failure_compensates_remote(manager):
    manager.local.create_local_user = Mock(side_effect=sqlite3.OperationalError('private detail'))

    with pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == 500
    assert 'private detail' not in error.value.detail
    manager.keycloak.delete_user.assert_called_once_with('id')


def test_failed_compensation_reports_reconciliation(manager, caplog):
    manager.keycloak.set_user_password.side_effect = KeycloakError('secret12', response_code=503)
    manager.keycloak.delete_user.side_effect = KeycloakError('secret12', response_code=503)

    with pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == 502
    assert 'reconciliation' in error.value.detail
    assert 'secret12' not in caplog.text


@pytest.mark.parametrize(('code', 'status'), [(409, 409), (403, 403), (503, 503), (None, 503)])
def test_provider_error_mapping(manager, code, status):
    manager.keycloak.get_users.side_effect = KeycloakError('secret12', response_code=code)

    with pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == status
    assert 'secret12' not in error.value.detail


def test_provider_lookup_failure_keeps_local_user(manager):
    manager.local.create_local_user('id', 'name')
    manager.keycloak.get_user.side_effect = KeycloakError('private', response_code=503)

    with pytest.raises(HTTPException) as error:
        manager.sync_single_user('id')

    assert error.value.status_code == 503
    assert manager.local.get_user_by_keycloak_id('id') is not None


def test_missing_location_after_create_requires_reconciliation(manager, caplog):
    manager.keycloak.create_user.side_effect = KeyError('Location: secret12')

    with pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == 502
    assert 'reconciliation' in error.value.detail
    assert 'secret12' not in caplog.text
    manager.keycloak.delete_user.assert_not_called()
    manager.keycloak.set_user_password.assert_not_called()
    assert manager.local.get_user_by_keycloak_id('id') is None


def test_lost_create_response_requires_reconciliation(manager):
    manager.keycloak.create_user.side_effect = KeycloakError('private', response_code=503)

    with pytest.raises(HTTPException) as error:
        manager.create_user('name', 'secret12')

    assert error.value.status_code == 502
    assert 'reconciliation' in error.value.detail
    manager.keycloak.delete_user.assert_not_called()


def test_busy_local_creation_compensates_before_retryable_error(manager):
    error = sqlite3.OperationalError('database is locked')
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    manager.local.create_local_user = Mock(side_effect=error)

    with pytest.raises(HTTPException) as result:
        manager.create_user('name', 'secret12')

    assert result.value.status_code == 503
    manager.keycloak.delete_user.assert_called_once_with('id')
