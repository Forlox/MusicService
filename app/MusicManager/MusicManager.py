from MusicManager.FileManager import FileManager, MUSIC_DIR
from pathlib import Path
import os
import logging
import json
import shutil
import tempfile
import uuid

logger = logging.getLogger(__name__)

class MusicManager:
    def __init__(self, sql):
        self.db = Music_DB_Manager(sql)
        self.file_manager = FileManager()

    # TODO Если начнет нагружать при большом кол-ве треков, то придется оптимизировать (щас оно часто проходит по ВСЕМ трекам)
    def organize_files(self, printLogs=False):
        self.recover_files()
        for track in self.file_manager.run():
            add = self.db.add_track(track)
            if printLogs:
                if add:
                    logger.info(f"Добавлен в БД: {track['title']} | {track['author']} | {track['album']} | {track['year']} | {track['length']} сек")
                else:
                    logger.info(f"Уже существует: {track['title']} | {track['author']} | {track['album']} | {track['year']} | {track['length']} сек")

    def staging_dir(self):
        return MUSIC_DIR.parent / '.music-staging'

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
                    row = self.db.sql.execute(
                        "SELECT 1 FROM tracks WHERE file_path = ?", (str(destination),)
                    ).fetchone()
                    if record['operation'] == 'upload':
                        if staged.exists() and destination.exists() and not row:
                            if not os.path.samefile(staged, destination):
                                logger.warning(f"Неоднозначный временный файл: {journal}")
                                continue
                            destination.unlink()
                        staged.unlink(missing_ok=True)
                    else:
                        logger.warning(f"Неизвестный временный файл: {journal}")
                        continue
                    journal.unlink()
                except (OSError, ValueError, KeyError) as e:
                    logger.warning(f"Не удалось восстановить временный файл {journal}: {e}")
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
            self.db.sql.rollback()
            raise
        finally:
            if published and not committed:
                destination.unlink(missing_ok=True)
            staged.unlink(missing_ok=True)
            journal.unlink(missing_ok=True)

    def add_music_file(self, file_path, printLogs=False):
        from pathlib import Path
        file_path = Path(file_path)

        if not file_path.exists():
            if printLogs:
                logger.warning(f"Файл не найден: {file_path}")
            return False

        if file_path.suffix.lower() not in FileManager.EXTENSIONS:
            if printLogs:
                logger.warning(f"Неподдерживаемый формат файла: {file_path.suffix}")
            return False

        track = self.file_manager.process(file_path)

        if track:
            add = self.db.add_track(track)

            if printLogs:
                if add:
                    logger.info(
                        f"Добавлен в БД: {track['title']} | {track['author']} | {track['album']} | {track['year']} | {track['length']} сек")
                else:
                    logger.info(
                        f"Уже существует: {track['title']} | {track['author']} | {track['album']} | {track['year']} | {track['length']} сек")

            return add
        else:
            if printLogs:
                logger.warning(f"Не удалось обработать файл: {file_path}")
            return False

    def delete_track(self, track_id, printLogs=False):
        """ Возвращает True - удален файл, False - не удален """
        try:
            cursor = self.db.sql.cursor()
            cursor.execute("SELECT file_path, title, author FROM tracks WHERE id = ?", (track_id,))
            track_data = cursor.fetchone()

            if not track_data:
                if printLogs:
                    logger.warning(f"Трек с ID {track_id} не найден в базе данных")
                return False

            file_path = track_data[0]
            title = track_data[1]
            author = track_data[2]

            if file_path:
                file_path_obj = Path(file_path)
                if file_path_obj.exists():
                    try:
                        os.remove(file_path_obj)
                        logger.info(f"Удален файл: {file_path}")
                    except (OSError, PermissionError) as e:
                        logger.error(f"Ошибка при удалении файла {file_path}: {e}")
                        return False
                else:
                    logger.warning(f"Файл не найден на диске: {file_path}")

            cursor.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            self.db.sql.commit()

            logger.info(f"Трек '{title}' | {author} (ID: {track_id}) успешно удален")
            return True
        except Exception as e:
            logger.error(f"Ошибка при удалении трека: {e}")
            return False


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

    def add_track(self, data):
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
                self.sql.commit()
            return False

        if self.track_exists(data["title"], data["author"], data["album"], data["year"]):
            return False

        self.sql.execute("""
        INSERT INTO tracks (title, author, album, year, file_path, length)
        VALUES (?, ?, ?, ?, ?, ?)
        """, (data["title"], data["author"], data["album"], data["year"], data["file_path"], data["length"]))
        self.sql.commit()
        logger.debug(f"Добавлен трек в БД: {data['title']}")
        return True
