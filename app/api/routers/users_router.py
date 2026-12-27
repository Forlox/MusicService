from Database import get_connection
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
import logging

from Authentication.Auth import get_current_user, get_admin_user
import Users.interface as users

logger = logging.getLogger(__name__)

user_router = APIRouter(
    prefix="/users",
    tags=["Users"]
)

# Статические пути объявляются до динамических /{user_id},
# иначе "/roles", "/sync", "/" матчатся как user_id.

@user_router.get("/me", description='Возвращает данные о пользователе по токену. Так же возвращает список roles')
async def me(current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    return users.get_current_user_info(sql, current_user)

@user_router.get("/roles", description='Возвращает все роли в реалме')
async def list_roles(admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.list_realm_roles(sql, admin)

@user_router.post("/sync")
async def sync_users(admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.sync_all_users(sql, admin)

class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str
    password: str
    email: str = ""
    first_name: str = ""
    last_name: str = ""

@user_router.post("/")
async def create_user(
    user: NewUser,
    request: Request,
    admin: dict = Depends(get_admin_user),
    sql=Depends(get_connection),
):
    if "password" in request.query_params:
        raise HTTPException(status_code=400, detail="Password must be sent in the JSON body")

    return users.create_new_user(
        sql, user.username, user.password, user.email, user.first_name, user.last_name, admin
    )

@user_router.get("/")
async def list_users(admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.list_all_users(sql, admin)

@user_router.get("/{user_id}")
async def get_user(user_id: str, current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    return users.get_user_by_id(sql, user_id, current_user)

@user_router.put("/{user_id}")
async def update_user(
    user_id: str,
    username: str | None = None, #TODO автонастройка при первом запуске: возможность изменять такие поля (пока только username не дает менять)
    email: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    enabled: bool | None = None,
    current_user: dict = Depends(get_current_user),
    sql=Depends(get_connection),
):
    return users.update_user(
        sql,
        user_id,
        current_user,
        username,
        email,
        first_name,
        last_name,
        enabled,
    )

@user_router.put("/{user_id}/active")
async def set_active(user_id: str, active: bool, current_user: dict = Depends(get_current_user), sql=Depends(get_connection)):
    result = users.set_active(sql, user_id, current_user, active)
    logger.info(f"Пользователь {user_id} изменен статус active={active}")
    return result

@user_router.delete("/{user_id}")
async def delete_user(user_id: str, admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.delete_user_by_id(sql, user_id, admin)

@user_router.post("/{user_id}/admin")
async def assign_admin(user_id: str, admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.assign_admin_role(sql, user_id, admin)

@user_router.delete("/{user_id}/admin")
async def remove_admin(user_id: str, admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.remove_admin_role(sql, user_id, admin)

@user_router.post("/{user_id}/roles")
async def assign_role(user_id: str, role: str, admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.assign_realm_role(sql, user_id, role, admin)

@user_router.delete("/{user_id}/roles")
async def remove_role(user_id: str, role: str, admin: dict = Depends(get_admin_user), sql=Depends(get_connection)):
    return users.remove_realm_role(sql, user_id, role, admin)