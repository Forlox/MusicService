from Database import raise_if_busy
from typing import Optional
from fastapi import HTTPException
from Users.UserManager import UserManager
from Authentication.Auth import has_role
import logging

logger = logging.getLogger(__name__)


def get_current_user_info(sql, current_user: dict) -> dict:
    user_manager = UserManager(sql)
    try:
        return user_manager.get_user(current_user["sub"])
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        logger.error("Ошибка получения данных пользователя")
        raise HTTPException(status_code=500, detail="Error getting user info")


def update_user(sql, user_id: str, current_user: dict,
                username: Optional[str] = None,
                email: Optional[str] = None,
                first_name: Optional[str] = None,
                last_name: Optional[str] = None,
                enabled: Optional[bool] = None) -> dict:
    """
    Обновляет данные пользователя. Если текущий пользователь не админ,
    он может обновлять только свой профиль (user_id должен совпадать с sub).
    """
    user_manager = UserManager(sql)
    # Проверка прав
    if current_user.get("sub") != user_id:
        if not has_role(current_user, "admin"):
            raise HTTPException(status_code=403, detail="Not enough permissions to update this user")

    if enabled is not None and not has_role(current_user, "admin"):
        raise HTTPException(status_code=403, detail="Admin role required")

    # Собираем обновления
    updates = {}
    if username is not None:
        updates["username"] = username
    if email is not None:
        updates["email"] = email
    if first_name is not None:
        updates["firstName"] = first_name
    if last_name is not None:
        updates["lastName"] = last_name
    if enabled is not None:
        updates["enabled"] = enabled

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    try:
        return user_manager.update_user(user_id, **updates)
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Update failed")

def set_active(sql, keycloak_id: str, current_user: dict, active: bool):
    return update_user(sql, keycloak_id, current_user, enabled=active)

def delete_user_by_id(sql, user_id: str, current_user: dict) -> dict:
    user_manager = UserManager(sql)
    if not has_role(current_user, "admin"):
        raise HTTPException(status_code=403, detail="Admin role required")
    try:
        user_manager.delete_user(user_id)
        logger.info(f"Пользователь {user_id} удален администратором {current_user.get('sub')}")
        return {"status": "deleted", "user_id": user_id}
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        logger.error("Ошибка удаления пользователя")
        raise HTTPException(status_code=500, detail="Deletion failed")


def get_user_by_id(sql, user_id: str, current_user: dict) -> dict:
    """
    Возвращает данные пользователя по ID.
    Доступно самому пользователю или администратору.
    """
    user_manager = UserManager(sql)
    if current_user.get("sub") != user_id:
        if not has_role(current_user, "admin"):
            raise HTTPException(status_code=403, detail="Not enough permissions to view this user")

    try:
        return user_manager.get_user(user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Error getting user")


# - Операции для админов -
def create_new_user(sql, username: str, password: str,
                    email: str = "", first_name: str = "", last_name: str = "",
                    admin_user: dict = None) -> dict:
    """
    Создаёт нового пользователя. Доступно только администраторам.
    Параметр admin_user передаётся из зависимости get_admin_user для проверки прав.
    """
    user_manager = UserManager(sql)
    try:
        return user_manager.create_user(username, password, email, first_name, last_name)
    except HTTPException:
        raise
    except Exception:
        logger.error("Ошибка создания пользователя")
        raise HTTPException(status_code=500, detail="User creation failed")

def is_admin(sql, user_id: str) -> bool:
    user_manager = UserManager(sql)
    return user_manager.is_admin(user_id)

def assign_admin_role(sql, user_id: str, admin_user: dict) -> dict:
    """Назначает пользователю роль admin"""
    user_manager = UserManager(sql)
    try:
        if not is_admin(sql, user_id):
            user_manager.assign_admin_role(user_id)
            return {"status": "admin assigned", "user_id": user_id}
        else:
            user_manager.sync_admin_role(user_id)
            return {"status": "user is already an admin", "user_id": user_id}
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        logger.error("Не удалось назначить роль admin пользователю")
        raise HTTPException(status_code=500, detail="Failed to assign admin role")

def remove_admin_role(sql, user_id: str, admin_user: dict) -> dict:
    """Убирает у пользователя роль admin"""
    user_manager = UserManager(sql)
    try:
        if is_admin(sql, user_id):
            user_manager.remove_admin_role(user_id)
            return {"status": "admin removed", "user_id": user_id}
        else:
            user_manager.sync_admin_role(user_id)
            return {"status": "user is already not admin", "user_id": user_id}
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        logger.error("Не удалось снять роль admin у пользователя")
        raise HTTPException(status_code=500, detail="Failed to remove admin role")

def list_all_users(sql, admin_user: dict) -> list:
    user_manager = UserManager(sql)
    try:
        return user_manager.get_all_users()
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Failed to get users list")

def sync_all_users(sql, admin_user: dict) -> dict:
    """Синхронизация локальной БД с Keycloak"""
    user_manager = UserManager(sql)
    try:
        return user_manager.sync_all_users()
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Sync failed")

def list_realm_roles(sql, admin_user: dict) -> list:
    user_manager = UserManager(sql)
    try:
        return user_manager.list_realm_roles()
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Failed to get roles")

def assign_realm_role(sql, user_id: str, role: str, admin_user: dict) -> dict:
    user_manager = UserManager(sql)
    try:
        status = user_manager.assign_role(user_id, role)
        return {"user_id": user_id, "role": role, "status": status}
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Failed to assign role")

def remove_realm_role(sql, user_id: str, role: str, admin_user: dict) -> dict:
    user_manager = UserManager(sql)
    try:
        status = user_manager.remove_role(user_id, role)
        return {"user_id": user_id, "role": role, "status": status}
    except HTTPException:
        raise
    except Exception as e:
        raise_if_busy(e)
        raise HTTPException(status_code=500, detail="Failed to remove role")