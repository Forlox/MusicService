import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files


class FolderTests(unittest.TestCase):
    def test_safe_components(self):
        self.assertEqual(files.safe_folder('Album: <live>'), 'Album_ _live_')
        self.assertEqual(files.safe_folder('Исполнитель. '), 'Исполнитель')
        self.assertEqual(files.safe_folder('..'), 'Unknown')
        self.assertEqual(files.safe_folder('CON.txt'), '_CON.txt')
        self.assertEqual(len(files.safe_folder('a' * 150)), 100)
        for name in ('COM¹', 'CONIN$', 'CONOUT$'):
            self.assertEqual(files.safe_folder(name), '_' + name)
        self.assertEqual(files.safe_folder('a😀b', 2), 'a')
        self.assertEqual(files.utf16_length('a😀b'), 4)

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
            self.assertEqual(files.scan(root), [original])

    def test_moves_and_scans_twice_without_changing_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            track = root / 'song.flac'
            track.write_bytes(b'music')
            data = {'artist': ['Исполнитель.'], 'album': ['Album: <live>'], 'title': ['Song']}
            class Metadata(dict):
                info = SimpleNamespace(length=3)
            with patch.object(files, 'MUSIC_DIR', root), patch.object(files, 'get_metadata', return_value=Metadata(data)):
                manager = files.FileManager()
                manager.run()
                manager.run()
            destination = root / 'Исполнитель' / 'Album_ _live_' / 'song.flac'
            self.assertEqual(destination.read_bytes(), b'music')
            self.assertEqual(manager.tracks[0]['album'], 'Album: <live>')
            self.assertEqual(manager.tracks[1]['file_path'], str(destination))

    def test_existing_destination_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'song.flac'
            source.write_bytes(b'new')
            destination = root / 'Artist' / 'song.flac'
            destination.parent.mkdir()
            destination.write_bytes(b'old')
            class Metadata(dict):
                info = SimpleNamespace(length=3)
            with patch.object(files, 'MUSIC_DIR', root), patch.object(files, 'get_metadata', return_value=Metadata(artist=['Artist'])):
                files.FileManager().process(source)
            self.assertEqual(source.read_bytes(), b'new')
            self.assertEqual(destination.read_bytes(), b'old')
