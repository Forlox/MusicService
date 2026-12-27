import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from MusicManager import MusicManager as music
from Playlist.Playlist import Playlist
from Queue.Queue import Queue


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(music, 'MUSIC_DIR', tmp_path / 'Music')
    connection = sqlite3.connect(tmp_path / 'test.db')
    connection.execute('PRAGMA foreign_keys = ON')
    manager = music.MusicManager(connection)
    manager.db.create_sql_tables()
    Playlist(connection).create_sql_tables()
    Queue(connection).create_sql_tables()
    yield manager
    connection.close()


def test_invalid_journal_cannot_touch_file_outside_library(manager, tmp_path):
    outside = tmp_path / 'outside.wav'
    outside.write_bytes(b'original')
    staging = manager.staging_dir()
    staging.mkdir()
    staged = staging / 'bad.tmp'
    staged.write_bytes(b'staged')
    journal = staging / 'bad.json'
    journal.write_text(json.dumps({'operation': 'delete', 'destination': str(outside)}), encoding='utf-8')
    (staging / 'broken.json').write_text('[]', encoding='utf-8')

    manager.recover_files()

    assert outside.read_bytes() == b'original'
    assert staged.read_bytes() == b'staged'
    assert journal.exists()
    assert (staging / 'broken.json').exists()


def test_deletion_restores_file_before_unlock(manager, tmp_path, monkeypatch):
    destination = tmp_path / 'Music' / 'track.wav'
    destination.parent.mkdir()
    destination.write_bytes(b'original')
    manager.db.sql.execute("INSERT INTO tracks (title, author, file_path) VALUES ('title', 'artist', ?)", (str(destination),))
    manager.db.sql.executescript("""
        CREATE TRIGGER reject_delete BEFORE DELETE ON tracks
        BEGIN SELECT RAISE(ABORT, 'failure'); END;
    """)
    other = sqlite3.connect(tmp_path / 'test.db', timeout=0)
    replace = music.os.replace
    checked = []

    def check_lock(source, target):
        if Path(target) == destination:
            with pytest.raises(sqlite3.OperationalError):
                other.execute('BEGIN IMMEDIATE')
            checked.append(True)
        replace(source, target)

    monkeypatch.setattr(music.os, 'replace', check_lock)
    try:
        result = manager.delete_track(1)
    finally:
        other.close()

    assert result is False
    assert checked == [True]
    assert destination.read_bytes() == b'original'


def test_failed_restore_blocks_another_delete(manager, tmp_path, monkeypatch):
    destination = tmp_path / 'Music' / 'track.wav'
    destination.parent.mkdir()
    destination.write_bytes(b'original')
    manager.db.sql.execute("INSERT INTO tracks (title, author, file_path) VALUES ('title', 'artist', ?)", (str(destination),))
    manager.db.sql.executescript("""
        CREATE TRIGGER reject_delete BEFORE DELETE ON tracks
        BEGIN SELECT RAISE(ABORT, 'failure'); END;
    """)
    replace = music.os.replace

    def fail_restore(source, target):
        if Path(target) == destination:
            raise OSError('restore failed')
        replace(source, target)

    monkeypatch.setattr(music.os, 'replace', fail_restore)
    assert manager.delete_track(1) is False
    manager.db.sql.execute('DROP TRIGGER reject_delete')
    manager.db.sql.commit()

    assert manager.delete_track(1) is False
    assert manager.db.sql.execute('SELECT COUNT(*) FROM tracks').fetchone()[0] == 1
    assert len(list(manager.staging_dir().glob('*.tmp'))) == 1
