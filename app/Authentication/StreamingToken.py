import secrets
import time
import logging
from threading import Lock

logger = logging.getLogger(__name__)

tokens = {}
tokens_lock = Lock()


def _prune_expired(now):
    for token, data in list(tokens.items()):
        if data['expires'] <= now:
            del tokens[token]


def create_stream_token(user_id: str, track_id: int, token_lifetime=600):
    with tokens_lock:
        now = time.monotonic()
        _prune_expired(now)
        token = secrets.token_urlsafe(32)
        while token in tokens:
            token = secrets.token_urlsafe(32)
        tokens[token] = {
            "user_id": user_id,
            "track_id": track_id,
            "expires": now + max(0, min(token_lifetime, 600))
        }
    logger.debug(f"Создан stream-токен для user={user_id}, track={track_id}")
    return token


def verify_stream_token(token: str, track_id: int):
    with tokens_lock:
        _prune_expired(time.monotonic())
        data = tokens.get(token)
        if not data or data["track_id"] != track_id:
            return False
        return dict(data)


def revoke_user_tokens(user_id):
    with tokens_lock:
        for token, data in list(tokens.items()):
            if data['user_id'] == user_id:
                del tokens[token]
