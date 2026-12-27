import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from api.api import app
from Database import get_connection
from Authentication.Auth import get_admin_user


def test_create_user_accepts_json_only():
    app.dependency_overrides[get_admin_user] = lambda: {'sub': 'admin'}
    app.dependency_overrides[get_connection] = lambda: None
    try:
        client = TestClient(app, raise_server_exceptions=True)
        with patch('api.routers.users_router.users.create_new_user', return_value={'id': 'new'}) as create:
            response = client.post('/users/', json={'username': 'name', 'password': 'secret12'})
            query = client.post('/users/?username=name&password=secret12')
            mixed = client.post('/users/?password=secret12', json={'username': 'name', 'password': 'secret12'})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert query.status_code == 422
    assert mixed.status_code == 400
    assert create.call_count == 1


def test_invalid_user_body_does_not_echo_password():
    app.dependency_overrides[get_admin_user] = lambda: {'sub': 'admin'}
    app.dependency_overrides[get_connection] = lambda: None
    try:
        client = TestClient(app)
        responses = [
            client.post('/users/', json={'password': 'secret12'}),
            client.post('/users/', json={'username': 'name', 'password': {'secret12': 'value'}}),
            client.post('/users/', content='{"username":"name","password":"secret12"', headers={'content-type': 'application/json'}),
        ]
    finally:
        app.dependency_overrides.clear()

    for response in responses:
        assert response.status_code == 422
        assert 'secret12' not in response.text
        assert all('input' not in item and 'ctx' not in item for item in response.json()['detail'])


def test_login_rejects_malformed_provider_responses_without_leaking(caplog):
    client = TestClient(app)
    for value in (b'raw-secret', [], {}, {'access_token': ''}, {'access_token': 123}):
        with patch('api.api.keycloak_openid.token', return_value=value):
            response = client.post('/token', auth=('name', 'password'))
        assert response.status_code == 502
        assert 'raw-secret' not in response.text

    with patch('api.api.keycloak_openid.token', side_effect=TypeError('raw-secret')):
        response = client.post('/token', auth=('name', 'password'))
    assert response.status_code == 502
    assert 'raw-secret' not in response.text + caplog.text


def test_invalid_grant_from_sdk_is_unauthorized(caplog):
    from unittest.mock import Mock
    from keycloak.exceptions import KeycloakPostError, raise_error_from_response
    import pytest

    client = TestClient(app)
    for body, expected in [
        (b'{"error":"invalid_grant","error_description":"secret provider text"}', 401),
        (b'{"error":"invalid_client","error_description":"secret provider text"}', 503),
        (b'not-json-secret', 503),
    ]:
        provider_response = Mock(status_code=400, content=body)
        import json
        provider_response.json.side_effect = lambda body=body: json.loads(body)
        with pytest.raises(KeycloakPostError) as sdk_error:
            raise_error_from_response(provider_response, KeycloakPostError)
        with patch('api.api.keycloak_openid.token', side_effect=sdk_error.value):
            response = client.post('/token', auth=('name', 'password'))
        assert response.status_code == expected
        assert 'secret' not in response.text
    assert 'secret' not in caplog.text
