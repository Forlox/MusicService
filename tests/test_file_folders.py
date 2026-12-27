import sys
import sqlite3
import pytest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mutagen.id3 import TALB, TDRC, TIT2, TPE1
from mutagen.wave import WAVE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files
from MusicManager.MusicManager import Music_DB_Manager


def test_safe_components():
    names = ('Album: <live>', 'Исполнитель. ', '..')

    safe = [files.safe_folder(name) for name in names]

    assert safe == ['Album_ _live_', 'Исполнитель', 'Unknown']

def test_reserved_names():
    names = ('CON.txt', 'COM¹', 'CONIN$', 'CONOUT$')

    safe = [files.safe_folder(name) for name in names]

    assert safe == ['_' + name for name in names]

def test_folder_length_uses_utf16():
    clef = '\N{MUSICAL SYMBOL G CLEF}'
    name = 'a' + clef + 'b'

    shortened = files.safe_folder(name, 2)

    assert shortened == 'a'
    assert files.utf16_length(name) == 4
    assert len(files.safe_folder('a' * 150)) == 100

def test_existing_path_updates_metadata_without_changing_id(tmp_path, request):
    connection = sqlite3.connect(':memory:')
    request.addfinalizer(connection.close)
    manager = Music_DB_Manager(connection)
    manager.create_sql_tables()
    song = tmp_path / 'song.wav'
    song.touch()
    old = dict(title='Unknown', author='Unknown', album=None, year=None,
               file_path=str(song), length=1)
    manager.add_track(old)
    track = dict(old, title='song')

    manager.add_track(track)
    manager.add_track(track)
    manager.add_track(dict(track, file_path='other.wav', length=9))

    rows = manager.sql.execute('SELECT id, title, file_path, length FROM tracks').fetchall()
    assert rows == [(1, 'song', str(song), 1)]

def test_scan_skips_symlink(tmp_path):
    tmp = tmp_path
    root = Path(tmp)
    original = root / 'original.flac'
    original.write_bytes(b'music')
    link = root / 'link.flac'
    try:
        link.symlink_to(original)
    except OSError:
        pytest.skip('Creating symlinks is unavailable')

    found = files.scan(root)

    assert found == [original]

def test_moves_and_scans_twice_without_changing_tags(tmp_path):
    tmp = tmp_path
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
    assert destination.read_bytes() == b'music'
    assert first[0]['album'] == 'Album: <live>'
    assert second[0]['file_path'] == str(destination)

def test_existing_destination_is_not_overwritten(tmp_path):
    tmp = tmp_path
    root = Path(tmp)
    source = root / 'song.flac'
    source.write_bytes(b'new')
    destination = root / 'Artist' / 'song.flac'
    destination.parent.mkdir()
    destination.write_bytes(b'old')
    metadata = SimpleNamespace(tags={'artist': ['Artist']}, info=SimpleNamespace(length=3))

    with patch.object(files, 'MUSIC_DIR', root), patch.object(files, 'get_metadata', return_value=metadata):
        files.FileManager().process(source)

    assert source.read_bytes() == b'new'
    assert destination.read_bytes() == b'old'

def test_wav_tags_untagged_and_broken_file(tmp_path):
    tmp = tmp_path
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
    assert set(by_title) == {'Title', 'untagged'}
    assert by_title['Title']['author'] == 'Artist'
    assert by_title['Title']['album'] == 'Album'
    assert by_title['Title']['year'] == '2020'
    assert by_title['untagged']['author'] == 'Unknown'
    assert failed is None
    assert broken.exists()
