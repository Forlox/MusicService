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
