from Database import get_connection, raise_if_busy
from pathlib import Path
import ntpath
import logging

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File

import MusicManager.interface as music
from Authentication.Auth import get_current_user, require_roles, require_active_user, get_admin_user
from MusicManager.FileManager import ALLOWED_EXTENSIONS
from MusicManager.MusicManager import MusicManager

logger = logging.getLogger(__name__)

track_router = APIRouter(
    prefix="/tracks",
    tags=["Tracks"],
    dependencies=[Depends(get_current_user)],
)

def catalog_query(method, *args):
    try:
        return method(*args)
    except Exception as e:
        raise_if_busy(e)
        logger.error("Ошибка получения данных каталога")
        raise HTTPException(status_code=500, detail="Catalog error")

@track_router.get("/search", dependencies=[Depends(require_active_user())])
def search_tracks(query: str, sql=Depends(get_connection)):
    return catalog_query(music.search_tracks, sql, query)

@track_router.get("/album", dependencies=[Depends(require_active_user())])
def get_album(album: str, author: str | None = None, sql=Depends(get_connection)):
    return catalog_query(music.get_tracks_by_album, sql, album, author)

@track_router.get("/author", dependencies=[Depends(require_active_user())])
def get_author_tracks(author: str, sql=Depends(get_connection)):
    return catalog_query(music.get_tracks_by_author, sql, author)

@track_router.get('/', dependencies=[Depends(require_active_user())])
def track_list(sql=Depends(get_connection)):
    return catalog_query(music.get_track_list, sql)

@track_router.get("/{track_id}", dependencies=[Depends(require_active_user())])
def get_track_by_id(track_id: int, sql=Depends(get_connection)):
    track = catalog_query(music.get_track_by_id, sql, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return track

@track_router.post("/add", dependencies=[Depends(require_roles("upload"))],
                   description="Требует роль upload. Существование файла проверяет по метаданным: название, автор, альбом, год.")
def add_music_file(file: UploadFile = File(...), sql=Depends(get_connection)):
    filename = file.filename or ''
    extension = Path(filename).suffix.lower()

    if (not filename or filename in {'.', '..'} or ntpath.basename(filename) != filename
            or '/' in filename or '\\' in filename or ':' in filename
            or filename.rstrip(' .') != filename or any(ord(char) < 32 for char in filename)):
        file.file.close()
        raise HTTPException(status_code=400, detail="Некорректное имя файла")

    if extension not in ALLOWED_EXTENSIONS:
        file.file.close()
        raise HTTPException(status_code=400, detail=f"Поддерживаемые файлы: {', '.join(sorted(ALLOWED_EXTENSIONS))}")

    try:
        result = MusicManager(sql).upload_file(file.file, filename)
    finally:
        file.file.close()

    if result == 'invalid':
        raise HTTPException(status_code=400, detail="Не удалось прочитать файл")
    if result in {'duplicate', 'collision'}:
        raise HTTPException(status_code=409, detail="Такой трек или файл уже существует.")

    logger.info(f"Загружен трек: {file.filename}")
    return {
        "message": "Файл успешно загружен.",
        "filename": file.filename
    }

@track_router.delete("/{track_id}", dependencies=[Depends(require_roles("manage"))])
def delete_track(track_id: int, sql=Depends(get_connection)):
    deleted = music.delete_track_by_id(sql, track_id)
    logger.info(f"Запрос удаления трека {track_id}: {'удален' if deleted else 'не удален'}")
    return {"deleted": deleted}