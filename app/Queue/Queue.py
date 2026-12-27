from Database import transaction, existing_tracks, repair_positions
import logging

logger = logging.getLogger(__name__)

class Queue:
    def __init__(self, sql):
        self.sql = sql

    def create_sql_tables(self):
        self.sql.executescript("""
        CREATE TABLE IF NOT EXISTS playback_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL UNIQUE,  -- У пользователя может быть только одна очередь
            current_track_id INTEGER,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,

            FOREIGN KEY(current_track_id)
                REFERENCES tracks(id)
                ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS queue_tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL,
            track_id INTEGER NOT NULL,
            position INTEGER NOT NULL,

            FOREIGN KEY(queue_id)
                REFERENCES playback_queue(id)
                ON DELETE CASCADE,

            FOREIGN KEY(track_id)
                REFERENCES tracks(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_queue_tracks_order ON queue_tracks(queue_id, position);
        """)

        self.sql.commit()

    def _get_queue_id(self, user_id, create=True):
        cursor = self.sql.cursor()
        cursor.execute("SELECT id FROM playback_queue WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()

        if row:
            return row[0]

        if not create:
            return None

        cursor.execute("INSERT INTO playback_queue(user_id) VALUES (?)", (user_id,))
        logger.debug(f"Создана очередь для пользователя {user_id}")
        return cursor.lastrowid

    def _track_exists(self, track_id):
        cursor = self.sql.cursor()
        cursor.execute("SELECT 1 FROM tracks WHERE id = ?", (track_id,))
        return cursor.fetchone() is not None

    def _update_time(self, queue_id):
        self.sql.execute("""
        UPDATE playback_queue
        SET updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (queue_id,))


    @transaction
    def create(self, user_id, track_ids):
        queue_id = self._get_queue_id(user_id)
        cursor = self.sql.cursor()

        cursor.execute("DELETE FROM queue_tracks WHERE queue_id = ?", (queue_id,))
        cursor.execute("UPDATE playback_queue SET current_track_id = NULL WHERE id = ?", (queue_id,))

        added = []
        not_added = []
        valid = existing_tracks(self.sql, track_ids)
        for track_id in track_ids:
            if track_id not in valid:
                not_added.append(track_id)
                continue

            cursor.execute(
                "INSERT INTO queue_tracks (queue_id, track_id, position) VALUES (?, ?, ?)",
                (queue_id, track_id, len(added))
            )
            added.append(track_id)

        self._update_time(queue_id)
        logger.info(f"Очередь пользователя {user_id} пересоздана: добавлено {len(added)}, не добавлено {len(not_added)}")
        return added, not_added

    @transaction
    def add_tracks(self, user_id, track_ids):
        queue_id = self._get_queue_id(user_id)
        repair_positions(self.sql, 'queue_tracks', 'queue_id', 'id', queue_id)
        cursor = self.sql.cursor()

        cursor.execute(
            "SELECT COALESCE(MAX(position), -1) FROM queue_tracks WHERE queue_id = ?",
            (queue_id,)
        )
        position = cursor.fetchone()[0]

        added = []
        not_added = []
        valid = existing_tracks(self.sql, track_ids)
        for track_id in track_ids:
            if track_id not in valid:
                not_added.append(track_id)
                continue

            position += 1
            cursor.execute(
                "INSERT INTO queue_tracks (queue_id, track_id, position) VALUES (?, ?, ?)",
                (queue_id, track_id, position)
            )
            added.append(track_id)

        self._update_time(queue_id)
        logger.info(f"В очередь пользователя {user_id} добавлено треков: {len(added)}, не добавлено: {len(not_added)}")
        return added, not_added

    def add_track(self, user_id, track_id):
        added, not_added = self.add_tracks(user_id, [track_id])
        return len(added) == 1

    @transaction
    def add_after_position(self, user_id, track_id, current_position):
        """Вставляет трек на current_position+1."""
        queue_id = self._get_queue_id(user_id)
        repair_positions(self.sql, 'queue_tracks', 'queue_id', 'id', queue_id)
        cursor = self.sql.cursor()

        if not self._track_exists(track_id):
            logger.warning(f"Не удалось вставить трек {track_id}: трек не найден")
            return False

        cursor.execute(
            "SELECT track_id FROM queue_tracks WHERE queue_id = ? ORDER BY position, id",
            (queue_id,)
        )
        current = [row[0] for row in cursor.fetchall()]

        position = min(max(current_position + 1, 1), len(current)) if current else 0

        reordered = current[:position] + [track_id] + current[position:]

        cursor.execute("DELETE FROM queue_tracks WHERE queue_id = ?", (queue_id,))
        for index, tid in enumerate(reordered):
            cursor.execute(
                "INSERT INTO queue_tracks (queue_id, track_id, position) VALUES (?, ?, ?)",
                (queue_id, tid, index)
            )

        self._update_time(queue_id)
        logger.info(f"Трек {track_id} вставлен в очередь {user_id} после позиции {current_position}")
        return position

    @transaction
    def remove_track(self, user_id, position):
        """Удаляет трек и сдвигает позиции других."""
        queue_id = self._get_queue_id(user_id, create=False)
        if queue_id is None:
            logger.debug(f"Очередь пользователя {user_id} не найдена")
            return False

        repair_positions(self.sql, 'queue_tracks', 'queue_id', 'id', queue_id)
        cursor = self.sql.cursor()
        cursor.execute(
            "SELECT 1 FROM queue_tracks WHERE queue_id = ? AND position = ?",
            (queue_id, position)
        )
        if not cursor.fetchone():
            logger.debug(f"В очереди {user_id} нет трека на позиции {position}")
            return False

        cursor.execute(
            "DELETE FROM queue_tracks WHERE queue_id = ? AND position = ?",
            (queue_id, position)
        )
        cursor.execute(
            "UPDATE queue_tracks SET position = position - 1 WHERE queue_id = ? AND position > ?",
            (queue_id, position)
        )

        self._update_time(queue_id)
        logger.info(f"Трек на позиции {position} удален из очереди пользователя {user_id}")
        return True

    @transaction
    def clear(self, user_id):
        queue_id = self._get_queue_id(user_id, create=False)
        if queue_id is None:
            logger.debug(f"Очередь пользователя {user_id} не найдена")
            return False

        self.sql.execute("DELETE FROM queue_tracks WHERE queue_id = ?", (queue_id,))
        # После очистки current_track_id не может ссылаться на трек, которого больше нет в очереди.
        self.sql.execute("UPDATE playback_queue SET current_track_id = NULL WHERE id = ?", (queue_id,))

        self._update_time(queue_id)
        logger.info(f"Очередь пользователя {user_id} очищена")
        return True

    def get_queue(self, user_id):
        queue_id = self._get_queue_id(user_id, create=False)
        if queue_id is None:
            return []

        cursor = self.sql.cursor()
        cursor.execute("""
            SELECT t.id, t.title, t.author, t.album, t.year, qt.position
            FROM queue_tracks qt
            JOIN tracks t ON qt.track_id = t.id
            WHERE qt.queue_id = ?
            ORDER BY qt.position ASC, qt.id ASC
        """, (queue_id,))
        return [dict(row) for row in cursor.fetchall()]