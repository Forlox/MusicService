import io
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import FileManager as files
from MusicManager import MusicManager as music
from Playlist.Playlist import Playlist
from Queue.Queue import Queue


@pytest.fixture
def manager(tmp_path, monkeypatch):
    root = tmp_path / 'Music'
    monkeypatch.setattr(music, 'MUSIC_DIR', root)
    monkeypatch.setattr(files, 'MUSIC_DIR', root)
    monkeypatch.setattr(files, 'get_metadata', lambda path: SimpleNamespace(
        tags={'artist': ['Artist'], 'title': ['Title']}, info=SimpleNamespace(length=3)))
    connection = sqlite3.connect(tmp_path / 'test.db')
    connection.execute('PRAGMA foreign_keys = ON')
    manager = music.MusicManager(connection)
    manager.db.create_sql_tables()
    Playlist(connection).create_sql_tables()
    Queue(connection).create_sql_tables()
    yield manager
    connection.close()


def test_rollback_delete_preserves_new_file_and_original(manager, tmp_path):
    destination = tmp_path / 'Music' / 'Artist' / 'track.wav'
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b'original')
    manager.db.sql.execute("INSERT INTO tracks (title, author, file_path) VALUES ('Title', 'Artist', ?)", (str(destination),))
    manager.db.sql.create_function('replace_file', 0, lambda: destination.write_bytes(b'foreign'))
    manager.db.sql.executescript("""
        CREATE TRIGGER reject_delete BEFORE DELETE ON tracks
        BEGIN SELECT replace_file(); SELECT RAISE(ABORT, 'failure'); END;
    """)

    assert manager.delete_track(1) is False
    assert destination.read_bytes() == b'foreign'
    assert list(manager.staging_dir().glob('*.tmp'))[0].read_bytes() == b'original'
    assert len(list(manager.staging_dir().glob('*.json'))) == 1
    manager.organize_files()
    assert destination.read_bytes() == b'foreign'
    assert manager.db.sql.execute('SELECT file_path FROM tracks').fetchone()[0] == str(destination)
    assert list(manager.staging_dir().glob('*.tmp'))[0].read_bytes() == b'original'


def test_upload_rollback_keeps_external_replacement(manager, tmp_path):
    destination = tmp_path / 'Music' / 'Artist' / 'track.wav'

    def replace_file():
        destination.unlink()
        destination.write_bytes(b'foreign')
        return 0

    manager.db.sql.create_function('replace_file', 0, replace_file)
    manager.db.sql.executescript("""
        CREATE TRIGGER reject_upload BEFORE INSERT ON tracks
        BEGIN SELECT replace_file(); SELECT RAISE(ABORT, 'failure'); END;
    """)

    with pytest.raises(sqlite3.IntegrityError):
        manager.upload_file(io.BytesIO(b'uploaded'), 'track.wav')

    assert destination.read_bytes() == b'foreign'
    assert list(manager.staging_dir().glob('*.tmp'))[0].read_bytes() == b'uploaded'
    assert len(list(manager.staging_dir().glob('*.json'))) == 1
    manager.organize_files()
    assert manager.db.sql.execute('SELECT COUNT(*) FROM tracks').fetchone()[0] == 0
    assert destination.read_bytes() == b'foreign'


def test_failed_upload_cleanup_is_not_scanned(manager, tmp_path, monkeypatch):
    staging = manager.staging_dir()
    staging.mkdir()
    staged = staging / 'pending.tmp'
    staged.write_bytes(b'upload')
    destination = tmp_path / 'Music' / 'track.wav'
    destination.parent.mkdir()
    os.link(staged, destination)
    journal = staging / 'pending.json'
    journal.write_text(json.dumps({'operation': 'upload', 'destination': str(destination)}), encoding='utf-8')
    unlink = Path.unlink

    def reject_unlink(path, *args, **kwargs):
        if path == destination:
            raise PermissionError('locked')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', reject_unlink)
    manager.organize_files()

    assert destination.read_bytes() == b'upload'
    assert staged.exists() and journal.exists()
    assert manager.db.sql.execute('SELECT COUNT(*) FROM tracks').fetchone()[0] == 0


def test_recovery_does_not_replace_file_created_during_restore(manager, tmp_path, monkeypatch):
    destination = tmp_path / 'Music' / 'track.wav'
    destination.parent.mkdir()
    manager.db.sql.execute("INSERT INTO tracks (title, author, file_path) VALUES ('Title', 'Artist', ?)", (str(destination),))
    manager.db.sql.commit()
    staging = manager.staging_dir()
    staging.mkdir()
    staged = staging / 'pending.tmp'
    staged.write_bytes(b'original')
    journal = staging / 'pending.json'
    journal.write_text(json.dumps({'operation': 'delete', 'destination': str(destination)}), encoding='utf-8')
    link = music.os.link

    def race(source, target):
        if Path(target) == destination:
            destination.write_bytes(b'foreign')
        link(source, target)

    monkeypatch.setattr(music.os, 'link', race)
    manager.recover_files()

    assert destination.read_bytes() == b'foreign'
    assert staged.read_bytes() == b'original'
    assert journal.exists()
