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

def transaction(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        self.sql.execute("BEGIN IMMEDIATE")
        try:
            result = method(self, *args, **kwargs)
            self.sql.commit()
            return result
        except BaseException:
            self.sql.rollback()
            raise

    return wrapped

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
