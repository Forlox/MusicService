import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from api.api import app
from Authentication.Auth import get_current_user
from Database import get_connection


@pytest.fixture
def catalog():
    sql = sqlite3.connect(':memory:', check_same_thread=False)
    sql.row_factory = sqlite3.Row
    sql.executescript('''
        CREATE TABLE tracks (id INTEGER PRIMARY KEY, title TEXT, author TEXT, album TEXT, year TEXT);
        INSERT INTO tracks VALUES (1, 'Ночной поезд', 'Исполнитель', 'Альбом', '2020');
        INSERT INTO tracks VALUES (2, 'День', 'Другой', 'Альбом', '2021');
    ''')
    app.dependency_overrides[get_connection] = lambda: sql
    app.dependency_overrides[get_current_user] = lambda: {'sub': 'user'}
    yield TestClient(app), sql
    app.dependency_overrides.clear()
    sql.close()


def test_catalog_filters_and_missing_item(catalog):
    client, _ = catalog

    album = client.get('/tracks/album', params={'album': 'Альбом', 'author': 'Исполнитель'})
    author = client.get('/tracks/author', params={'author': 'Другой'})
    empty = client.get('/tracks/author', params={'author': 'Нет'})
    missing = client.get('/tracks/99')
    invalid = client.get('/tracks/author')

    assert [row['id'] for row in album.json()] == [1]
    assert [row['id'] for row in author.json()] == [2]
    assert empty.status_code == 200 and empty.json() == []
    assert missing.status_code == 404
    assert invalid.status_code == 422
