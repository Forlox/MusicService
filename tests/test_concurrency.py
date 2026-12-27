import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Authentication import Auth


def test_keycloak_clients_are_isolated_between_threads():
    barrier = Barrier(2)
    admin = Auth.AdminClient()
    openid = Auth.OpenIDClient()

    def get_clients():
        first = (admin.identity, openid.identity)
        barrier.wait()
        assert first == (admin.identity, openid.identity)
        return first

    class Client:
        def __init__(self, **kwargs):
            self.identity = object()

    with patch.object(Auth, 'KeycloakAdmin', Client), patch.object(Auth, 'KeycloakOpenID', Client):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: get_clients(), range(2)))

    assert first[0] is not second[0]
    assert first[1] is not second[1]
