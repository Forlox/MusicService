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


def test_unicode_search_matches_all_words_across_fields(catalog):
    client, _ = catalog

    lower = client.get('/tracks/search', params={'query': 'ночной исполнитель'})
    upper = client.get('/tracks/search', params={'query': 'НОЧНОЙ ИСПОЛНИТЕЛЬ'})
    mixed = client.get('/tracks/search', params={'query': 'поезд 2020'})
    no_match = client.get('/tracks/search', params={'query': 'поезд 2021'})
    empty = client.get('/tracks/search', params={'query': '___'})

    assert [row['id'] for row in lower.json()] == [1]
    assert upper.json() == lower.json()
    assert [row['id'] for row in mixed.json()] == [1]
    assert no_match.json() == []
    assert empty.json() == []


def test_search_first_page_limits_results_without_count(catalog):
    from MusicManager.interface import search_tracks
    _, sql = catalog
    sql.executemany('INSERT INTO tracks (id, title) VALUES (?, ?)', [(i, f'Альфа {i}') for i in range(3, 63)])
    statements = []
    sql.set_trace_callback(statements.append)

    results = search_tracks(sql, 'АЛЬФА')

    assert len(results) == 50
    assert not any('COUNT(' in statement.upper() for statement in statements)
    assert len(search_tracks(sql, 'альфа', page=2)) == 10


def test_catalog_error_does_not_expose_details(catalog, caplog):
    from unittest.mock import patch
    client, _ = catalog

    with patch('api.routers.tracks_router.music.get_tracks_by_author', side_effect=sqlite3.OperationalError('private database detail')):
        response = client.get('/tracks/author', params={'author': 'Другой'})

    assert response.status_code == 500
    assert response.json()['detail'] == 'Catalog error'
    assert 'private database detail' not in response.text + caplog.text


def test_out_of_range_sqlite_id_is_not_found(catalog):
    client, _ = catalog

    assert client.get('/tracks/9223372036854775808').status_code == 404
    assert client.get('/tracks/-9223372036854775809').status_code == 404


def test_search_handles_many_words(catalog):
    client, _ = catalog

    response = client.get('/tracks/search', params={'query': ' '.join(['ночной'] * 1050)})
    missing = client.get('/tracks/search', params={'query': ' '.join(['ночной'] * 1050 + ['несовпадение'])})

    assert response.status_code == 200
    assert [row['id'] for row in response.json()] == [1]
    assert missing.status_code == 200 and missing.json() == []
