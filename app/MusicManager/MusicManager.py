from MusicManager.FileManager import FileManager, MUSIC_DIR, scan
from Database import transaction, raise_if_busy
from pathlib import Path
import os
import logging
import json
import shutil
import uuid

logger = logging.getLogger(__name__)

class MusicManager:
    def __init__(self, sql):
        self.db = Music_DB_Manager(sql)
        self.file_manager = FileManager()

    # TODO Если начнет нагружать при большом кол-ве треков, то придется оптимизировать (щас оно часто проходит по ВСЕМ трекам)
    def organize_files(self, printLogs=False):
        self.recover_files()
        self.db.sql.execute("BEGIN IMMEDIATE")
        try:
            MUSIC_DIR.mkdir(parents=True, exist_ok=True)
            candidates = []
            counts = {}
            for file in scan(MUSIC_DIR):
                track = self.file_manager.process(file, organize=False)
                if track:
                    key = (track['title'], track['author'], track['album'], track['year'])
                    counts[key] = counts.get(key, 0) + 1
                    candidates.append((file, Path(track['file_path']), key))

            for file, destination, key in candidates:
                if self.has_pending_file(file) or self.has_pending_file(destination):
                    logger.warning(f"Файл ожидает восстановления: {file}")
                    continue
                track = self.file_manager.process(file)
                if track:
                    added = self.db._add_track(track, reconcile=counts[key] == 1)
                    if printLogs:
                        logger.info(f"{'Добавлен в БД' if added else 'Уже существует'}: {track['title']}")
            self.db.sql.commit()
        except BaseException:
            self.db.sql.rollback()
            raise

    def staging_dir(self):
        return MUSIC_DIR.parent / '.music-staging'

    def has_pending_file(self, destination):
        staging = self.staging_dir()
        for journal in staging.glob('*.json'):
            try:
                record = json.loads(journal.read_text(encoding='utf-8'))
                if Path(record['destination']) == destination:
                    return True
            except (OSError, ValueError, TypeError, KeyError):
                logger.warning(f"Не удалось прочитать временную запись: {journal}")
        return False

    def recover_files(self):
        staging = self.staging_dir()
        if not staging.exists():
            return

        self.db.sql.execute("BEGIN IMMEDIATE")
        try:
            for journal in staging.glob('*.json'):
                try:
                    record = json.loads(journal.read_text(encoding='utf-8'))
                    staged = staging / (journal.stem + '.tmp')
                    destination = Path(record['destination'])
                    if (not destination.is_absolute() or not destination.resolve().is_relative_to(MUSIC_DIR.resolve())
                            or staged.is_symlink() or journal.is_symlink()):
                        logger.warning(f"Недопустимый временный файл: {journal}")
                        continue
                    row = self.db.sql.execute(
                        "SELECT 1 FROM tracks WHERE file_path = ?", (str(destination),)
                    ).fetchone()
                    if record['operation'] == 'upload':
                        if not staged.exists() and destination.exists() and not row:
                            logger.warning(f"Неоднозначный временный файл: {journal}")
                            continue
                        if staged.exists() and destination.exists():
                            if not os.path.samefile(staged, destination):
                                logger.warning(f"Неоднозначный временный файл: {journal}")
                                continue
                            if not row:
                                destination.unlink()
                        elif row and not destination.exists():
                            logger.warning(f"Неоднозначный временный файл: {journal}")
                            continue
                        staged.unlink(missing_ok=True)
                    elif record['operation'] == 'delete':
                        if row and not staged.exists() and not destination.exists():
                            logger.warning(f"Неоднозначный временный файл: {journal}")
                            continue
                        if staged.exists() and row:
                            if destination.exists():
                                if not os.path.samefile(staged, destination):
                                    logger.warning(f"Неоднозначный временный файл: {journal}")
                                    continue
                            else:
                                destination.parent.mkdir(parents=True, exist_ok=True)
                                os.link(staged, destination)
                            staged.unlink()
                        elif staged.exists():
                            staged.unlink()
                    else:
                        logger.warning(f"Неизвестный временный файл: {journal}")
                        continue
                    journal.unlink()
                except (OSError, ValueError, KeyError, TypeError) as e:
                    logger.warning(f"Не удалось восстановить временный файл {journal}: {e}")
            for staged in staging.glob('*.tmp'):
                if not staged.with_suffix('.json').exists():
                    logger.warning(f"Временный файл без записи: {staged}")
            self.db.sql.commit()
        except BaseException:
            self.db.sql.rollback()
            raise

    def upload_file(self, source, filename):
        staging = self.staging_dir()
        staging.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        staged = staging / (token + '.tmp')
        journal = staging / (token + '.json')
        destination = None
        published = False
        committed = False

        try:
            with staged.open('xb') as buffer:
                shutil.copyfileobj(source, buffer)

            track = self.file_manager.process(staged, organize=False, filename=filename)
            if not track:
                return 'invalid'

            destination = Path(track['file_path'])
            self.db.sql.execute("BEGIN IMMEDIATE")
            if self.db.track_exists(track['title'], track['author'], track['album'], track['year']):
                self.db.sql.rollback()
                return 'duplicate'

            if self.has_pending_file(destination):
                self.db.sql.rollback()
                return 'collision'
            destination.parent.mkdir(parents=True, exist_ok=True)
            journal.write_text(json.dumps({'operation': 'upload', 'destination': str(destination)}), encoding='utf-8')
            try:
                os.link(staged, destination)
            except FileExistsError:
                self.db.sql.rollback()
                return 'collision'
            published = True
            self.db.sql.execute("""
            INSERT INTO tracks (title, author, album, year, file_path, length)
            VALUES (?, ?, ?, ?, ?, ?)
            """, (track['title'], track['author'], track['album'], track['year'], str(destination), track['length']))
            self.db.sql.commit()
            committed = True
            return 'added'
        except BaseException:
            try:
                if published and not committed:
                    if destination.exists() and not os.path.samefile(staged, destination):
                        logger.warning(f"Неоднозначный временный файл: {journal}")
                    else:
                        destination.unlink(missing_ok=True)
                        published = False
            finally:
                self.db.sql.rollback()
            raise
        finally:
            if not published or committed:
                try:
                    staged.unlink(missing_ok=True)
                    journal.unlink(missing_ok=True)
                except OSError as e:
                    logger.error(f"Не удалось очистить временный файл {staged}: {e}")

    def add_music_file(self, file_path, printLogs=False):
        file_path = Path(file_path)
        if not file_path.exists() or file_path.suffix.lower() not in FileManager.EXTENSIONS:
            return False

        self.db.sql.execute("BEGIN IMMEDIATE")
        try:
            candidate = self.file_manager.process(file_path, organize=False)
            if not candidate or self.has_pending_file(file_path) or self.has_pending_file(Path(candidate['file_path'])):
                self.db.sql.rollback()
                return False
            track = self.file_manager.process(file_path)
            result = self.db._add_track(track) if track else False
            self.db.sql.commit()
            return result
        except BaseException:
            self.db.sql.rollback()
            raise

    def delete_track(self, track_id, printLogs=False):
        staging = self.staging_dir()
        token = uuid.uuid4().hex
        staged = staging / (token + '.tmp')
        journal = staging / (token + '.json')
        destination = None
        moved = False
        committed = False

        try:
            self.db.sql.execute("BEGIN IMMEDIATE")
            track = self.db.sql.execute("SELECT file_path, title, author FROM tracks WHERE id = ?", (track_id,)).fetchone()
            if not track:
                self.db.sql.rollback()
                return False

            destination = Path(track[0])
            if self.has_pending_file(destination):
                self.db.sql.rollback()
                return False
            if destination.exists():
                staging.mkdir(parents=True, exist_ok=True)
                journal.write_text(json.dumps({'operation': 'delete', 'destination': str(destination)}), encoding='utf-8')
                os.replace(destination, staged)
                moved = True
            else:
                logger.warning(f"Файл не найден на диске: {destination}")

            self.db.sql.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            for table, group, tie in (('queue_tracks', 'queue_id', 'id'),
                                      ('playlist_tracks', 'playlist_id', 'added_at, track_id')):
                self.db.sql.execute(f"""
                    WITH positions AS (
                        SELECT rowid AS item, ROW_NUMBER() OVER (
                            PARTITION BY {group} ORDER BY position, {tie}
                        ) - 1 AS new_position FROM {table}
                    )
                    UPDATE {table} SET position = (
                        SELECT new_position FROM positions WHERE item = {table}.rowid
                    )
                """)
            self.db.sql.commit()
            committed = True
            logger.info(f"Трек '{track[1]}' | {track[2]} (ID: {track_id}) успешно удален")
            return True
        except Exception as e:
            try:
                if moved and not committed:
                    os.link(staged, destination)
                    staged.unlink()
                    moved = False
            except OSError as restore_error:
                logger.error(f"Не удалось восстановить файл {destination}: {restore_error}")
            finally:
                self.db.sql.rollback()
            raise_if_busy(e)
            logger.error(f"Ошибка при удалении трека: {e}")
            return False
        finally:
            if not moved or committed:
                try:
                    if committed:
                        staged.unlink(missing_ok=True)
                    journal.unlink(missing_ok=True)
                except OSError as e:
                    logger.error(f"Не удалось очистить временный файл {staged}: {e}")


class Music_DB_Manager:
    def __init__(self, sql):
        self.sql = sql

    def create_sql_tables(self):
        self.sql.executescript("""
        CREATE TABLE IF NOT EXISTS tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            album TEXT,
            year TEXT,
            file_path TEXT NOT NULL UNIQUE,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            length INTEGER  -- длина в секундах
        );
        """)
        self.sql.commit()

    def track_exists(self, title, author, album, year):
        cursor = self.sql.cursor()
        cursor.execute("""
        SELECT id FROM tracks
        WHERE title = ?
        AND author = ?
        AND album IS ?
        AND year IS ?
        """, (title, author, album, year))
        return cursor.fetchone() is not None

    @transaction
    def add_track(self, data):
        return self._add_track(data)

    def _add_track(self, data, reconcile=False):
        cursor = self.sql.execute("""
        SELECT title, author, album, year, length FROM tracks WHERE file_path = ?
        """, (data["file_path"],))
        existing = cursor.fetchone()
        values = (data["title"], data["author"], data["album"], data["year"], data["length"])
        if existing:
            if tuple(existing) != values:
                self.sql.execute("""
                UPDATE tracks SET title = ?, author = ?, album = ?, year = ?, length = ?
                WHERE file_path = ?
                """, (*values, data["file_path"]))
            return False

        matches = self.sql.execute("""
        SELECT id, file_path FROM tracks
        WHERE title = ? AND author = ? AND album IS ? AND year IS ?
        """, (data["title"], data["author"], data["album"], data["year"])).fetchall()
        if matches:
            if reconcile and len(matches) == 1 and not Path(matches[0][1]).exists():
                self.sql.execute("UPDATE tracks SET file_path = ? WHERE id = ?", (data["file_path"], matches[0][0]))
            return False

        self.sql.execute("""
        INSERT INTO tracks (title, author, album, year, file_path, length)
        VALUES (?, ?, ?, ?, ?, ?)
        """, (data["title"], data["author"], data["album"], data["year"], data["file_path"], data["length"]))
        logger.debug(f"Добавлен трек в БД: {data['title']}")
        return True
