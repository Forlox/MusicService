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
from Queue.Queue import Queue
from Playlist.Playlist import Playlist


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.music_dir = self.root / 'Music'
        self.connection = sqlite3.connect(self.root / 'test.db')
        self.manager = music.MusicManager(self.connection)
        self.manager.db.create_sql_tables()
        Queue(self.connection).create_sql_tables()
        Playlist(self.connection).create_sql_tables()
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

    def test_delete_rolls_back_file_on_sql_failure(self):
        self.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
        destination = self.music_dir / 'Artist' / 'first.wav'
        self.connection.executescript("""
            CREATE TRIGGER reject_delete BEFORE DELETE ON tracks
            BEGIN SELECT RAISE(ABORT, 'failure'); END;
        """)

        result = self.manager.delete_track(1)

        self.assertFalse(result)
        self.assertEqual(destination.read_bytes(), b'original')
        self.assertEqual(self.connection.execute('SELECT count(*) FROM tracks').fetchone()[0], 1)

    def test_delete_removes_file_and_row(self):
        self.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
        destination = self.music_dir / 'Artist' / 'first.wav'

        result = self.manager.delete_track(1)

        self.assertTrue(result)
        self.assertFalse(destination.exists())
        self.assertEqual(self.connection.execute('SELECT count(*) FROM tracks').fetchone()[0], 0)
        self.assertEqual(list((self.root / '.music-staging').iterdir()), [])

    def test_scan_reconciles_one_missing_path(self):
        self.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
        destination = self.music_dir / 'Artist' / 'first.wav'
        moved = destination.with_name('moved.wav')
        destination.rename(moved)
        track = dict(title='Title', author='Artist', album=None, year=None,
                     file_path=str(moved), length=3)

        self.manager.organize_files()
        result = False

        self.assertFalse(result)
        self.assertEqual(self.connection.execute('SELECT id, file_path FROM tracks').fetchall(), [(1, str(moved))])

    def test_recover_interrupted_deletion(self):
        import json
        self.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
        destination = self.music_dir / 'Artist' / 'first.wav'
        staging = self.root / '.music-staging'
        staged = staging / 'interrupted.tmp'
        journal = staging / 'interrupted.json'
        journal.write_text(json.dumps({'operation': 'delete', 'destination': str(destination)}), encoding='utf-8')
        destination.rename(staged)

        self.manager.recover_files()

        self.assertEqual(destination.read_bytes(), b'original')
        self.assertFalse(staged.exists())
        self.assertFalse(journal.exists())

    def test_recover_interrupted_upload(self):
        import json
        import os
        staging = self.root / '.music-staging'
        staging.mkdir()
        staged = staging / 'interrupted.tmp'
        journal = staging / 'interrupted.json'
        destination = self.music_dir / 'first.wav'
        destination.parent.mkdir()
        staged.write_bytes(b'upload')
        journal.write_text(json.dumps({'operation': 'upload', 'destination': str(destination)}), encoding='utf-8')
        os.link(staged, destination)

        self.manager.recover_files()

        self.assertFalse(destination.exists())
        self.assertFalse(staged.exists())
        self.assertFalse(journal.exists())

    def test_scan_leaves_ambiguous_missing_path_unchanged(self):
        self.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
        destination = self.music_dir / 'Artist' / 'first.wav'
        destination.rename(destination.with_name('one.wav'))
        destination.with_name('two.wav').write_bytes(b'another')

        self.manager.organize_files()

        self.assertEqual(self.connection.execute('SELECT file_path FROM tracks').fetchone()[0], str(destination))
        self.assertEqual(destination.with_name('one.wav').read_bytes(), b'original')
        self.assertEqual(destination.with_name('two.wav').read_bytes(), b'another')

    def test_scan_holds_write_lock_while_processing(self):
        self.music_dir.mkdir()
        (self.music_dir / 'first.wav').write_bytes(b'music')
        other = sqlite3.connect(self.root / 'test.db', timeout=0)

        process = self.manager.file_manager.process
        locks = []

        def checked(*args, **kwargs):
            with self.assertRaises(sqlite3.OperationalError):
                other.execute('BEGIN IMMEDIATE')
            locks.append(True)
            return process(*args, **kwargs)

        with patch.object(self.manager.file_manager, 'process', side_effect=checked):
            self.manager.organize_files()

        other.close()
        self.assertTrue(locks)
