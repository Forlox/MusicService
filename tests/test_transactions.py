import sqlite3
import sys
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Playlist.Playlist import Playlist
from Queue.Queue import Queue


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'test.db'
        self.sql = sqlite3.connect(self.path)
        self.sql.execute('PRAGMA foreign_keys = ON')
        self.sql.executescript('''
            CREATE TABLE tracks (id INTEGER PRIMARY KEY);
            CREATE TABLE users (keycloak_id TEXT PRIMARY KEY);
            INSERT INTO tracks VALUES (1), (2), (3);
            INSERT INTO users VALUES ('owner');
        ''')
        self.queue = Queue(self.sql)
        self.playlist = Playlist(self.sql)
        self.queue.create_sql_tables()
        self.playlist.create_sql_tables()

    def tearDown(self):
        self.sql.close()
        self.directory.cleanup()

    def test_queue_replacement_rolls_back_after_an_insert(self):
        self.queue.create('owner', [3])
        self.sql.executescript('''
            CREATE TRIGGER fail_queue BEFORE INSERT ON queue_tracks
            WHEN NEW.track_id = 2 BEGIN SELECT RAISE(ABORT, 'failure'); END;
        ''')

        with self.assertRaises(sqlite3.IntegrityError):
            self.queue.create('owner', [1, 2])

        self.queue.add_tracks('other', [1])
        with closing(sqlite3.connect(self.path)) as check:
            tracks = check.execute('''
                SELECT track_id FROM queue_tracks JOIN playback_queue
                ON queue_tracks.queue_id = playback_queue.id
                WHERE user_id = 'owner' ORDER BY position
            ''').fetchall()
        self.assertEqual(tracks, [(3,)])

    def test_playlist_creation_rolls_back_after_an_insert(self):
        self.sql.executescript('''
            CREATE TRIGGER fail_playlist BEFORE INSERT ON playlist_tracks
            WHEN NEW.track_id = 2 BEGIN SELECT RAISE(ABORT, 'failure'); END;
        ''')

        with self.assertRaises(sqlite3.IntegrityError):
            self.playlist.create('failed', 'owner', [1, 2])

        self.playlist.create('saved', 'owner', [1])
        with closing(sqlite3.connect(self.path)) as check:
            playlists = check.execute('SELECT name FROM playlists').fetchall()
            tracks = check.execute('SELECT track_id FROM playlist_tracks').fetchall()
        self.assertEqual(playlists, [('saved',)])
        self.assertEqual(tracks, [(1,)])

    def test_new_queue_is_rolled_back_when_insert_fails(self):
        self.sql.executescript('''
            CREATE TRIGGER fail_queue BEFORE INSERT ON queue_tracks
            BEGIN SELECT RAISE(ABORT, 'failure'); END;
        ''')

        with self.assertRaises(sqlite3.IntegrityError):
            self.queue.create('owner', [1])

        with closing(sqlite3.connect(self.path)) as check:
            queues = check.execute('SELECT user_id FROM playback_queue').fetchall()
        self.assertEqual(queues, [])
