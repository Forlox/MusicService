from Database import get_connection
from pathlib import Path
import shutil
import logging

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File

import MusicManager.interface as music
from Authentication.Auth import get_current_user, require_roles, require_active_user, get_admin_user
from MusicManager.FileManager import ALLOWED_EXTENSIONS, MUSIC_DIR

logger = logging.getLogger(__name__)

track_router = APIRouter(
    prefix="/tracks",
    tags=["Tracks"],
    dependencies=[Depends(get_current_user)],
)

@track_router.get("/search", dependencies=[Depends(require_active_user())])
async def search_tracks(query: str, sql=Depends(get_connection)):
    return music.search_tracks(sql, query)

@track_router.get("/{track_id}", dependencies=[Depends(require_active_user())])
async def get_track_by_id(track_id: int, sql=Depends(get_connection)):
    return music.get_track_by_id(sql, track_id)

@track_router.get("/album", dependencies=[Depends(require_active_user())])
async def get_album(album: str, author: str | None = None, sql=Depends(get_connection)):
    return music.get_tracks_by_album(sql, album, author)

@track_router.get("/author", dependencies=[Depends(require_active_user())])
async def get_author_tracks(author: str, sql=Depends(get_connection)):
    return music.get_tracks_by_author(sql, author)

@track_router.get('/', dependencies=[Depends(require_active_user())])
async def track_list(sql=Depends(get_connection)):
    return music.get_track_list(sql)

@track_router.post("/add", dependencies=[Depends(require_roles("upload"))],
                   description="Требует роль upload. Существование файла проверяет по метаданным: название, автор, альбом, год.")
async def add_music_file(file: UploadFile = File(...), sql=Depends(get_connection)):
    extension = Path(file.filename).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Поддерживаемые файлы: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    destination = MUSIC_DIR / file.filename

    try:
        with destination.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    finally:
        await file.close()

    added = music.add_music_file(sql, destination)

    if not added:
        destination.unlink(missing_ok=True)
        logger.warning(f"Файл {file.filename} не добавлен (дубликат по метаданным)")
        raise HTTPException(
            status_code=409,
            detail="Такой трек уже существует."
        )

    logger.info(f"Загружен трек: {file.filename}")
    return {
        "message": "Файл успешно загружен.",
        "filename": file.filename
    }

@track_router.delete("/{track_id}", dependencies=[Depends(require_roles("manage"))])
async def delete_track(track_id: int, sql=Depends(get_connection)):
    deleted = music.delete_track_by_id(sql, track_id)
    logger.info(f"Запрос удаления трека {track_id}: {'удален' if deleted else 'не удален'}")
    return {"deleted": deleted}