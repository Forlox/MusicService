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


def test_library_delete_repairs_queue_and_playlist_positions(manager, tmp_path):
    root = tmp_path / 'Music'
    root.mkdir()
    for number in (1, 2, 3):
        path = root / f'{number}.wav'
        path.write_bytes(bytes([number]))
        manager.db.sql.execute('INSERT INTO tracks (id, title, author, file_path) VALUES (?, ?, ?, ?)',
                               (number, str(number), 'artist', str(path)))
    manager.db.sql.commit()
    queue = Queue(manager.db.sql)
    playlist = Playlist(manager.db.sql)
    queue.create('user', [1, 2, 3])
    playlist_id, _ = playlist.create('name', track_ids=[1, 2, 3])
    manager.db.sql.execute("UPDATE playlist_tracks SET position = 4, added_at = CASE track_id WHEN 3 THEN '2020' ELSE '2021' END")
    manager.db.sql.commit()

    assert manager.delete_track(2)

    queue_rows = manager.db.sql.execute('SELECT track_id, position FROM queue_tracks ORDER BY position').fetchall()
    playlist_rows = manager.db.sql.execute('SELECT track_id, position FROM playlist_tracks WHERE playlist_id = ? ORDER BY position', (playlist_id,)).fetchall()
    assert queue_rows == [(1, 0), (3, 1)]
    assert playlist_rows == [(3, 0), (1, 1)]
