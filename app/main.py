"""Application entry point and factory.

Wiring order: logging → app → CORS → request-context middleware → exception
handlers → routers → OpenAPI customisation. Tenancy is column-based (no tenant
middleware). Run locally with: ``uvicorn app.main:app --reload --port 8000``.
"""

from __future__ import annotations

from collections import Counter
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.api.router import api_router
from app.core.config import settings
from app.core.datetimes import install_utc_json_encoder
from app.core.exceptions import register_exception_handlers
from app.core.logging import get_logger, setup_logging
from app.integrations import redis_store
from app.middleware.audit import AuditMiddleware
from app.middleware.catch_all import CatchAllMiddleware
from app.middleware.request_context import RequestContextMiddleware
from app.services import messaging_events

setup_logging(settings.LOG_LEVEL, settings.LOG_JSON)
logger = get_logger("app")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting %s (env=%s)", settings.APP_NAME, settings.ENV)
    # Messaging fan-out: records the serving loop (so sync REST handlers can
    # schedule socket delivery) and opens the Redis Pub/Sub subscriber. Degrades
    # to in-process delivery when Redis is off — see app.services.messaging_events.
    await messaging_events.start_fanout()
    # AN-20: the public booking intake is CAPTCHA-gated only when a Turnstile
    # secret is set, and the per-IP throttle is shared across workers only with
    # Redis. Say so loudly outside dev rather than run unprotected in silence.
    if settings.ENV != "dev":
        # ENG-56: without a namespace, services of different clients on the shared
        # Redis instance receive each other's Pub/Sub envelopes.
        if settings.REDIS_ENABLED and not settings.REDIS_NAMESPACE.strip():
            logger.warning(
                "REDIS_NAMESPACE is unset — Pub/Sub channel names are not separated "
                "from other client services on the same Redis instance"
            )
        if not settings.APPOINTNOW_TURNSTILE_SECRET:
            logger.warning(
                "AppointNow: APPOINTNOW_TURNSTILE_SECRET is unset — the public "
                "booking intake runs without CAPTCHA verification"
            )
        if not settings.REDIS_ENABLED or not messaging_events.fanout.available:
            logger.warning(
                "AppointNow: Redis unavailable — the public intake rate limit is "
                "enforced per worker only, and booking push events stay in-process"
            )
    if settings.REPORTS_ENGINE_ENABLED:
        _check_report_engine()
    _start_ringcentral_subscription_check()
    yield
    await messaging_events.stop_fanout()
    logger.info("Shutting down %s", settings.APP_NAME)


def _start_ringcentral_subscription_check() -> None:
    """RC-BE-2: create/renew the RingCentral SMS webhook subscription on
    start-up, in a daemon thread so a slow or unreachable RingCentral never
    delays the app becoming ready. No-op unless RingCentral is configured and
    PUBLIC_API_BASE_URL is set; ``POST /sms/maintenance/run`` (hourly cron)
    keeps it alive afterwards."""
    from app.integrations import ringcentral_client  # noqa: PLC0415

    if not (settings.RC_ENSURE_SUBSCRIPTION_ON_STARTUP and ringcentral_client.is_configured()
            and settings.PUBLIC_API_BASE_URL):
        return

    def _run() -> None:
        from app.db.session import SessionLocal  # noqa: PLC0415
        from app.services import sms_service  # noqa: PLC0415

        try:
            with SessionLocal() as db:
                result = sms_service.ensure_subscription(db)
            logger.info("RingCentral SMS subscription on start-up: %s", result.get("status"))
        except Exception:  # noqa: BLE001 — never take the app down over this
            logger.warning("RingCentral SMS subscription check failed on start-up", exc_info=True)

    import threading  # noqa: PLC0415

    threading.Thread(target=_run, name="rc-subscription-ensure", daemon=True).start()


def _check_report_engine() -> None:
    """ENG-05 / SEC-03 start-up checks (engine on only).

    Loading the definitions raises on a malformed definition, so a broken registry
    fails the deploy rather than the first request. A registry right code that is
    not an active catalog row is logged (fatal once catalog revision 2, SEC-01,
    has been applied everywhere).
    """
    from app.db.session import SessionLocal  # noqa: PLC0415
    from app.reports import registry, rights  # noqa: PLC0415

    registry.load_definitions()
    try:
        with SessionLocal() as db:
            missing = rights.missing_catalog_codes(db)
    except Exception:  # noqa: BLE001 — a DB outage must not stop start-up here
        logger.warning("Reports engine: could not check the rights catalog", exc_info=True)
        return
    if missing:
        logger.error(
            "Reports engine: right codes missing from the active catalog: %s", ", ".join(missing)
        )


def create_app() -> FastAPI:
    # LTR-11: naive UTC timestamps must reach the browser with an explicit offset.
    # The generated Read schemas handle themselves (see app/schemas/factory.py);
    # this covers the endpoints that return plain dicts.
    install_utc_json_encoder()

    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description="Dental PMS REST API. Column-tenant-scoped; snake_case; Orval-ready.",
        openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    # NOTE: Starlette runs the LAST-added middleware OUTERMOST. CORS must be
    # outermost so that preflight (OPTIONS) requests and error responses from the
    # inner middleware/handlers still carry the Access-Control-* headers — so the
    # CORS middleware is added *last* below.
    #
    # CatchAllMiddleware is added just *before* CORS (i.e. one layer inside it) so
    # that an unhandled 500 is converted to a normal response here and then bubbles
    # back up through CORS to get the Access-Control-* headers. Without it, FastAPI's
    # built-in 500 handler runs in ServerErrorMiddleware *above* CORS, so a genuine
    # backend error reaches the browser as a misleading "No Access-Control-Allow-
    # Origin header" CORS error instead of a readable 500.
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(AuditMiddleware)
    app.add_middleware(CatchAllMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_origin_regex=settings.CORS_ORIGIN_REGEX or None,
        allow_credentials=True,
        allow_methods=["*"],
        # ``["*"]`` reflects the browser's requested headers, so the custom
        # request headers the client sends — Authorization, X-Tenant-ID and
        # X-Office-ID (OFF-SCOPE-3, the caller's working office) — are all
        # allowed through preflight without listing each one.
        allow_headers=["*"],
        # ENG-02: Content-Disposition so browser code can read a download file name.
        expose_headers=["X-Request-ID", "X-Process-Time", "Content-Disposition"],
    )

    register_exception_handlers(app)

    app.include_router(api_router, prefix=settings.API_V1_PREFIX)

    # Serve uploaded *branding* assets (account/office logos, provider watermarks).
    #
    # NOTE-DOC-3: UPLOAD_DIR previously hung off a single blanket mount, which made
    # every patient document, claim attachment and progress-note attachment under
    # it world-readable — no token, no tenant check, PHI to anyone who obtained or
    # guessed the path. Only the non-PHI subdirs in UPLOAD_PUBLIC_SUBDIRS are
    # mounted now; the PHI paths are reachable solely through the authenticated
    # ``/content`` endpoints, which re-check tenancy before a byte moves.
    import os

    from fastapi.staticfiles import StaticFiles

    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    for subdir in settings.UPLOAD_PUBLIC_SUBDIRS:
        directory = os.path.join(settings.UPLOAD_DIR, subdir)
        os.makedirs(directory, exist_ok=True)
        app.mount(
            f"{settings.UPLOAD_URL_BASE}/{subdir}",
            StaticFiles(directory=directory),
            name=f"uploads_{subdir}",
        )

    @app.get("/health", tags=["Meta"], operation_id="health_check")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": settings.APP_NAME}

    @app.get("/health/redis", tags=["Meta"], operation_id="redis_health_check")
    def redis_health() -> dict[str, object]:
        """Live Redis connectivity probe (set/get round-trip).

        Use this to verify the VPC egress + REDIS_HOST wiring after a Cloud Run
        deploy. ``{"status": "ok", "connected": true}`` means the service can reach
        Memorystore on its private IP. Never 500s — a broken Redis reports
        ``connected: false`` with the reason so the check itself stays reachable.
        """
        result = redis_store.health()
        return {"status": "ok" if result.get("connected") else "degraded", **result}

    @app.get("/health/messaging", tags=["Meta"], operation_id="messaging_health_check")
    def messaging_health() -> dict[str, object]:
        """Report the real-time fan-out mode.

        Without Redis the WS gateway still works, but delivery is in-process only
        and does NOT cross workers/instances — a failure that is invisible from the
        UI (REST history stays correct while live events silently go missing). This
        endpoint exists so a deploy can be *verified* rather than assumed.

        ``fanout: "redis"`` is the only correct state for multi-instance serving.
        """
        redis_ok = messaging_events.fanout.available
        return {
            "status": "ok",
            "fanout": "redis" if redis_ok else "in_process",
            "cross_worker_delivery": redis_ok,
            "redis_enabled_setting": settings.REDIS_ENABLED,
            "redis_host": settings.REDIS_HOST,
            "warning": None
            if redis_ok
            else (
                "Real-time events will not cross gunicorn workers or Cloud Run "
                "instances. Provision Redis and set REDIS_HOST/REDIS_PORT."
            ),
        }

    _assert_unique_operation_ids(app)
    _assert_no_internal_routes(app)
    _customise_openapi(app)
    return app


def _assert_unique_operation_ids(app: FastAPI) -> None:
    """Fail fast if two routes share an operation_id (would break Orval)."""
    ids = [r.operation_id for r in app.routes if getattr(r, "operation_id", None)]
    dupes = [oid for oid, n in Counter(ids).items() if n > 1]
    if dupes:
        raise RuntimeError(f"Duplicate operation_id(s): {dupes}")


def _assert_no_internal_routes(app: FastAPI) -> None:
    """ENG-01: the public API service never serves worker-only ``/internal/`` routes.

    Internal report routes are registered only for SERVICE_ROLE=report_worker
    (or ``all`` under ENV=dev); the API service is deployed unauthenticated.
    """
    if settings.SERVICE_ROLE != "api":
        return
    leaked = [r.path for r in app.routes if "/internal/" in getattr(r, "path", "")]
    if leaked:
        raise RuntimeError(f"Internal route(s) mounted on the API service: {leaked}")


def _customise_openapi(app: FastAPI) -> None:
    def custom_openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        # Single global bearer security scheme → typed, auth-aware Orval client.
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["BearerAuth"] = {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
        schema["security"] = [{"BearerAuth": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]


app = create_app()
