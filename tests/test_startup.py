import asyncio
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException
from keycloak.exceptions import KeycloakGetError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from api.api import app
from Authentication import Keycloak


class StartupTests(unittest.TestCase):
    def test_startup_order_and_shutdown(self):
        events = []

        class Tables:
            def create_sql_tables(self):
                events.append('table')

        class Music:
            def organize_files(self):
                events.append('music')

        async def run():
            async with app.router.lifespan_context(app):
                events.append('ready')

        tables = ['Users.Users.Users', 'MusicManager.MusicManager.Music_DB_Manager',
                  'Playlist.Playlist.Playlist', 'Queue.Queue.Queue']
        with ExitStack() as stack:
            for name in tables:
                stack.enter_context(patch(name, Tables))
            stack.enter_context(patch('logging_config.configure_logging'))
            stack.enter_context(patch('Users.UserManager.UserManager'))
            stack.enter_context(patch('MusicManager.MusicManager.MusicManager', Music))
            stack.enter_context(patch('Authentication.Keycloak.configure_keycloak',
                                      side_effect=lambda users: events.append('keycloak')))
            stack.enter_context(patch('Database.Database.close_connection',
                                      side_effect=lambda: events.append('close')))
            asyncio.run(run())

        self.assertEqual(events, ['table'] * 4 + ['keycloak', 'music', 'ready', 'close'])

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
