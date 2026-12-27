import sqlite3, os
import logging
from functools import wraps

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "DB.db")

def open_connection():
    connection = sqlite3.connect(DB_PATH, timeout=5, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection

def get_connection():
    connection = open_connection()
    try:
        yield connection
    finally:
        connection.close()

def raise_if_busy(error):
    if isinstance(error, sqlite3.OperationalError):
        code = getattr(error, 'sqlite_errorcode', 0) & 255
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            from fastapi import HTTPException
            raise HTTPException(status_code=503, detail="Database busy", headers={"Retry-After": "1"}) from error

def transaction(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        try:
            self.sql.execute("BEGIN IMMEDIATE")
            result = method(self, *args, **kwargs)
            self.sql.commit()
            return result
        except BaseException as e:
            self.sql.rollback()
            raise_if_busy(e)
            raise

    return wrapped

def existing_tracks(sql, track_ids):
    ids = list(set(track_ids))
    found = set()
    for start in range(0, len(ids), 900):
        batch = ids[start:start + 900]
        placeholders = ','.join('?' for _ in batch)
        rows = sql.execute(f"SELECT id FROM tracks WHERE id IN ({placeholders})", batch)
        found.update(row[0] for row in rows)
    return found

def repair_positions(sql, table, group, tie, group_id=None):
    where = f"WHERE {group} = :group_id" if group_id is not None else ""
    sql.execute(f"""
        WITH positions AS (
            SELECT rowid AS item, ROW_NUMBER() OVER (
                PARTITION BY {group} ORDER BY position, {tie}
            ) - 1 AS new_position FROM {table} {where}
        )
        UPDATE {table} SET position = (
            SELECT new_position FROM positions WHERE item = {table}.rowid
        ) WHERE rowid IN (SELECT item FROM positions)
        AND position != (SELECT new_position FROM positions WHERE item = {table}.rowid)
    """, {'group_id': group_id})

def sql_console():
    sql = open_connection()
    cursor = sql.cursor()

    cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")
    print(cursor.fetchall())

    while True:
        query = input("\nSQL> ")

        if query.lower() == "exit":
            break

        try:
            cursor.execute(query)
            if query.strip().lower().startswith("select"):
                rows = cursor.fetchall()

                for row in rows:
                    print(row)
            else:
                sql.commit()
                print("OK")

        except Exception as e:
            logger.error(f"Ошибка SQL: {e}")
            print("Ошибка:", e)
    sql.close()
