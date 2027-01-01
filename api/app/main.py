import importlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.core import metrics as metrics_core
from app.core.anonymous_telemetry import schedule_anonymous_telemetry
from app.core.config import config
from app.core.constants import EchoGateHeaders
from app.core.dependencies import DependencyContainer
from app.core.env_schema import validate_startup_env
from app.core.error_envelopes import install_error_envelopes
from app.core.idempotency import IdempotencyMiddleware
from app.core.logger import setup_logger
from app.core.middlewares import (
    CorrelationIdMiddleware,
    RequestBodyLimitMiddleware,
    RequestRateLimitMiddleware,
    SecurityHeadersMiddleware,
    TenantContextMiddleware,
    UserMiddleware,
)
from app.core.responses import BaseAPIResponse
from app.core.surface_dependencies import warn_missing_surface_dependencies
from app.core.telemetry import init_telemetry

try:
    analytics_router = importlib.import_module(
        "app.modules.analytics.analytics_controller"
    ).api_v1_router
except Exception:
    analytics_router = None
from app.modules.admin.admin_audit_controller import api_v1_router as admin_audit_router
from app.modules.admin.admin_audit_middleware import AdminAuditMiddleware
from app.modules.admin.tenant_usage_controller import (
    api_v1_router as tenant_usage_router,
)
from app.modules.anthropic.anthropic_controller import anthropic_router
from app.modules.api_keys.api_keys_controller import api_v1_router as api_keys_router
from app.modules.api_keys.user_api_keys_controller import user_api_v1_router
from app.modules.chat.chat_controller import (
    api_v1_router as chat_router,
)
from app.modules.chat.chat_controller import (
    cache_admin_router as chat_cache_admin_router,
)
from app.modules.data_plane.data_plane_controller import (
    data_plane_router,
)
from app.modules.organizations.organizations_admin_controller import (
    api_v1_router as organizations_admin_router,
)
from app.modules.organizations.organizations_controller import orgs_api_v1_router
from app.modules.provider_credentials.provider_credentials_controller import (
    admin_api_v1_router as admin_provider_credentials_router,
)
from app.modules.provider_credentials.provider_credentials_controller import (
    user_api_v1_router as user_provider_credentials_router,
)
from app.modules.retention.retention_controller import api_v1_router as retention_router
from app.modules.tenant_policy.tenant_model_allowlist_controller import (
    api_v1_router as tenant_models_router,
)
from app.modules.webhooks.webhook_dead_letter_controller import (
    api_v1_router as webhook_dead_letter_router,
)

try:
    conversation_router = importlib.import_module(
        "app.modules.conversation.conversation_controller"
    ).api_v1_router
except Exception:
    conversation_router = None
try:
    gateway_requests_router = importlib.import_module(
        "app.modules.gateway_requests.gateway_requests_controller"
    ).api_v1_router
except Exception:
    gateway_requests_router = None
from app.modules.health import health_router, root_health_router

try:
    cache_admin_router = importlib.import_module(
        "app.modules.llm.cache_admin_controller"
    ).api_v1_router
except Exception:
    cache_admin_router = None
from app.modules.llm.models_controller import models_router

try:
    llm_quota_router = importlib.import_module(
        "app.modules.llm_quota.llm_quota_controller"
    ).api_v1_router
except Exception:
    llm_quota_router = None
try:
    llm_usage_router = importlib.import_module(
        "app.modules.llm_usage.llm_usage_controller"
    ).api_v1_router
except Exception:
    llm_usage_router = None
try:
    qdrant_router = importlib.import_module(
        "app.modules.qdrant.qdrant_controller"
    ).api_v1_router
except Exception:
    qdrant_router = None
try:
    shadow_cache_router = importlib.import_module(
        "app.modules.shadow_cache.shadow_cache_controller"
    ).api_v1_router
except Exception:
    shadow_cache_router = None
try:
    tenant_policy_router = importlib.import_module(
        "app.modules.tenant_policy.tenant_policy_controller"
    ).api_v1_router
except Exception:
    tenant_policy_router = None
try:
    verifier_router = importlib.import_module(
        "app.modules.verifier.verifier_controller"
    ).api_v1_router
except Exception:
    verifier_router = None

logger = logging.getLogger(__name__)

from app.core.database import reload_db_engine  # noqa: E402
from app.core.env import load_app_env  # noqa: E402

PYTHON_ENV = os.getenv("PYTHON_ENV", "development")
load_app_env(PYTHON_ENV)
# Initialize the logger after .env files are loaded so LOG_FORMAT/LOG_LEVEL/
# SERVICE_NAME from the environment file are honored at startup.
setup_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.load()
    validate_startup_env()
    # Advisory only: warn when a mounted surface lacks its backing profile
    # dependency. Never raises and never blocks startup.
    warn_missing_surface_dependencies()
    reload_db_engine()
    init_telemetry()
    # Metrics are fail-open observability: initialization failures are logged
    # and never block startup or serving.
    try:
        metrics_core.init_metrics()
    except Exception:
        logger.warning(
            "Metrics initialization failed; continuing without metrics",
            exc_info=True,
        )
    # Opt-in anonymous usage ping (config.TELEMETRY_ENABLED, default off).
    # Fail-open: scheduling never blocks startup or serving.
    telemetry_task = schedule_anonymous_telemetry()
    await DependencyContainer.initialize()
    logger.info("EchoGate API initialized.")
    try:
        yield
    finally:
        if telemetry_task is not None:
            telemetry_task.cancel()
        await DependencyContainer.shutdown()
        logger.info("EchoGate API shutting down")


app = FastAPI(
    title=config.PROJECT_NAME or "echo-gate",
    version=config.VERSION or "0.1.0",
    description="A FastAPI-based proxy for LLMs with Semantic Caching.",
    lifespan=lifespan,
    # Declared so the OpenAPI contract documents the two credential headers.
    # Enforcement itself lives in app.core.guards, not in OpenAPI security
    # requirements, because the two keys carry different semantics: X-API-Key
    # resolves a tenant/user, X-Admin-Key resolves a scoped operator.
    openapi_tags=[
        {
            "name": "LLM Quota (Admin)",
            "description": "Cross-tenant quota rule management (X-Admin-Key).",
        },
        {
            "name": "Tenant Privacy Policy (Admin)",
            "description": "Admin-managed per-tenant semantic cache, zero-retention, and PII restrictions (X-Admin-Key).",
        },
        {"name": "API Keys", "description": "Tenant API key management."},
        {
            "name": "User Management",
            "description": "Tenant-scoped user endpoints and self-service API key management.",
        },
        {
            "name": "Organizations",
            "description": "Organisation workspace creation and scoped multi-member management.",
        },
        {
            "name": "Organizations (Admin)",
            "description": "Operator-triggered cleanup for deleted-organisation cache remnants.",
        },
    ],
)

API_KEY_HEADER = {"type": "apiKey", "in": "header", "name": EchoGateHeaders.API_KEY}
ADMIN_KEY_HEADER = {"type": "apiKey", "in": "header", "name": EchoGateHeaders.ADMIN_KEY}
# Bearer is an alias for the tenant key so OpenAI-compatible SDKs work
# unchanged; the explicit X-API-Key header takes precedence when both are sent.
BEARER_AUTH = {"type": "http", "scheme": "bearer"}

# Provider-native error bodies for the two SDK completion surfaces.
install_error_envelopes(app)

# Starlette runs the last-added middleware outermost. Register correlation
# last so it wraps CORS, identity resolution, and the endpoint: a failure
# while resolving an API key still gets correlation headers and an access-log
# line, and the reported duration covers the whole request.
app.add_middleware(UserMiddleware)
# Idempotency runs inside TenantContextMiddleware/UserMiddleware so owner
# identity is resolved, but before route dependencies consume quota.
app.add_middleware(IdempotencyMiddleware)
app.add_middleware(TenantContextMiddleware)
# Generic request shield: enforce body size and per-IP throttling before
# identity resolution, but inside CORS so throttled responses still carry CORS
# headers. Health/metrics/docs are exempt in the rate limiter.
app.add_middleware(
    RequestBodyLimitMiddleware, max_body_bytes=config.MAX_REQUEST_BODY_BYTES
)
app.add_middleware(
    RequestRateLimitMiddleware,
    enabled=config.REQUEST_RATE_LIMIT_ENABLED,
    max_requests=config.REQUEST_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=config.REQUEST_RATE_LIMIT_WINDOW_SECONDS,
)
# Security: CORS configuration defaults to local web playground origins;
# wildcard origins ("*") automatically disable allow_credentials to comply with browser CORS specs.
cors_origins = config.CORS_ORIGINS
allow_credentials = (
    False
    if ("*" in cors_origins and config.CORS_ALLOW_CREDENTIALS)
    else config.CORS_ALLOW_CREDENTIALS
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=list(EchoGateHeaders.EXPOSED_CORS_HEADERS),
)
app.add_middleware(SecurityHeadersMiddleware, enabled=config.SECURITY_HEADERS_ENABLED)
# Admin audit trail: writes one row per successful privileged action.
# Registered before CorrelationIdMiddleware so correlation stays outermost
# (it stamps scope["correlation_id"], which the audit row reads).
app.add_middleware(AdminAuditMiddleware)
app.add_middleware(CorrelationIdMiddleware)


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics():
    """Prometheus scrape endpoint. Fail-open: never 5xx on metrics errors."""
    if not getattr(config, "METRICS_ENABLED", True):
        raise HTTPException(status_code=404, detail="Metrics disabled")
    try:
        metrics_core.refresh_circuit_breaker_metrics()
        await metrics_core.refresh_queue_depth()
    except Exception:
        logger.debug("Metrics refresh failed (ignored)", exc_info=True)
    return Response(
        content=metrics_core.render_metrics(),
        media_type=metrics_core.metrics_content_type(),
    )


@app.get("/", response_model=BaseAPIResponse[dict])
def root():
    return BaseAPIResponse.success_response(
        response={
            "app": config.PROJECT_NAME,
            "version": config.VERSION,
            "docs": "/docs",
            "api_prefix": "/api/v1",
        }
    )


# Register routers
def _include(surface: str, router) -> None:
    if router is None:
        return
    if config.surface_enabled(surface):
        app.include_router(router)


_include("health", root_health_router)
_include("health", health_router)
_include("chat", chat_router)
_include("cache_admin", chat_cache_admin_router)
_include("anthropic", anthropic_router)
_include("data_plane", data_plane_router)
_include("models", models_router)
_include("conversations", conversation_router)
_include("cache_admin", qdrant_router)
_include("usage", llm_usage_router)
_include("verifier", verifier_router)
_include("gateway", gateway_requests_router)
_include("analytics", analytics_router)
_include("shadow", shadow_cache_router)
_include("api_keys", api_keys_router)
_include("api_keys", user_api_v1_router)
_include("api_keys", orgs_api_v1_router)
_include("provider_credentials", user_provider_credentials_router)
_include("quota", llm_quota_router)
_include("tenant_policies", tenant_policy_router)
_include("cache_admin", cache_admin_router)
_include("admin", admin_audit_router)
_include("admin", tenant_usage_router)
_include("admin", retention_router)
_include("admin", organizations_admin_router)
_include("admin", webhook_dead_letter_router)
_include("admin", tenant_models_router)
_include("admin", admin_provider_credentials_router)

# Extension seam: cloud-only surfaces (e.g. /api/v1/billing/*) register here,
# and only when the ee overlay has flipped the feature registry. The OSS
# image never mounts them.
from app.core import features as _feature_registry  # noqa: E402

if _feature_registry.is_enabled("billing"):
    from app.modules.billing.billing_controller import billing_router  # noqa: E402

    app.include_router(billing_router)

# Mount interactive coverage report in local development
if PYTHON_ENV == "development":
    from fastapi.responses import HTMLResponse
    from fastapi.staticfiles import StaticFiles

    class DevCoverageStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope):
            htmlcov_dir = Path("htmlcov")
            htmlcov_dir.mkdir(parents=True, exist_ok=True)
            if not (htmlcov_dir / "index.html").exists():
                if Path(".coverage").exists():
                    try:
                        import coverage

                        cov = coverage.Coverage()
                        cov.load()
                        cov.html_report(directory=str(htmlcov_dir))
                    except Exception:
                        pass
            if not (htmlcov_dir / "index.html").exists():
                return HTMLResponse(
                    '<!DOCTYPE html><html><body style="font-family:sans-serif;padding:2rem;">'
                    "<h2>No Coverage Report Found</h2>"
                    "<p>Run tests with coverage first: <code>poetry run pytest --cov=api/app</code></p>"
                    "</body></html>",
                    status_code=404,
                )
            return await super().get_response(path, scope)

    htmlcov_path = Path("htmlcov")
    htmlcov_path.mkdir(parents=True, exist_ok=True)
    app.mount(
        "/coverage",
        DevCoverageStaticFiles(directory=str(htmlcov_path), html=True, check_dir=False),
        name="coverage",
    )


def _custom_openapi() -> dict:
    """Attach the two credential schemes and per-path security to the schema.

    The routes enforce auth with plain ``Header`` dependencies (the semantics of
    the two keys differ enough that OpenAPI security requirements would be
    misleading), so the schemes are recorded here to keep the published
    contract honest about which header each surface expects.
    """
    if app.openapi_schema:
        return app.openapi_schema

    schema = get_openapi(
        title=app.title or "echo-gate",
        version=app.version or "0.1.0",
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )
    components = schema.setdefault("components", {})
    security_schemes = components.setdefault("securitySchemes", {})
    security_schemes["ApiKeyAuth"] = API_KEY_HEADER
    security_schemes["BearerAuth"] = BEARER_AUTH
    security_schemes["AdminApiKeyAuth"] = ADMIN_KEY_HEADER

    for path, item in schema.get("paths", {}).items():
        security_requirement = (
            [{"AdminApiKeyAuth": []}]
            if path.startswith("/api/v1/admin/")
            else [{"ApiKeyAuth": []}, {"BearerAuth": []}]
            if path.startswith(
                (
                    "/api/v1/analytics",
                    "/api/v1/gateway-requests",
                    "/api/v1/llm-usage",
                )
            )
            else [{"BearerAuth": []}]
            if path.startswith(("/api/v1/user/", "/api/v1/orgs"))
            else None
        )
        if security_requirement is None:
            continue
        for method, operation in item.items():
            if method in {"get", "post", "put", "patch", "delete", "head", "options"}:
                # Routes with a scoped admin guard declare their own security in
                # openapi_extra; the path-prefix default must not overwrite it.
                operation.setdefault("security", security_requirement)

    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi
