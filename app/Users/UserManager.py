from Database import raise_if_busy
import logging
import time
from functools import wraps
from threading import RLock
from typing import Optional, List, Dict, Any
from fastapi import HTTPException, status
from keycloak.exceptions import KeycloakError

from Authentication.Auth import keycloak_admin, keycloak_openid, KEYCLOAK_CLIENT_ID
from Users.Users import Users
from Authentication.StreamingToken import revoke_user_tokens

# Настройка логирования
logger = logging.getLogger(__name__)

ROLE_DESCRIPTIONS = {
    "upload": "Загрузка новых треков в библиотеку",
    "manage": "Управление музыкальной библиотекой (удаление треков)",
    "admin": "Полный доступ и администрирование сервиса",
}


account_lock = RLock()


def account_change(method):
    @wraps(method)
    def wrapped(*args, **kwargs):
        with account_lock:
            return method(*args, **kwargs)
    return wrapped


def provider_error(error):
    code = getattr(error, 'response_code', None)
    if code == 409:
        return HTTPException(status_code=409, detail="User already exists")
    if code == 403:
        return HTTPException(status_code=403, detail="Keycloak denied the request")
    if code == 404:
        return HTTPException(status_code=404, detail="User not found")
    if not code or code == 429 or code >= 500:
        return HTTPException(status_code=503, detail="Keycloak unavailable")
    return HTTPException(status_code=502, detail="Keycloak request failed")


class UserManager:
    def __init__(self, sql):
        self.keycloak = keycloak_admin
        self.local = Users(sql)
        self.openid = keycloak_openid

    def _ensure_roles_exist(self):
        """Создает роли в Кейклок если их нет"""
        required_roles = [
            "upload",
            "manage"
        ]

        existing_roles = self.keycloak.get_realm_roles()
        existing_role_names = {role["name"] for role in existing_roles}
        for role_name in required_roles:
            if role_name not in existing_role_names:
                self.keycloak.create_realm_role({
                    "name": role_name,
                    "description": ROLE_DESCRIPTIONS[role_name],
                })

    def _get_local_user_by_keycloak_id(self, keycloak_id: str) -> Optional[Dict]:
        """Возвращает локального пользователя как словарь или None"""
        row = self.local.get_user_by_keycloak_id(keycloak_id)
        if not row:
            return None
        columns = ['id', 'keycloak_id', 'login', 'created_at', 'last_login', 'is_admin', 'is_active', 'is_uncertain']
        return dict(zip(columns, row))

    def _get_keycloak_user(self, keycloak_id: str) -> Optional[Dict]:
        try:
            return self.keycloak.get_user(keycloak_id)
        except KeycloakError as e:
            if e.response_code == 404:
                return None
            logger.warning("Не удалось получить пользователя из Keycloak")
            raise provider_error(e) from e

    def _user_roles(self, keycloak_id, client_id=None, deadline=None):
        def check_deadline():
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeError("Keycloak недоступен в течение 120 секунд")

        try:
            check_deadline()
            if client_id is None:
                client_id = self.keycloak.get_client_id(KEYCLOAK_CLIENT_ID)
            if not client_id:
                raise HTTPException(status_code=503, detail="Keycloak client unavailable")
            check_deadline()
            realm = self.keycloak.get_composite_realm_roles_of_user(keycloak_id)
            check_deadline()
            client = self.keycloak.get_composite_client_roles_of_user(keycloak_id, client_id)
            check_deadline()
            return {role['name'] for role in realm + client}
        except KeycloakError as e:
            raise provider_error(e) from e

    @account_change
    def sync_single_user(self, keycloak_id: str) -> bool:
        """
        Синхронизирует пользователя: обновляет локальную запись по данным из Keycloak.
        Если пользователь отсутствует в Keycloak – удаляет локально.
        """
        kc_user = self._get_keycloak_user(keycloak_id)
        local_user = self._get_local_user_by_keycloak_id(keycloak_id)

        if not kc_user:
            if local_user:
                self.local.delete_local_user(keycloak_id)
                revoke_user_tokens(keycloak_id)
                logger.info(f"Deleted local user {keycloak_id} (not found in Keycloak)")
            return True

        is_admin = "admin" in self._user_roles(keycloak_id)
        is_active = kc_user.get("enabled") is True and not (local_user and local_user['is_uncertain'])
        username = kc_user.get("username")

        if local_user:
            self.local.update_local_user(
                keycloak_id,
                login=username,
                is_admin=is_admin,
                is_active=is_active
            )
            logger.info(f"Updated local user {keycloak_id}")
        else:
            self.local.create_local_user(
                keycloak_id=keycloak_id,
                login=username,
                is_admin=is_admin,
                is_active=is_active
            )
            logger.info(f"Created local user {keycloak_id}")
        if not is_active:
            revoke_user_tokens(keycloak_id)
        return True

    def create_user(self, username: str, password: str, email: str = "", first_name: str = "", last_name: str = "") -> Dict:
        """Создаёт пользователя в Keycloak и локальной БД"""
        if not username or not password:
            raise HTTPException(status_code=400, detail="Username and password are required")
        if len(password) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

        try:
            if self.keycloak.get_users({"username": username, "exact": True}):
                raise HTTPException(status_code=409, detail="Username already exists")
            if email and self.keycloak.get_users({"email": email, "exact": True}):
                raise HTTPException(status_code=409, detail="Email already exists")
        except KeycloakError as e:
            logger.warning("Не удалось проверить пользователя в Keycloak")
            raise provider_error(e) from e

        user_data = {
            "username": username,
            "enabled": False,
            "firstName": first_name,
            "lastName": last_name,
            "emailVerified": False,
        }
        if email:
            user_data["email"] = email

        try:
            new_user = self.keycloak.create_user(user_data, exist_ok=False)
        except KeycloakError as e:
            code = e.response_code
            if code and 400 <= code < 500 and code != 429:
                raise provider_error(e) from e
            logger.error("Результат создания в Keycloak неизвестен; требуется сверка")
            raise HTTPException(status_code=502, detail="User creation requires reconciliation") from e
        except Exception as e:
            raise_if_busy(e)
            logger.error("Результат создания в Keycloak неизвестен; требуется сверка")
            raise HTTPException(status_code=502, detail="User creation requires reconciliation") from e

        keycloak_id = new_user.get("id") if isinstance(new_user, dict) else new_user
        if not isinstance(keycloak_id, str) or not keycloak_id:
            logger.error("Keycloak не вернул идентификатор созданного пользователя; требуется сверка")
            raise HTTPException(status_code=502, detail="User creation requires reconciliation")

        try:
            self.keycloak.set_user_password(keycloak_id, password, temporary=False)
            if not self.local.create_local_user(keycloak_id=keycloak_id, login=username, is_admin=False, is_active=False):
                raise RuntimeError("Local user already exists")
        except Exception as e:
            self.local.sql.rollback()
            try:
                self.keycloak.delete_user(keycloak_id)
            except Exception:
                logger.error(f"Не удалось отменить создание пользователя {keycloak_id}; требуется сверка")
                raise HTTPException(status_code=502, detail="User creation requires reconciliation") from e
            if isinstance(e, KeycloakError):
                raise provider_error(e) from e
            raise_if_busy(e)
            logger.error("Не удалось создать локального пользователя")
            raise HTTPException(status_code=500, detail="Local database error") from e

        logger.info(f"Создан пользователь {keycloak_id}")
        return {
            "id": keycloak_id,
            "username": username,
            "email": email,
            "firstName": first_name,
            "lastName": last_name,
            "enabled": False,
            "roles": []
        }

    @account_change
    def update_user(self, keycloak_id: str, **kwargs) -> Dict:
        """
        Обновляет пользователя в Keycloak и локальной БД.
        Допустимые поля: username, email, firstName, lastName, enabled.
        """
        allowed_fields = {"username", "email", "firstName", "lastName", "enabled"} #Разрешаем только определённые поля для обновления
        payload = {k: v for k, v in kwargs.items() if k in allowed_fields}
        if not payload:
            raise HTTPException(status_code=400, detail="No valid fields to update")

        # Проверяем существование в Keycloak
        kc_user = self._get_keycloak_user(keycloak_id)
        if not kc_user:
            raise HTTPException(status_code=404, detail="User not found in Keycloak")

        if "enabled" in payload:
            if not self._get_local_user_by_keycloak_id(keycloak_id):
                raise HTTPException(status_code=409, detail="User state requires reconciliation")
            try:
                self.local.update_local_user(keycloak_id, is_active=False, is_uncertain=True)
                revoke_user_tokens(keycloak_id)
            except Exception as e:
                self.local.sql.rollback()
                raise_if_busy(e)
                raise HTTPException(status_code=500, detail="Local database error") from e

        # Обновляем в Keycloak
        try:
            self.keycloak.update_user(keycloak_id, payload)
            logger.info(f"Updated Keycloak user {keycloak_id}")
        except KeycloakError as e:
            logger.error("Keycloak update_user failed")
            raise provider_error(e) from e

        local_updates = {}
        if "username" in payload:
            local_updates["login"] = payload["username"]
        if "enabled" in payload:
            local_updates["is_active"] = payload["enabled"]
            local_updates["is_uncertain"] = False

        # Синхронизируем is_admin из Keycloak
        try:
            is_admin = self.is_admin(keycloak_id)
            local_updates["is_admin"] = is_admin
        except HTTPException:
            if "enabled" in payload:
                raise
            # Если не удалось получить роли, используем существующее значение
            local_user = self._get_local_user_by_keycloak_id(keycloak_id)
            if local_user:
                local_updates["is_admin"] = local_user.get("is_admin", False)

        if local_updates:
            try:
                self.local.update_local_user(keycloak_id, **local_updates)
                logger.info(f"Updated local user {keycloak_id}")
            except Exception as e:
                raise_if_busy(e)
                # Не откатываем Keycloak, но логируем
                logger.error(f"Local update failed for {keycloak_id}: {e}")
                raise HTTPException(status_code=500, detail="Local database error")

        updated = self._get_keycloak_user(keycloak_id)
        if "enabled" in payload:
            return updated or {}

    @account_change
    def delete_user(self, keycloak_id: str) -> None:
        """Удаляет пользователя из Keycloak и БД"""
        kc_user = self._get_keycloak_user(keycloak_id)
        if not kc_user:
            raise HTTPException(status_code=404, detail="User not found in Keycloak")
        if not self._get_local_user_by_keycloak_id(keycloak_id):
            raise HTTPException(status_code=409, detail="User state requires reconciliation")

        try:
            self.local.update_local_user(keycloak_id, is_active=False, is_uncertain=True)
            revoke_user_tokens(keycloak_id)
        except Exception as e:
            self.local.sql.rollback()
            raise_if_busy(e)
            raise HTTPException(status_code=500, detail="Local database error") from e

        try:
            self.keycloak.delete_user(keycloak_id)
        except KeycloakError as e:
            logger.error("Keycloak delete_user failed")
            raise provider_error(e) from e

        try:
            self.local.delete_local_user(keycloak_id)
        except Exception as e:
            self.local.sql.rollback()
            raise_if_busy(e)
            logger.error("Не удалось удалить локального пользователя; требуется сверка")
            raise HTTPException(status_code=500, detail="User state requires reconciliation") from e
        logger.info(f"Deleted user {keycloak_id}")

    def is_admin(self, keycloak_id: str) -> bool:
        return "admin" in self._user_roles(keycloak_id)

    def assign_admin_role(self, keycloak_id: str) -> None:
        """Назначает пользователю роль admin в Keycloak и обновляет is_admin в БД"""
        try:
            realm_roles = self.keycloak.get_realm_roles()
            admin_role = next((r for r in realm_roles if r["name"] == "admin"), None)
            if not admin_role:
                raise HTTPException(status_code=404, detail="Admin role not found in realm")
        except KeycloakError as e:
            logger.error("Keycloak get_realm_roles failed")
            raise provider_error(e) from e

        # Назначаем роль
        try:
            self.keycloak.assign_realm_roles(user_id=keycloak_id, roles=[admin_role])
            logger.info(f"Assigned admin role to {keycloak_id}")
        except KeycloakError as e:
            logger.error("Keycloak assign_realm_roles failed")
            raise provider_error(e) from e

        # Обновляем локально
        try:
            self.local.update_local_user(keycloak_id, is_admin=True)
            logger.info(f"Updated local admin flag for {keycloak_id}")
        except Exception as e:
            raise_if_busy(e)
            logger.error(f"Local update admin flag failed: {e}")
            # Не откатываем Keycloak, но логируем

    def remove_admin_role(self, keycloak_id: str) -> None:
        try:
            # Получаем роли пользователя
            user_roles = self.keycloak.get_realm_roles_of_user(keycloak_id)
            admin_role = next((r for r in user_roles if r["name"] == "admin"), None)
            if not admin_role:
                # Роль уже снята
                return
            self.keycloak.delete_realm_roles_of_user(user_id=keycloak_id, roles=[admin_role])
            logger.info(f"Removed admin role from {keycloak_id}")
        except KeycloakError as e:
            logger.error("Keycloak remove admin role failed")
            raise provider_error(e) from e

        # Обновляем локально
        try:
            self.local.update_local_user(keycloak_id, is_admin=False)
            logger.info(f"Updated local admin flag for {keycloak_id}")
        except Exception as e:
            raise_if_busy(e)
            logger.error(f"Local update admin flag failed: {e}")

    def get_user(self, keycloak_id: str) -> Dict:
        """Возвращает пользователя из Keycloak"""
        kc_user = self._get_keycloak_user(keycloak_id)
        if not kc_user:
            raise HTTPException(status_code=404, detail="User not found") #TODO поломано: при /users/roles дает эту ошибку

        roles = keycloak_admin.get_realm_roles_of_user(keycloak_id)
        kc_user["roles"] = [role["name"] for role in roles]

        # # Дополняем локальными данными, если нужно (например, created_at, last_login)
        # local_user = self._get_local_user_by_keycloak_id(keycloak_id)
        # if local_user:
        #     kc_user["local_created_at"] = local_user.get("created_at")
        #     kc_user["local_last_login"] = local_user.get("last_login")

        return kc_user

    def get_user_by_username(self, username: str) -> Optional[Dict]:
        """Ищет пользователя по username в Keycloak."""
        try:
            users = self.keycloak.get_users({"username": username, "exact": True})
            if not users:
                return None
            return users[0]
        except KeycloakError as e:
            logger.error("Keycloak get_users failed")
            raise provider_error(e) from e

    def get_all_users(self) -> List[Dict]:
        """Возвращает всех пользователей из Keycloak"""
        try:
            return self.keycloak.get_users()
        except KeycloakError as e:
            logger.error("Keycloak get_users failed")
            raise provider_error(e) from e

    @account_change
    def sync_all_users(self, deadline=None) -> Dict[str, int]:
        """Синхронизирует данные пользователей и роли из Keycloak."""
        stats = {"created": 0, "updated": 0, "deleted": 0}
        try:
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeError("Keycloak недоступен в течение 120 секунд")
            kc_users = self.keycloak.get_users()
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeError("Keycloak недоступен в течение 120 секунд")
            client_id = self.keycloak.get_client_id(KEYCLOAK_CLIENT_ID)
            if not client_id:
                raise HTTPException(status_code=503, detail="Keycloak client unavailable")
            records = []
            for user in kc_users:
                user_id = user['id']
                roles = self._user_roles(user_id, client_id, deadline)
                records.append((user_id, user['username'], user.get('enabled') is True, 'admin' in roles))
        except KeycloakError as e:
            logger.error("Не удалось синхронизировать пользователей Keycloak")
            raise provider_error(e) from e

        local_ids = {row[1] for row in self.local.get_all_local_users()}
        for user_id, username, active, is_admin in records:
            local_user = self._get_local_user_by_keycloak_id(user_id)
            active = active and not (local_user and local_user['is_uncertain'])
            if user_id in local_ids:
                self.local.update_local_user(user_id, login=username, is_admin=is_admin, is_active=active)
                stats['updated'] += 1
            else:
                self.local.create_local_user(user_id, username, is_admin=is_admin, is_active=active)
                stats['created'] += 1
            if not active:
                revoke_user_tokens(user_id)

        for user_id in local_ids - {record[0] for record in records}:
            self.local.delete_local_user(user_id)
            revoke_user_tokens(user_id)
            stats['deleted'] += 1
        logger.info(f"Sync complete: {stats}")
        return stats

    def update_last_login(self, keycloak_id: str) -> None:
        """Обновляет время последнего входа в БД"""
        try:
            self.local.update_last_login(keycloak_id)
        except Exception as e:
            raise_if_busy(e)
            logger.error(f"Failed to update last_login for {keycloak_id}: {e}")

    # - Управление ролями -

    def list_realm_roles(self) -> List[Dict]:
        """Возвращает роли в реалме с описанием"""
        try:
            roles = self.keycloak.get_realm_roles()
        except KeycloakError as e:
            logger.error("Keycloak get_realm_roles failed")
            raise provider_error(e) from e

        return [
            {
                "id": role.get("id"),
                "name": role.get("name"),
                "description": role.get("description") or ROLE_DESCRIPTIONS.get(role.get("name"), ""),
                "composite": role.get("composite", False),
            }
            for role in roles
        ]

    def _find_realm_role(self, role_name: str) -> Optional[Dict]:
        try:
            roles = self.keycloak.get_realm_roles()
        except KeycloakError as e:
            logger.error("Keycloak get_realm_roles failed")
            raise provider_error(e) from e

        role = next((r for r in roles if r["name"] == role_name), None)
        if not role:
            raise HTTPException(status_code=404, detail=f"Role '{role_name}' not found in realm")
        return role

    def assign_role(self, keycloak_id: str, role_name: str) -> str:
        """Назначает пользователю роль в реалме. Возвращает 'added' или 'already'."""
        role = self._find_realm_role(role_name)

        try:
            user_roles = self.keycloak.get_realm_roles_of_user(keycloak_id)
        except KeycloakError as e:
            logger.error("Keycloak get_realm_roles_of_user failed for")
            raise provider_error(e) from e

        if any(r.get("name") == role_name for r in user_roles):
            return "already"

        try:
            self.keycloak.assign_realm_roles(user_id=keycloak_id, roles=[role])
            logger.info(f"Assigned role '{role_name}' to {keycloak_id}")
        except KeycloakError as e:
            logger.error("Keycloak assign_realm_roles failed")
            raise provider_error(e) from e

        if role_name == "admin":
            try:
                self.local.update_local_user(keycloak_id, is_admin=True)
            except Exception as e:
                raise_if_busy(e)
                logger.error(f"Local update admin flag failed: {e}")

        return "added"

    def remove_role(self, keycloak_id: str, role_name: str) -> str:
        """Снимает с пользователя роль в реалме. Возвращает 'removed' или 'already'."""
        self._find_realm_role(role_name)

        try:
            user_roles = self.keycloak.get_realm_roles_of_user(keycloak_id)
            role = next((r for r in user_roles if r.get("name") == role_name), None)
        except KeycloakError as e:
            logger.error("Keycloak get_realm_roles_of_user failed for")
            raise provider_error(e) from e

        if not role:
            return "already"

        try:
            self.keycloak.delete_realm_roles_of_user(user_id=keycloak_id, roles=[role])
            logger.info(f"Removed role '{role_name}' from {keycloak_id}")
        except KeycloakError as e:
            logger.error("Keycloak delete_realm_roles_of_user failed")
            raise provider_error(e) from e

        if role_name == "admin":
            try:
                self.local.update_local_user(keycloak_id, is_admin=False)
            except Exception as e:
                raise_if_busy(e)
                logger.error(f"Local update admin flag failed: {e}")

        return "removed"