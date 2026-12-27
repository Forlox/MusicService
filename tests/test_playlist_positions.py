import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Database import repair_positions
from Playlist.Playlist import Playlist
from Playlist import interface


@pytest.fixture
def playlist():
    sql = sqlite3.connect(':memory:')
    sql.row_factory = sqlite3.Row
    sql.execute('PRAGMA foreign_keys = ON')
    sql.executescript('''
        CREATE TABLE tracks (id INTEGER PRIMARY KEY, title TEXT, author TEXT, album TEXT, year TEXT, length INTEGER);
        CREATE TABLE users (keycloak_id TEXT PRIMARY KEY, login TEXT);
        INSERT INTO tracks (id) VALUES (1), (2), (3);
        INSERT INTO users VALUES ('first', 'First'), ('second', 'Second');
    ''')
    playlist = Playlist(sql)
    playlist.create_sql_tables()
    yield playlist
    sql.close()


def test_create_and_add_keep_first_duplicate_without_gaps(playlist):
    playlist_id, missing = playlist.create('name', 'first', [1, 99, 1, 2, 0])
    added, missing_more = playlist.add_tracks(playlist_id, [2, 3, 98])

    assert missing == [99, 0]
    assert (added, missing_more) == (1, [98])
    assert [(row['id'], row['position']) for row in interface.track_list(playlist.sql, playlist_id)] == [(1, 0), (2, 1), (3, 2)]


def test_repair_uses_position_and_track_id_as_tiebreaker(playlist):
    playlist_id, _ = playlist.create('name', 'first', [3, 2, 1])
    playlist.sql.execute('UPDATE playlist_tracks SET position = 4 WHERE playlist_id = ?', (playlist_id,))
    playlist.sql.execute("UPDATE playlist_tracks SET added_at = CASE track_id WHEN 3 THEN '2020-01-01' WHEN 2 THEN '2021-01-01' ELSE '2022-01-01' END")
    playlist.sql.commit()

    assert [row['id'] for row in interface.track_list(playlist.sql, playlist_id)] == [3, 2, 1]
    repair_positions(playlist.sql, 'playlist_tracks', 'playlist_id', 'added_at, track_id')
    playlist.sql.commit()

    assert [(row['id'], row['position']) for row in interface.track_list(playlist.sql, playlist_id)] == [(3, 0), (2, 1), (1, 2)]


def test_list_filters_owners_before_fetching_logins(playlist):
    playlist.create('one', 'first', [1])
    playlist.create('two', 'second', [2])
    user = {'sub': 'first', 'realm_access': {'roles': []}}
    get_logins = interface._get_logins

    with patch.object(interface, '_get_logins', wraps=get_logins) as logins:
        result = interface.list_playlists(playlist.sql, user)

    assert [row['name'] for row in result] == ['one']
    assert logins.call_args.args[1] == ['first']
    with pytest.raises(HTTPException) as error:
        interface.check_owner_permission(playlist.sql, 2, user)
    assert error.value.status_code == 403


def test_owner_reassignment_keeps_other_owner(playlist):
    playlist_id, _ = playlist.create('name', 'first', [])
    playlist.add_owner(playlist_id, 'second')

    playlist.set_main_owner(playlist_id, 'second')

    assert playlist.get_owners(playlist_id) == ['second', 'first']


def test_remove_repairs_old_gaps(playlist):
    playlist_id, _ = playlist.create('name', 'first', [1, 2, 3])
    playlist.sql.execute('UPDATE playlist_tracks SET position = position * 2')
    playlist.sql.commit()

    assert playlist.remove_track(playlist_id, 2)
    assert [(row['id'], row['position']) for row in interface.track_list(playlist.sql, playlist_id)] == [(1, 0), (3, 1)]


def test_repair_does_not_change_another_playlist(playlist):
    first, _ = playlist.create('first', 'first', [1, 2])
    second, _ = playlist.create('second', 'second', [1, 2])
    playlist.sql.execute('UPDATE playlist_tracks SET position = position + 5')
    playlist.sql.commit()

    playlist.add_tracks(first, [3])

    rows = playlist.sql.execute('SELECT position FROM playlist_tracks WHERE playlist_id = ? ORDER BY position', (second,)).fetchall()
    assert [row[0] for row in rows] == [5, 6]
