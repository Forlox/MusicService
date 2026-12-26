import sys
import sqlite3
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mutagen.id3 import TALB, TDRC, TIT2, TPE1
from mutagen.wave import WAVE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files
from MusicManager.MusicManager import Music_DB_Manager


class FolderTests(unittest.TestCase):
    def test_safe_components(self):
        names = ('Album: <live>', 'Исполнитель. ', '..')

        safe = [files.safe_folder(name) for name in names]

        self.assertEqual(safe, ['Album_ _live_', 'Исполнитель', 'Unknown'])

    def test_reserved_names(self):
        names = ('CON.txt', 'COM¹', 'CONIN$', 'CONOUT$')

        safe = [files.safe_folder(name) for name in names]

        self.assertEqual(safe, ['_' + name for name in names])

    def test_folder_length_uses_utf16(self):
        clef = '\N{MUSICAL SYMBOL G CLEF}'
        name = 'a' + clef + 'b'

        shortened = files.safe_folder(name, 2)

        self.assertEqual(shortened, 'a')
        self.assertEqual(files.utf16_length(name), 4)
        self.assertEqual(len(files.safe_folder('a' * 150)), 100)

    def test_existing_path_updates_metadata_without_changing_id(self):
        manager = Music_DB_Manager.__new__(Music_DB_Manager)
        connection = sqlite3.connect(':memory:')
        patcher = patch('MusicManager.MusicManager.Database.sql_connect', return_value=connection)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(connection.close)
        manager.create_sql_tables()
        old = dict(title='Unknown', author='Unknown', album=None, year=None,
                   file_path='song.wav', length=1)
        manager.add_track(old)
        track = dict(old, title='song')

        manager.add_track(track)
        manager.add_track(track)
        manager.add_track(dict(track, file_path='other.wav', length=9))

        rows = manager.sql.execute('SELECT id, title, file_path, length FROM tracks').fetchall()
        self.assertEqual(rows, [(1, 'song', 'song.wav', 1)])

    def test_scan_skips_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / 'original.flac'
            original.write_bytes(b'music')
            link = root / 'link.flac'
            try:
                link.symlink_to(original)
            except OSError:
                self.skipTest('Creating symlinks is unavailable')

            found = files.scan(root)

            self.assertEqual(found, [original])

    def test_moves_and_scans_twice_without_changing_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            track = root / 'song.flac'
            track.write_bytes(b'music')
            tags = {'artist': ['Исполнитель.'], 'album': ['Album: <live>'], 'title': ['Song']}
            metadata = SimpleNamespace(tags=tags, info=SimpleNamespace(length=3))
            manager = files.FileManager()

            with patch.object(files, 'MUSIC_DIR', root), patch.object(files, 'get_metadata', return_value=metadata):
                first = list(manager.run())
                second = list(manager.run())

            destination = root / 'Исполнитель' / 'Album_ _live_' / 'song.flac'
            self.assertEqual(destination.read_bytes(), b'music')
            self.assertEqual(first[0]['album'], 'Album: <live>')
            self.assertEqual(second[0]['file_path'], str(destination))

    def test_existing_destination_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'song.flac'
            source.write_bytes(b'new')
            destination = root / 'Artist' / 'song.flac'
            destination.parent.mkdir()
            destination.write_bytes(b'old')
            metadata = SimpleNamespace(tags={'artist': ['Artist']}, info=SimpleNamespace(length=3))

            with patch.object(files, 'MUSIC_DIR', root), patch.object(files, 'get_metadata', return_value=metadata):
                files.FileManager().process(source)

            self.assertEqual(source.read_bytes(), b'new')
            self.assertEqual(destination.read_bytes(), b'old')

    def test_wav_tags_untagged_and_broken_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tagged = root / 'tagged.wav'
            untagged = root / 'untagged.wav'
            broken = root / 'broken.wav'
            for path in (tagged, untagged):
                with wave.open(str(path), 'wb') as sound:
                    sound.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                    sound.writeframes(b'\0\0' * 8000)
            wav = WAVE(tagged)
            wav.add_tags()
            for frame in (TIT2(text='Title'), TPE1(text='Artist'), TALB(text='Album'), TDRC(text='2020')):
                wav.tags.add(frame)
            wav.save()
            broken.write_bytes(b'broken')
            manager = files.FileManager()

            with patch.object(files, 'MUSIC_DIR', root):
                tracks = list(manager.run())
                failed = manager.process(broken)

            by_title = {track['title']: track for track in tracks}
            self.assertEqual(set(by_title), {'Title', 'untagged'})
            self.assertEqual(by_title['Title']['author'], 'Artist')
            self.assertEqual(by_title['Title']['album'], 'Album')
            self.assertEqual(by_title['Title']['year'], '2020')
            self.assertEqual(by_title['untagged']['author'], 'Unknown')
            self.assertIsNone(failed)
            self.assertTrue(broken.exists())
