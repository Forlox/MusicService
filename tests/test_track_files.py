import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files
from MusicManager import MusicManager as music


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.music_dir = self.root / 'Music'
        self.connection = sqlite3.connect(self.root / 'test.db')
        self.manager = music.MusicManager(self.connection)
        self.manager.db.create_sql_tables()
        self.music_patch = patch.object(music, 'MUSIC_DIR', self.music_dir)
        self.file_patch = patch.object(files, 'MUSIC_DIR', self.music_dir)
        self.metadata_patch = patch.object(files, 'get_metadata', return_value=SimpleNamespace(
            tags={'artist': ['Artist'], 'title': ['Title']}, info=SimpleNamespace(length=3)))
        self.music_patch.start()
        self.file_patch.start()
        self.metadata_patch.start()

    def tearDown(self):
        self.metadata_patch.stop()
        self.file_patch.stop()
        self.music_patch.stop()
        self.connection.close()
        self.directory.cleanup()

    def test_duplicate_preserves_original_file_and_duration(self):
        self.assertEqual(self.manager.upload_file(io.BytesIO(b'original'), 'first.wav'), 'added')
        destination = self.music_dir / 'Artist' / 'first.wav'

        result = self.manager.upload_file(io.BytesIO(b'duplicate'), 'second.wav')

        self.assertEqual(result, 'duplicate')
        self.assertEqual(destination.read_bytes(), b'original')
        self.assertFalse((destination.parent / 'second.wav').exists())
        self.assertEqual(self.connection.execute('SELECT length FROM tracks').fetchall(), [(3,)])

    def test_sql_failure_removes_published_file(self):
        self.connection.executescript("""
            CREATE TRIGGER reject_track BEFORE INSERT ON tracks
            BEGIN SELECT RAISE(ABORT, 'failure'); END;
        """)

        with self.assertRaises(sqlite3.IntegrityError):
            self.manager.upload_file(io.BytesIO(b'music'), 'first.wav')

        self.assertFalse((self.music_dir / 'Artist' / 'first.wav').exists())
        self.assertEqual(list((self.root / '.music-staging').iterdir()), [])

    def test_collision_preserves_existing_file(self):
        destination = self.music_dir / 'Artist' / 'first.wav'
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b'existing')

        result = self.manager.upload_file(io.BytesIO(b'new'), 'first.wav')

        self.assertEqual(result, 'collision')
        self.assertEqual(destination.read_bytes(), b'existing')
        self.assertEqual(self.connection.execute('SELECT count(*) FROM tracks').fetchone()[0], 0)
