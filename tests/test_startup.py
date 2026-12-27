import asyncio
import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException
from keycloak.exceptions import KeycloakGetError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from api.api import app
from Authentication import Keycloak


class StartupTests(unittest.TestCase):
    def test_startup_uses_and_closes_own_connection(self):
        import Database
        connections = []
        open_connection = Database.open_connection

        def connect():
            connection = open_connection()
            connections.append(connection)
            return connection

        async def run():
            async with app.router.lifespan_context(app):
                with self.assertRaises(sqlite3.ProgrammingError):
                    connections[0].execute('SELECT 1')

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(Database, 'DB_PATH', str(Path(tmp) / 'test.db')), \
                 patch.object(Database, 'open_connection', side_effect=connect), \
                 patch.object(Keycloak, 'configure_keycloak'), \
                 patch('MusicManager.MusicManager.MusicManager.organize_files'):
                asyncio.run(run())

            connection = sqlite3.connect(str(Path(tmp) / 'test.db'))
            tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            connection.close()
            self.assertIn(('tracks',), tables)

            from Playlist.interface import list_playlists
            connection = sqlite3.connect(str(Path(tmp) / 'test.db'))
            connection.row_factory = sqlite3.Row
            playlists = list_playlists(connection, {'sub': 'user'})
            connection.close()

            self.assertEqual(playlists, [])

    def test_request_connections_are_isolated_and_closed(self):
        import Database

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(Database, 'DB_PATH', str(Path(tmp) / 'test.db')):
                first = Database.get_connection()
                second = Database.get_connection()
                writer = next(first)
                reader = next(second)
                writer.execute('CREATE TABLE items (id INTEGER)')
                writer.execute('INSERT INTO items VALUES (1)')

                self.assertEqual(reader.execute('SELECT count(*) FROM items').fetchone()[0], 0)
                first.close()
                second.close()

                with self.assertRaises(sqlite3.ProgrammingError):
                    writer.execute('SELECT 1')
                with self.assertRaises(sqlite3.ProgrammingError):
                    reader.execute('SELECT 1')

    def test_retries_server_errors_in_each_startup_step(self):
        events = []
        admin = Mock()
        users = Mock()
        admin.get_realm.side_effect = [KeycloakGetError(response_code=503), None]
        users._ensure_roles_exist.side_effect = lambda: events.append('roles')
        provider_error = KeycloakGetError(response_code=503)
        wrapped = HTTPException(status_code=500, detail='Keycloak error')
        wrapped.__cause__ = provider_error
        users.sync_all_users.side_effect = [wrapped, None]

        with patch.object(Keycloak, 'keycloak_admin', admin), \
             patch.object(Keycloak, 'configure_basic_scope'), \
             patch.object(Keycloak, 'configure_lightweight_tokens'), \
             patch.object(Keycloak, 'configure_token_settings'), \
             patch.object(Keycloak.time, 'sleep'):
            Keycloak.configure_keycloak(users)

        self.assertEqual(admin.get_realm.call_count, 2)
        self.assertEqual(users.sync_all_users.call_count, 2)
        self.assertEqual(events, ['roles'])

    def test_client_error_is_not_retried(self):
        admin = Mock()
        admin.get_realm.side_effect = KeycloakGetError(response_code=403)

        with patch.object(Keycloak, 'keycloak_admin', admin):
            with self.assertRaises(KeycloakGetError):
                Keycloak.configure_keycloak(Mock())

        self.assertEqual(admin.get_realm.call_count, 1)

    def test_deadline_stops_before_another_attempt(self):
        admin = Mock()
        admin.connect.side_effect = KeycloakGetError(response_code=503)

        with patch.object(Keycloak, 'keycloak_admin', admin), \
             patch.object(Keycloak.time, 'monotonic', side_effect=[0, 0, 119, 120]), \
             patch.object(Keycloak.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                Keycloak.configure_keycloak(Mock())

        self.assertEqual(admin.connect.call_count, 1)
