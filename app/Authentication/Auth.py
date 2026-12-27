import os
from threading import local
from fastapi import Depends, HTTPException, status
from Database import get_connection
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials
from keycloak import KeycloakAdmin, KeycloakOpenID
from keycloak.exceptions import KeycloakAuthenticationError, KeycloakError
from jwcrypto import jwk
from jwcrypto.common import JWException

import logging
logger = logging.getLogger(__name__)

# Конфигурация из переменных окружения
KEYCLOAK_SERVER_URL = os.getenv("KEYCLOAK_SERVER_URL", "http://localhost:8080/")
KEYCLOAK_REALM = os.getenv("KEYCLOAK_REALM", "master")
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "admin-cli")
KEYCLOAK_CLIENT_SECRET = os.getenv("KEYCLOAK_CLIENT_SECRET", None)

# Клиенты Keycloak
class OpenIDClient:
    def __init__(self):
        self.storage = local()

    def __getattr__(self, name):
        if not hasattr(self.storage, 'client'):
            self.storage.client = KeycloakOpenID(
                server_url=KEYCLOAK_SERVER_URL,
                client_id=KEYCLOAK_CLIENT_ID,
                realm_name=KEYCLOAK_REALM,
                client_secret_key=KEYCLOAK_CLIENT_SECRET,
            )
        return getattr(self.storage.client, name)


class AdminClient:
    def __init__(self):
        self.storage = local()

    def connect(self):
        self.storage.client = KeycloakAdmin(
            server_url=KEYCLOAK_SERVER_URL,
            username=os.getenv("KEYCLOAK_ADMIN_USERNAME"),
            password=os.getenv("KEYCLOAK_ADMIN_PASSWORD"),
            realm_name=KEYCLOAK_REALM,
            client_id=KEYCLOAK_CLIENT_ID,
            client_secret_key=KEYCLOAK_CLIENT_SECRET,
            verify=True,
            timeout=3,
            max_retries=0,
        )

    def __getattr__(self, name):
        if not hasattr(self.storage, 'client'):
            self.connect()
        return getattr(self.storage.client, name)


keycloak_openid = OpenIDClient()
keycloak_admin = AdminClient()

# Схемы извлечения учётных данных
bearer_scheme = HTTPBearer()
basic_scheme = HTTPBasic()

def check_active_user(sql, user_id):
    from Users.Users import Users
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid user")
    user = Users(sql).get_user_by_keycloak_id(user_id)
    if not user or not user['is_active']:
        from Authentication.StreamingToken import revoke_user_tokens
        revoke_user_tokens(user_id)
        raise HTTPException(status_code=403, detail="Account is not activated")
    try:
        remote = keycloak_admin.get_user(user_id)
    except KeycloakError as e:
        if e.response_code == 404:
            from Authentication.StreamingToken import revoke_user_tokens
            revoke_user_tokens(user_id)
            raise HTTPException(status_code=403, detail="Account is not activated") from e
        raise HTTPException(status_code=503, detail="Authentication service unavailable") from e
    except Exception as e:
        raise HTTPException(status_code=503, detail="Authentication service unavailable") from e
    if not isinstance(remote, dict) or remote.get('enabled') is not True:
        from Authentication.StreamingToken import revoke_user_tokens
        revoke_user_tokens(user_id)
        raise HTTPException(status_code=403, detail="Account is not activated")


def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme), sql=Depends(get_connection)) -> dict:
    try:
        keys = jwk.JWKSet()
        for cert in keycloak_openid.certs()['keys']:
            keys.add(jwk.JWK(**cert))
    except Exception:
        logger.error("Не удалось получить ключи аутентификации")
        raise HTTPException(status_code=503, detail="Authentication service unavailable")

    try:
        decoded = dict(keycloak_openid.decode_token(credentials.credentials, key=keys))
    except (KeycloakAuthenticationError, JWException, ValueError, TypeError):
        logger.warning("Отклонён запрос с невалидным или просроченным токеном")
        raise HTTPException(status_code=401, detail="Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    except Exception:
        logger.error("Ошибка аутентификации по токену")
        raise HTTPException(status_code=503, detail="Authentication service unavailable")

    from Authentication.StreamingToken import user_generation
    decoded['_stream_generation'] = user_generation(decoded.get('sub'))
    check_active_user(sql, decoded.get('sub'))
    token_roles = get_user_roles(decoded)
    if token_roles:
        from Users.UserManager import UserManager
        try:
            actual_roles = UserManager(sql)._user_roles(decoded['sub'])
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail="Authentication service unavailable") from e
        decoded['realm_access'] = {'roles': [role for role in token_roles if role in actual_roles]}
        decoded['resource_access'] = {}

    return decoded


def get_admin_user(token_data: dict = Depends(get_current_user)):
    if not has_role(token_data, "admin"):
        raise HTTPException(status_code=403, detail="Admin role required")
    return token_data


def get_user_roles(token_data: dict) -> list:
    """Возвращает все роли пользователя из токена (realm + client)."""
    realm_roles = token_data.get("realm_access", {}).get("roles", [])
    client_roles = token_data.get("resource_access", {}).get(KEYCLOAK_CLIENT_ID, {}).get("roles", [])
    return list(set(realm_roles + client_roles))

def has_role(token_data: dict, role: str) -> bool:
    return role in get_user_roles(token_data)

def require_roles(*roles: str):
    def checker(token_data: dict = Depends(get_current_user)):
        if has_role(token_data, "admin") or any(has_role(token_data, role) for role in roles):
            return token_data
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    return checker


def require_active_user():
    def checker(token_data: dict = Depends(get_current_user)):
        return token_data
    return checker

def get_current_user_from_basic(credentials: HTTPBasicCredentials = Depends(basic_scheme), ) -> dict:
    """Аутентификация по логину/паролю (HTTP Basic)"""
    try:
        token = keycloak_openid.token(
            username=credentials.username,
            password=credentials.password,
            scope="openid roles profile email",  # Важно добавить roles в scope
        )
        return keycloak_openid.decode_token(token["access_token"])
    except KeycloakAuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Basic"},
        )