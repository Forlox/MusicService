import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Queue.Queue import Queue
from Queue import interface


@pytest.fixture
def queue():
    sql = sqlite3.connect(':memory:')
    sql.row_factory = sqlite3.Row
    sql.execute('CREATE TABLE tracks (id INTEGER PRIMARY KEY, title TEXT, author TEXT, album TEXT, year TEXT)')
    sql.executemany('INSERT INTO tracks (id) VALUES (?)', [(1,), (2,), (3,)])
    sql.commit()
    queue = Queue(sql)
    queue.create_sql_tables()
    yield queue
    sql.close()


def test_create_keeps_repeats_and_skips_missing_without_gaps(queue):
    added, missing = queue.create('user', [1, 99, 2, 1])

    assert added == [1, 2, 1]
    assert missing == [99]
    assert [(row['id'], row['position']) for row in queue.get_queue('user')] == [(1, 0), (2, 1), (1, 2)]


def test_insert_repairs_gaps_and_returns_actual_position(queue):
    queue.create('user', [1, 2, 1])
    queue.sql.execute('UPDATE queue_tracks SET position = position * 2')
    queue.sql.commit()

    result = interface.add_after_position(queue.sql, 'user', 3, 1)

    assert result['position'] == 2
    assert [(row['id'], row['position']) for row in queue.get_queue('user')] == [(1, 0), (2, 1), (3, 2), (1, 3)]
    assert interface.add_after_position(queue.sql, 'empty', 3, 99)['position'] == 0
    assert interface.add_after_position(queue.sql, 'user', 3, -1)['position'] == 1
    assert interface.add_after_position(queue.sql, 'user', 3, 99)['position'] == 5


def test_remove_uses_repaired_display_position(queue):
    queue.create('user', [1, 2, 3])
    queue.sql.execute('UPDATE queue_tracks SET position = position * 2')
    queue.sql.commit()

    assert queue.remove_track('user', 1)
    assert [(row['id'], row['position']) for row in queue.get_queue('user')] == [(1, 0), (3, 1)]


def test_large_batch_checks_all_ids(queue):
    added, missing = queue.create('user', list(range(1, 1002)))

    assert added == [1, 2, 3]
    assert missing == list(range(4, 1002))


def test_repair_does_not_change_another_queue(queue):
    queue.create('first', [1, 2])
    queue.create('second', [2, 3])
    queue.sql.execute('UPDATE queue_tracks SET position = position + 5')
    queue.sql.commit()

    queue.add_tracks('first', [3])

    rows = queue.sql.execute('''
        SELECT position FROM queue_tracks JOIN playback_queue ON playback_queue.id = queue_tracks.queue_id
        WHERE user_id = 'second' ORDER BY position
    ''').fetchall()
    assert [row[0] for row in rows] == [5, 6]
