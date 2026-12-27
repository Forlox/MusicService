import os, time
import logging
from keycloak.exceptions import KeycloakConnectionError, KeycloakError
from Authentication.Auth import keycloak_admin, KEYCLOAK_CLIENT_ID, KEYCLOAK_REALM

logger = logging.getLogger(__name__)

def configure_basic_scope():
    scopes = keycloak_admin.get_client_scopes()

    basic_scope = next(
        (scope for scope in scopes if scope["name"] == "basic"),
        None
    )

    if not basic_scope:
        logger.warning("Basic client scope не найден в Keycloak")
        return

    scope_id = basic_scope["id"]

    scope = keycloak_admin.get_client_scope(scope_id)
    attributes = scope.get("attributes", {})

    if attributes.get("include.in.token.scope") != "true":
        attributes["include.in.token.scope"] = "true"

        keycloak_admin.update_client_scope(
            scope_id,
            {
                **scope,
                "attributes": attributes
            }
        )
        logger.info("Client scope 'basic': include.in.token.scope включен")

    mappers = keycloak_admin.get_mappers_from_client_scope(scope_id)

    for mapper in mappers:
        if mapper["name"] == "sub":
            config = mapper.get("config", {})

            if config.get("lightweight.claim") != "true":
                config["lightweight.claim"] = "true"

                keycloak_admin.update_mapper_in_client_scope(
                    scope_id,
                    mapper["id"],
                    {
                        **mapper,
                        "config": config
                    }
                )
                logger.info("Mapper 'sub': lightweight.claim включен")
            break

def configure_token_settings():
    realm_name = os.getenv("KEYCLOAK_REALM", "master")

    realm = keycloak_admin.get_realm(realm_name)

    if realm.get("accessTokenLifespan") != 300:
        keycloak_admin.update_realm(
            realm_name,
            {
                "accessTokenLifespan": 300
            }
        )
        logger.info("accessTokenLifespan реалма установлен в 300")

def configure_lightweight_tokens():
    """Отключает lightweight access tokens для клиента приложения.

    Начиная с Keycloak 26 сервисные клиенты (например admin-cli) по умолчанию
    выпускают "лёгкие" access-токены, в которые не попадают роли (realm_access)
    и другие claims. Без полноценного токена проверка админов не работает.
    """
    client_id = keycloak_admin.get_client_id(KEYCLOAK_CLIENT_ID)
    client = keycloak_admin.get_client(client_id)

    attributes = client.get("attributes", {})
    attributes["client.use.lightweight.access.token.enabled"] = "false"

    keycloak_admin.update_client(
        client_id,
        {
            **client,
            "attributes": attributes,
        }
    )
    logger.info(f"Клиент {KEYCLOAK_CLIENT_ID}: lightweight access token отключен")

def configure_keycloak(users):
    deadline = time.monotonic() + 120
    steps = (
        keycloak_admin.connect,
        lambda: keycloak_admin.get_realm(KEYCLOAK_REALM),
        configure_basic_scope,
        configure_lightweight_tokens,
        configure_token_settings,
        users._ensure_roles_exist,
        lambda: users.sync_all_users(deadline=deadline),
    )
    for step in steps:
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError("Keycloak недоступен в течение 120 секунд")
            try:
                step()
                if time.monotonic() >= deadline:
                    raise RuntimeError("Keycloak недоступен в течение 120 секунд")
                break
            except Exception as e:
                error = e
                while error and not isinstance(error, KeycloakError):
                    error = error.__cause__ or error.__context__
                transient = isinstance(error, KeycloakConnectionError)
                if isinstance(error, KeycloakError) and error.response_code:
                    transient = error.response_code >= 500
                if not transient:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Keycloak недоступен в течение 120 секунд") from e
                logger.warning("Keycloak недоступен. Попытка повторного подключения")
                time.sleep(min(3, remaining))
