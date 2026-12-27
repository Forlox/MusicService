from fastapi import HTTPException, status
import json
import logging
from Playlist.Playlist import Playlist

logger = logging.getLogger(__name__)

def _get_cursor(sql):
    return sql.cursor()

def _get_logins(sql, keycloak_ids):
    """Возвращает {keycloak_id: login} для переданных id"""
    if not keycloak_ids:
        return {}
    cursor = _get_cursor(sql)
    placeholders = ",".join("?" * len(keycloak_ids))
    cursor.execute(
        f"SELECT keycloak_id, login FROM users WHERE keycloak_id IN ({placeholders})",
        tuple(keycloak_ids),
    )
    return {row["keycloak_id"]: row["login"] for row in cursor.fetchall()}

def check_owner_permission(sql, playlist_id: int, current_user: dict):
    """Проверяет, является ли пользователь владельцем плейлиста (кроме админов)"""
    pl = Playlist(sql)
    try:
        owners = pl.get_owners(playlist_id)
        user_id = current_user.get("sub")
        is_admin = "admin" in current_user.get("realm_access", {}).get("roles", [])

        if is_admin:
            return

        if user_id not in owners:
            logger.warning(f"Отказано в доступе: пользователь {user_id} не владелец плейлиста {playlist_id}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"User {user_id} is not an owner of playlist {playlist_id}"
            )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )


def create(sql, name, owner_id=None, track_ids=None):
    pl = Playlist(sql)
    playlist_id, not_added = pl.create(name, owner_id, track_ids)

    return {
        "playlist_id": playlist_id,
        "not_added": not_added,
        "message": (
            f"Создан плейлист с id: {playlist_id}"
            if not not_added
            else f"Создан плейлист с id: {playlist_id}. Не добавлены треки: {not_added}"
        )
    }

def delete(sql, playlist_id: int):
    pl = Playlist(sql)
    return {"message": pl.delete(playlist_id)}

def add_owner(sql, playlist_id, user_id):
    pl = Playlist(sql)
    return {"added": pl.add_owner(playlist_id, user_id)}

def add_tracks(sql, playlist_id, track_ids):
    pl = Playlist(sql)
    added, not_added = pl.add_tracks(playlist_id, track_ids)

    return {
        "added": added,
        "not_added": not_added
    }

def remove_track(sql, playlist_id, track_id):
    pl = Playlist(sql)
    return {"removed": pl.remove_track(playlist_id, track_id)}

def rename(sql, playlist_id, new_name):
    pl = Playlist(sql)
    return {"renamed": pl.rename(playlist_id, new_name)}

def set_main_owner(sql, playlist_id, user_id):
    pl = Playlist(sql)
    return {"changed": pl.set_main_owner(playlist_id, user_id)}

def get_owners(sql, playlist_id):
    pl = Playlist(sql)
    owners = pl.get_owners(playlist_id)
    logins = _get_logins(sql, owners)
    return {
        "owners": owners,
        "owners_logins": [logins.get(user_id) for user_id in owners],
    }

def get_main_owner(sql, playlist_id):
    pl = Playlist(sql)
    owners = pl.get_owners(playlist_id)
    main_owner = owners[0] if owners else None
    logins = _get_logins(sql, [main_owner]) if main_owner else {}
    return {
        "owner": main_owner,
        "owner_logins": logins.get(main_owner) if main_owner else None,
    }

def list_playlists(sql, current_user: dict = None):
    """Возвращает плейлисты. Обычный пользователь видит только свои, админ - все"""
    cursor = _get_cursor(sql)
    cursor.execute("""
        SELECT p.id, p.name, p.owners, p.created_at, 
               COUNT(pt.track_id) as track_count
        FROM playlists p
        LEFT JOIN playlist_tracks pt ON p.id = pt.playlist_id
        GROUP BY p.id, p.name, p.owners, p.created_at
        ORDER BY p.created_at DESC
    """)

    playlists = [dict(row) for row in cursor.fetchall()]

    for pl in playlists:
        pl["owners"] = json.loads(pl["owners"])

    if current_user is not None:
        user_id = current_user.get("sub")
        is_admin = "admin" in current_user.get("realm_access", {}).get("roles", [])
        if not is_admin:
            playlists = [playlist for playlist in playlists if user_id in playlist["owners"]]

    owner_ids = {uid for pl_ in playlists for uid in pl_["owners"]}
    logins = _get_logins(sql, list(owner_ids))
    for pl in playlists:
        pl["owners_logins"] = [logins.get(uid) for uid in pl["owners"]]
    return playlists

def track_list(sql, playlist_id):
    cursor = _get_cursor(sql)
    cursor.execute("""
        SELECT 
            t.id,
            t.title,
            t.author,
            t.album,
            t.year,
            t.length,
            pt.position,
            pt.added_at
        FROM playlist_tracks pt
        JOIN tracks t ON pt.track_id = t.id
        WHERE pt.playlist_id = ?
        ORDER BY pt.position ASC, pt.added_at ASC, pt.track_id ASC
    """, (playlist_id,))
    return [dict(row) for row in cursor.fetchall()]