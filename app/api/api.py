from pathlib import Path
import json
import sqlite3
from contextlib import asynccontextmanager
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / '.env')

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasicCredentials
from keycloak.exceptions import KeycloakAuthenticationError, KeycloakError, KeycloakPostError
from Authentication.Auth import basic_scheme, keycloak_openid
from Database import raise_if_busy
from api.routers.tracks_router import track_router
from api.routers.users_router import user_router
from api.routers.playlist_router import playlist_router
from api.routers.stream_router import stream_router
from api.routers.queue_router import queue_router
import logging

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app):
    from logging_config import configure_logging
    from Database import open_connection, repair_positions
    from Users.Users import Users
    from MusicManager.MusicManager import MusicManager, Music_DB_Manager
    from Playlist.Playlist import Playlist
    from Queue.Queue import Queue
    from Authentication.Keycloak import configure_keycloak
    from Users.UserManager import UserManager

    configure_logging()
    sql = open_connection()
    try:
        for manager in (Users(sql), Music_DB_Manager(sql), Playlist(sql), Queue(sql)):
            manager.create_sql_tables()
        sql.execute("BEGIN IMMEDIATE")
        try:
            repair_positions(sql, 'queue_tracks', 'queue_id', 'id')
            repair_positions(sql, 'playlist_tracks', 'playlist_id', 'added_at, track_id')
            sql.commit()
        except BaseException:
            sql.rollback()
            raise
        configure_keycloak(UserManager(sql))
        MusicManager(sql).organize_files()
    finally:
        sql.close()
    yield

app = FastAPI(lifespan=lifespan)

@app.exception_handler(sqlite3.OperationalError)
async def database_error(request: Request, error: sqlite3.OperationalError):
    try:
        raise_if_busy(error)
    except HTTPException as e:
        return JSONResponse(status_code=e.status_code, content={"detail": e.detail}, headers=e.headers)
    return JSONResponse(status_code=500, content={"detail": "Database error"})

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    if request.method == 'POST' and request.url.path.rstrip('/') == '/users':
        details = [{key: item[key] for key in ('type', 'loc', 'msg') if key in item}
                   for item in error.errors()]
        return JSONResponse(status_code=422, content={'detail': details})
    return await request_validation_exception_handler(request, error)

# TODO
#  нужны эндпоинты:
#  - публичный для регистрации со всеми проверками
#  - настройка стриминга/скачивания в разных форматах сжатия

@app.post("/token")
def get_token(credentials: HTTPBasicCredentials = Depends(basic_scheme)):
    try:
        token = keycloak_openid.token(
            username=credentials.username,
            password=credentials.password
        )
        access_token = token.get("access_token") if isinstance(token, dict) else None
        if not isinstance(access_token, str) or not access_token.strip():
            logger.warning("Некорректный ответ сервиса аутентификации")
            raise HTTPException(status_code=502, detail="Invalid authentication service response")
        logger.info(f"Выдан токен пользователю {credentials.username}")
        return {"access_token": access_token, "token_type": "bearer"}
    except KeycloakAuthenticationError:
        logger.warning("Неудачная попытка входа")
        raise HTTPException(status_code=401, detail="Invalid credentials")
    except KeycloakPostError as e:
        try:
            body = json.loads(e.response_body or b'')
        except (ValueError, TypeError, UnicodeDecodeError):
            body = None
        if e.response_code == 400 and isinstance(body, dict) and body.get('error') == 'invalid_grant':
            logger.warning("Неудачная попытка входа")
            raise HTTPException(status_code=401, detail="Invalid credentials") from e
        logger.warning("Сервис аутентификации недоступен")
        raise HTTPException(status_code=503, detail="Authentication service unavailable") from e
    except KeycloakError:
        logger.warning("Сервис аутентификации недоступен")
        raise HTTPException(status_code=503, detail="Authentication service unavailable")
    except HTTPException:
        raise
    except Exception:
        logger.warning("Некорректный ответ сервиса аутентификации")
        raise HTTPException(status_code=502, detail="Invalid authentication service response")

app.include_router(user_router)
app.include_router(track_router)
app.include_router(playlist_router)
app.include_router(queue_router)
app.include_router(stream_router)