"""Load the configured workspace or serve opt-in first-run enrollment on an empty volume."""
import json
import os
import importlib.util
from pathlib import Path
from contextlib import asynccontextmanager

from radhouse.auth.local import LocalAuthService
from radhouse.integrations.hermes import HermesRunsClient
from .app import create_app
from .service import ChatService
from .store import ChatStore
from .transcription import Transcriber
from .admin import AdminService, AssistantSignal, DocumentSignal, EffectiveSettings
from .document_bridge import DocumentBridge
from .browser import BrowserSessionService, HermesBrowserClient
from .about_you import AboutYouService
from .inference import InferenceService
from .owner_terminal import HermesTerminalClient, OwnerTerminalService
from .worker_control import DispatchGate


COMPOSE_SERVICES = (
    ("hermes", "http://hermes-v1:8642", "RADHOUSE_HERMES_TOKEN_FILE"),
    ("sidecar", "http://radhouse-sidecar:8643", "RADHOUSE_SIDECAR_TOKEN_FILE"),
)


def read_service_token(variable):
    value = Path(os.environ[variable]).read_text().strip()
    if len(value) < 24:
        raise ValueError("invalid_internal_service_token")
    return value


def app_factory():
    if os.environ.get("RADHOUSE_FIRST_RUN") == "1" and not os.path.lexists(os.environ["RADHOUSE_CHAT_CONFIG"]):
        from .onboarding import FirstRun, recover_interrupted_setup
        path = Path(os.environ["RADHOUSE_CHAT_CONFIG"])
        recover_interrupted_setup(path)
        if not os.path.lexists(path):
            return FirstRun(path, app_factory)
    config = _load_chat_config()
    document_access = config.get("document_access_enabled", False)
    browser_enabled = config.get("browser_enabled", False)
    additional_origins = config.get("additional_origins", ())
    origin = config["origin"]
    requires_secure_cookie = (
        isinstance(origin, str) and origin.strip().lower().startswith("https://")
    ) or bool(additional_origins)
    secure_cookie = config.get("secure_cookie", requires_secure_cookie)
    if requires_secure_cookie and not secure_cookie:
        raise ValueError("secure_cookie_required")
    auth = LocalAuthService(
        config["auth_db_path"],
        encryption_key=config["auth_encryption_key"],
        expected_origin=origin,
        additional_origins=additional_origins,
        secure_cookie=secure_cookie,
    )
    auth.health()  # Exact existing 0600 SQLite auth store and schema version; no migration.
    configured_sidecar_endpoint = config.get("sidecar_endpoint")
    configured_sidecar_bearer = config.get("sidecar_bearer")
    hermes = HermesRunsClient(
        config["hermes_endpoint"],
        config["hermes_bearer"],
        sidecar_endpoint=configured_sidecar_endpoint,
        sidecar_bearer=configured_sidecar_bearer,
    )
    status_client = HermesRunsClient(
        config["hermes_endpoint"],
        config["hermes_bearer"],
        sidecar_endpoint=configured_sidecar_endpoint,
        sidecar_bearer=configured_sidecar_bearer,
        connect_timeout=1,
        read_timeout=2,
        request_deadline=3,
    )
    sidecar_endpoint = configured_sidecar_endpoint or config["hermes_endpoint"]
    sidecar_bearer = configured_sidecar_bearer or config["hermes_bearer"]
    terminal_client = HermesTerminalClient(sidecar_endpoint, sidecar_bearer)
    transcriber = Transcriber(config["transcription_endpoint"], bearer=config.get("transcription_bearer")) if "transcription_endpoint" in config else None
    store = ChatStore(Path(config["transcript_path"]))
    browser_client = HermesBrowserClient(sidecar_endpoint, sidecar_bearer) if browser_enabled else None
    # Agent availability must not decide whether sign-in, Library or routes exist.
    # Every run and native action still validates its actual current capability.
    browser_control = browser_enabled

    assistant_status = lambda: _assistant_status(status_client, document_access, browser_enabled, browser_control)
    def document_status():
        available = (importlib.util.find_spec("radhouse.chat.document_parser") is not None
            and importlib.util.find_spec("pypdf") is not None)
        return DocumentSignal(available=available, connected=document_access and status_client.capabilities().document_scope)

    # Source deployments without a release receipt report an unknown revision.
    # Never infer a live revision from an archived repository checkout.
    admin = AdminService(store, settings=EffectiveSettings(**auth.session_limits(),
            transcription_enabled=transcriber is not None, document_access_enabled=document_access,
            browser_enabled=browser_enabled, browser_control_enabled=browser_control),
        assistant_probe=assistant_status,
        document_probe=document_status,
        network_policy_probe=(lambda: status_client.capabilities().browser_network_policy) if browser_enabled else None,
        release_commit=os.environ.get("RADHOUSE_RELEASE_COMMIT"))
    service = ChatService(store, hermes, owner_id=config["owner_id"], transcriber=transcriber,
        document_access=document_access, browser_enabled=browser_enabled, browser_control=browser_control,
        dispatch_gate=DispatchGate(os.environ.get("RADHOUSE_WORKER_CONTROL")))
    browser_service = None
    if browser_enabled:
        browser_service = BrowserSessionService(store, browser_client, owner_id=config["owner_id"],
            chat_service=service, credential_vault=lambda: _browser_vault_available(status_client),
            streaming=config.get("browser_streaming_enabled", False), files=lambda: status_client.capabilities().browser_files)
    app = create_app(auth, service, admin=admin,
        connection_socket=os.environ.get("RADHOUSE_CONNECTION_SOCKET"),
        documents=DocumentBridge(store, status_client, owner_id=config["owner_id"]) if document_access else None,
        browser=browser_service,
        about_you=AboutYouService(status_client, owner_id=config["owner_id"]),
        inference=InferenceService(hermes),
        owner_terminal=OwnerTerminalService(terminal_client, owner_id=config["owner_id"]))

    from .commitment_routes import configure_commitment_review
    configure_commitment_review(app, auth, service)
    push_resources = _configure_push(config, app, auth, service)

    observe_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(_app):
        try:
            async with observe_lifespan(_app):
                yield
        finally:
            for resource in push_resources:
                resource.close()
            hermes.close()
            status_client.close()
            terminal_client.close()
            if browser_client: browser_client.close()
            if transcriber: transcriber.close()
    app.router.lifespan_context = lifespan
    return app


def _configure_push(config, app, auth, service):
    if "push" not in config:
        return []
    from .push import PushOutbox
    from .push_credentials import GooglePushToken
    from .push_fcm import FCMSender
    from .push_routes import install_push
    values = config["push"]
    required = {"project_id", "credentials_path", "database_path", "encryption_key"}
    if (type(values) is not dict or not required <= set(values)
            or set(values) - required - {"proxy_url", "app_id"}
            or any(not isinstance(value, str) or not value for value in values.values())):
        raise ValueError("invalid_push_config")
    from .push_proxy import push_proxy
    proxy = push_proxy(values.get("proxy_url"))
    if Path(values["database_path"]).resolve() == service.store.path.resolve():
        raise ValueError("push_database_must_be_separate")
    outbox = PushOutbox(Path(values["database_path"]), values["encryption_key"])
    credentials = GooglePushToken(Path(values["credentials_path"]), values["project_id"], proxy_url=proxy)
    try:
        sender = FCMSender(values["project_id"], credentials, proxy_url=proxy, app_id=values.get("app_id"))
        install_push(app, auth, service, outbox, sender)
    except Exception:
        credentials.close()
        raise
    return [sender, credentials]

def _load_chat_config():
    path = Path(os.environ["RADHOUSE_CHAT_CONFIG"])
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("chat_config_requires_private_file")
    config = json.loads(path.read_text())
    required = {"auth_db_path", "auth_encryption_key",
                "origin", "owner_id", "hermes_endpoint", "hermes_bearer", "transcript_path"}
    optional = {"sidecar_endpoint", "sidecar_bearer", "deployment_id", "secure_cookie",
                "transcription_endpoint", "transcription_bearer", "document_access_enabled",
                "browser_enabled", "browser_streaming_enabled", "additional_origins", "push"}
    if (not required <= set(config) or set(config) - required - optional
            or ("transcription_bearer" in config and "transcription_endpoint" not in config)
            or ("sidecar_bearer" in config and "sidecar_endpoint" not in config)):
        raise ValueError("invalid_chat_config")
    if any(type(config.get(key, False)) is not bool for key in ("document_access_enabled", "browser_enabled", "browser_streaming_enabled")):
        raise ValueError("invalid_chat_config")
    if "secure_cookie" in config and type(config["secure_cookie"]) is not bool:
        raise ValueError("invalid_chat_config")
    # Compose token volumes can be rotated independently of the owner state.
    # Keep manually configured bearers for every other endpoint.
    for service, compose_endpoint, token_variable in COMPOSE_SERVICES:
        endpoint = config.get(f"{service}_endpoint")
        if (os.getenv(token_variable) and isinstance(endpoint, str)
                and endpoint.rstrip("/") == compose_endpoint):
            config[f"{service}_bearer"] = read_service_token(token_variable)
    return config


def _assistant_status(status_client, document_access, browser_enabled, browser_control=False):
    capabilities = status_client.capabilities()
    return AssistantSignal(ready=capabilities.disable_tools
        and capabilities.idempotency_retention_seconds > 60
        and (not document_access or capabilities.allowed_tools and capabilities.document_scope)
        and (not browser_enabled or capabilities.allowed_tools and capabilities.browser_view)
        and (not browser_control or capabilities.browser_control))


def _browser_vault_available(status_client):
    capabilities = status_client.capabilities()
    return capabilities.browser_control and capabilities.browser_credential_vault
