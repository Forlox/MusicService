import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Playlist.Playlist import Playlist
from Queue.Queue import Queue


@pytest.fixture
def state(tmp_path):
    path = tmp_path / 'test.db'
    sql = sqlite3.connect(path)
    sql.execute('PRAGMA foreign_keys = ON')
    sql.executescript('''
        CREATE TABLE tracks (id INTEGER PRIMARY KEY);
        CREATE TABLE users (keycloak_id TEXT PRIMARY KEY);
        INSERT INTO tracks VALUES (1), (2), (3);
        INSERT INTO users VALUES ('owner');
    ''')
    queue = Queue(sql)
    playlist = Playlist(sql)
    queue.create_sql_tables()
    playlist.create_sql_tables()
    yield SimpleNamespace(path=path, sql=sql, queue=queue, playlist=playlist)
    sql.close()


def test_queue_replacement_rolls_back_after_an_insert(state):
    state.queue.create('owner', [3])
    state.sql.executescript('''
        CREATE TRIGGER fail_queue BEFORE INSERT ON queue_tracks
        WHEN NEW.track_id = 2 BEGIN SELECT RAISE(ABORT, 'failure'); END;
    ''')

    with pytest.raises(sqlite3.IntegrityError):
        state.queue.create('owner', [1, 2])

    state.queue.add_tracks('other', [1])
    with closing(sqlite3.connect(state.path)) as check:
        tracks = check.execute('''
            SELECT track_id FROM queue_tracks JOIN playback_queue
            ON queue_tracks.queue_id = playback_queue.id
            WHERE user_id = 'owner' ORDER BY position
        ''').fetchall()
    assert tracks == [(3,)]


def test_playlist_creation_rolls_back_after_an_insert(state):
    state.sql.executescript('''
        CREATE TRIGGER fail_playlist BEFORE INSERT ON playlist_tracks
        WHEN NEW.track_id = 2 BEGIN SELECT RAISE(ABORT, 'failure'); END;
    ''')

    with pytest.raises(sqlite3.IntegrityError):
        state.playlist.create('failed', 'owner', [1, 2])

    state.playlist.create('saved', 'owner', [1])
    with closing(sqlite3.connect(state.path)) as check:
        playlists = check.execute('SELECT name FROM playlists').fetchall()
        tracks = check.execute('SELECT track_id FROM playlist_tracks').fetchall()
    assert playlists == [('saved',)]
    assert tracks == [(1,)]


def test_new_queue_is_rolled_back_when_insert_fails(state):
    state.sql.executescript('''
        CREATE TRIGGER fail_queue BEFORE INSERT ON queue_tracks
        BEGIN SELECT RAISE(ABORT, 'failure'); END;
    ''')

    with pytest.raises(sqlite3.IntegrityError):
        state.queue.create('owner', [1])

    with closing(sqlite3.connect(state.path)) as check:
        queues = check.execute('SELECT user_id FROM playback_queue').fetchall()
    assert queues == []
