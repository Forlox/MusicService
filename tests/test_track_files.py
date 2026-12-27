import io
import sqlite3
import sys
import pytest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files
from MusicManager import MusicManager as music
from Queue.Queue import Queue
from Playlist.Playlist import Playlist


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path
    music_dir = root / 'Music'
    connection = sqlite3.connect(root / 'test.db')
    manager = music.MusicManager(connection)
    manager.db.create_sql_tables()
    Queue(connection).create_sql_tables()
    Playlist(connection).create_sql_tables()
    monkeypatch.setattr(music, 'MUSIC_DIR', music_dir)
    monkeypatch.setattr(files, 'MUSIC_DIR', music_dir)
    monkeypatch.setattr(files, 'get_metadata', lambda file: SimpleNamespace(
        tags={'artist': ['Artist'], 'title': ['Title']}, info=SimpleNamespace(length=3)))
    yield SimpleNamespace(root=root, music_dir=music_dir, connection=connection, manager=manager)
    connection.close()


def test_duplicate_preserves_original_file_and_duration(state):
    assert state.manager.upload_file(io.BytesIO(b'original'), 'first.wav') == 'added'
    destination = state.music_dir / 'Artist' / 'first.wav'

    result = state.manager.upload_file(io.BytesIO(b'duplicate'), 'second.wav')

    assert result == 'duplicate'
    assert destination.read_bytes() == b'original'
    assert not (destination.parent / 'second.wav').exists()
    assert state.connection.execute('SELECT length FROM tracks').fetchall() == [(3,)]

def test_sql_failure_removes_published_file(state):
    state.connection.executescript("""
        CREATE TRIGGER reject_track BEFORE INSERT ON tracks
        BEGIN SELECT RAISE(ABORT, 'failure'); END;
    """)

    with pytest.raises(sqlite3.IntegrityError):
        state.manager.upload_file(io.BytesIO(b'music'), 'first.wav')

    assert not (state.music_dir / 'Artist' / 'first.wav').exists()
    assert list((state.root / '.music-staging').iterdir()) == []

def test_collision_preserves_existing_file(state):
    destination = state.music_dir / 'Artist' / 'first.wav'
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b'existing')

    result = state.manager.upload_file(io.BytesIO(b'new'), 'first.wav')

    assert result == 'collision'
    assert destination.read_bytes() == b'existing'
    assert state.connection.execute('SELECT count(*) FROM tracks').fetchone()[0] == 0

def test_delete_rolls_back_file_on_sql_failure(state):
    state.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
    destination = state.music_dir / 'Artist' / 'first.wav'
    state.connection.executescript("""
        CREATE TRIGGER reject_delete BEFORE DELETE ON tracks
        BEGIN SELECT RAISE(ABORT, 'failure'); END;
    """)

    result = state.manager.delete_track(1)

    assert not result
    assert destination.read_bytes() == b'original'
    assert state.connection.execute('SELECT count(*) FROM tracks').fetchone()[0] == 1

def test_delete_removes_file_and_row(state):
    state.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
    destination = state.music_dir / 'Artist' / 'first.wav'

    result = state.manager.delete_track(1)

    assert result
    assert not destination.exists()
    assert state.connection.execute('SELECT count(*) FROM tracks').fetchone()[0] == 0
    assert list((state.root / '.music-staging').iterdir()) == []

def test_scan_reconciles_one_missing_path(state):
    state.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
    destination = state.music_dir / 'Artist' / 'first.wav'
    moved = destination.with_name('moved.wav')
    destination.rename(moved)
    track = dict(title='Title', author='Artist', album=None, year=None,
                 file_path=str(moved), length=3)

    state.manager.organize_files()
    result = False

    assert not result
    assert state.connection.execute('SELECT id, file_path FROM tracks').fetchall() == [(1, str(moved))]

def test_recover_interrupted_deletion(state):
    import json
    state.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
    destination = state.music_dir / 'Artist' / 'first.wav'
    staging = state.root / '.music-staging'
    staged = staging / 'interrupted.tmp'
    journal = staging / 'interrupted.json'
    journal.write_text(json.dumps({'operation': 'delete', 'destination': str(destination)}), encoding='utf-8')
    destination.rename(staged)

    state.manager.recover_files()

    assert destination.read_bytes() == b'original'
    assert not staged.exists()
    assert not journal.exists()

def test_recover_interrupted_upload(state):
    import json
    import os
    staging = state.root / '.music-staging'
    staging.mkdir()
    staged = staging / 'interrupted.tmp'
    journal = staging / 'interrupted.json'
    destination = state.music_dir / 'first.wav'
    destination.parent.mkdir()
    staged.write_bytes(b'upload')
    journal.write_text(json.dumps({'operation': 'upload', 'destination': str(destination)}), encoding='utf-8')
    os.link(staged, destination)

    state.manager.recover_files()

    assert not destination.exists()
    assert not staged.exists()
    assert not journal.exists()

def test_scan_leaves_ambiguous_missing_path_unchanged(state):
    state.manager.upload_file(io.BytesIO(b'original'), 'first.wav')
    destination = state.music_dir / 'Artist' / 'first.wav'
    destination.rename(destination.with_name('one.wav'))
    destination.with_name('two.wav').write_bytes(b'another')

    state.manager.organize_files()

    assert state.connection.execute('SELECT file_path FROM tracks').fetchone()[0] == str(destination)
    assert destination.with_name('one.wav').read_bytes() == b'original'
    assert destination.with_name('two.wav').read_bytes() == b'another'

def test_scan_holds_write_lock_while_processing(state):
    state.music_dir.mkdir()
    (state.music_dir / 'first.wav').write_bytes(b'music')
    other = sqlite3.connect(state.root / 'test.db', timeout=0)

    process = state.manager.file_manager.process
    locks = []

    def checked(*args, **kwargs):
        with pytest.raises(sqlite3.OperationalError):
            other.execute('BEGIN IMMEDIATE')
        locks.append(True)
        return process(*args, **kwargs)

    with patch.object(state.manager.file_manager, 'process', side_effect=checked):
        state.manager.organize_files()

    other.close()
    assert locks
