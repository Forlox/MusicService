from Database import get_connection
from fastapi import APIRouter, Depends, HTTPException, status
import logging

from Authentication.Auth import get_current_user, require_active_user
import Playlist.interface as playlist

logger = logging.getLogger(__name__)

playlist_router = APIRouter(prefix="/playlist", tags=["Playlist"], dependencies=[Depends(require_active_user())])

# TODO мб реализовать публичность плейлистов

@playlist_router.post("/")
async def playlist_create(
    playlist_name: str,
    track_ids: list[int] | None = None,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    owner_id = current_user["sub"]
    logger.info(f"Пользователь {owner_id} создаёт плейлист '{playlist_name}'")
    return playlist.create(sql, playlist_name, owner_id, track_ids)

@playlist_router.post("/{playlist_id}/owners")
async def playlist_add_owner(
    playlist_id: int,
    user_id: str,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.add_owner(sql, playlist_id, user_id)

@playlist_router.get("/{playlist_id}")
async def playlist_track_list(
    playlist_id: int,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.track_list(sql, playlist_id)

@playlist_router.post("/{playlist_id}/tracks")
async def playlist_add_tracks(
    playlist_id: int,
    track_ids: list[int],
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.add_tracks(sql, playlist_id, track_ids)

@playlist_router.delete("/{playlist_id}/tracks")
async def playlist_remove_track(
    playlist_id: int,
    track_id: int,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.remove_track(sql, playlist_id, track_id)

@playlist_router.put("/{playlist_id}")
async def playlist_rename(
    playlist_id: int,
    new_name: str,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.rename(sql, playlist_id, new_name)

@playlist_router.put("/{playlist_id}/main-owner")
async def playlist_set_main_owner(
    playlist_id: int,
    user_id: str,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.set_main_owner(sql, playlist_id, user_id)

@playlist_router.get("/{playlist_id}/owners")
async def playlist_get_owners(playlist_id: int, current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.get_owners(sql, playlist_id)

@playlist_router.get("/{playlist_id}/main-owner")
async def playlist_get_main_owner(
    playlist_id: int,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.get_main_owner(sql, playlist_id)

@playlist_router.get("/")
async def playlist_list(
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    return playlist.list_playlists(sql, current_user)

@playlist_router.delete("/{playlist_id}")
async def playlist_delete(
    playlist_id: int,
    current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    playlist.check_owner_permission(sql, playlist_id, current_user)
    return playlist.delete(sql, playlist_id)