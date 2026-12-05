import asyncio
import re
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import (
    request_validation_exception_handler as default_request_validation_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from goatlib.api import mount_api_docs
from goatlib.style.map_rows import MAX_DOCUMENT_BYTES
from goatobs import setup_observability
from sqlalchemy.exc import IntegrityError
from starlette.middleware.cors import CORSMiddleware

import core._dotenv  # noqa: E402, F401, I001
from core.accounts.sync import retry_loop
from core.core.config import settings
from core.core.revision import ChangedElsewhereError
from core.crud.crud_billing_terms import seed_default_credit_rates
from core.db.session import session_manager
from core.endpoints.v2.api import router as api_router_v2
from core.health import build_prober
from core.support.body_limit import BodyLimit, SupportBodyLimit
from core.support.deps import close_support_provider


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    print("Starting up...")
    session_manager.init(settings.ASYNC_SQLALCHEMY_DATABASE_URI)

    # The metering SQL reads its rates from customer.credit_rate: until the
    # billing system pushes its terms, it charges at the default rates. Written
    # here, where core runs with its whole configuration (the migrate job may not).
    if settings.billing_enabled:
        async with session_manager.session() as session:
            await seed_default_credit_rates(session)

    # Object-storage probing. Reports goat_dependency_up through the OTLP path
    # goatobs already set up; nothing here is wired to a readiness probe, so a
    # failing dependency never pulls pods out of the load balancer.
    prober = build_prober()
    probing = None
    if prober is not None:
        prober.register_gauge()
        probing = asyncio.create_task(prober.run_forever())

    # Account reports that failed are re-sent from here; every replica runs it,
    # which is harmless (the operations are idempotent).
    syncing = (
        asyncio.create_task(retry_loop()) if settings.accounts_sync_enabled else None
    )

    yield

    print("Shutting down...")
    if syncing is not None:
        syncing.cancel()
        await asyncio.gather(syncing, return_exceptions=True)
    if probing is not None:
        probing.cancel()
        await asyncio.gather(probing, return_exceptions=True)
    await close_support_provider()
    await session_manager.close()


app = FastAPI(
    title=settings.PROJECT_NAME,
    # Both docs pages are served by goatlib.api.mount_api_docs below (see the
    # call for why); FastAPI's built-ins cannot carry a favicon.
    docs_url=None,
    redoc_url=None,
    openapi_url=f"{settings.API_V2_STR}/openapi.json",
    lifespan=lifespan,
)

# Docs pages + shared GOAT favicon, one implementation for all services.
mount_api_docs(
    app,
    openapi_url=f"{settings.API_V2_STR}/openapi.json",
    swagger_ui_parameters={"persistAuthorization": True},
)

# Attach OTel auto-instrumentation directly to this app. Module-top
# placement (not inside lifespan) so middleware is installed before the
# first request arrives. Env-var-gated — no-op when OTEL_ENABLED is
# unset/false, so other GOAT operators see no behavior change.
setup_observability(service_name="core", fastapi_app=app)


@app.exception_handler(ValueError)
async def value_error_exception_handler(
    request: Request, exc: ValueError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": str(exc)},
    )


_CONNECTION_PATH = f"{settings.API_V2_STR}/connection"


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """FastAPI's 422, except under /connection: there a body carries a
    password or key, and a missing-field error puts the whole body into its
    `input` (and a validator's error into `ctx`), so both are left out. The
    path is compared without the root path, which a proxy or the server's
    --root-path puts in front of it."""
    path = request.scope.get("path", "")
    root_path = request.scope.get("root_path", "")
    if root_path and (path == root_path or path.startswith(f"{root_path}/")):
        path = path[len(root_path) :]
    if path == _CONNECTION_PATH or path.startswith(f"{_CONNECTION_PATH}/"):
        errors = [
            {key: value for key, value in error.items() if key not in ("input", "ctx")}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": jsonable_encoder(errors)},
        )
    return await default_request_validation_handler(request, exc)


# Added before CORS so that CORS wraps it and a 413 still carries the headers.
app.add_middleware(
    SupportBodyLimit,
    max_bytes=55 * 1024 * 1024,
    prefix=f"{settings.API_V2_STR}/support",
)

# The routes that take a style document, a map state or a scene: a body above
# the cap is refused before FastAPI reads and parses it. A style body is
# {base_rev, document} with a document of at most MAX_DOCUMENT_BYTES of compact
# UTF-8 JSON; the cap leaves room for the same document in ASCII escapes (six
# bytes for a two-byte character) with default separators, so a document within
# its limit is never refused here and the handler's own check answers for it.
STYLE_BODY_MAX_BYTES = 4 * MAX_DOCUMENT_BYTES
STYLE_BODY_PATHS = (
    rf"{re.escape(settings.API_V2_STR)}/("
    r"project/[^/]+/layer/[^/]+/style(/[^/]+(/check)?)?"
    r"|layer/[^/]+/style"
    r"|project/[^/]+/(layer|group)/[^/]+/map-state"
    r")/?"
)
# The project update carries the scene and a whole dashboard (`builder_config`,
# which has no limit of its own): a cap far above any dashboard the builder
# saves, which still bounds what is parsed.
PROJECT_BODY_MAX_BYTES = 8 * 1024 * 1024
PROJECT_BODY_PATHS = rf"{re.escape(settings.API_V2_STR)}/project/[^/]+/?"
for max_bytes, paths in (
    (STYLE_BODY_MAX_BYTES, STYLE_BODY_PATHS),
    (PROJECT_BODY_MAX_BYTES, PROJECT_BODY_PATHS),
):
    app.add_middleware(
        BodyLimit,
        max_bytes=max_bytes,
        paths=paths,
        detail={"code": "body_too_large"},
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # The web app runs on another origin: it reads the map request's ETag to ask with If-None-Match,
    # and names a downloaded export (CSV) from Content-Disposition.
    expose_headers=["ETag", "Content-Disposition"],
    # Chromium caps preflight caching at two hours (Safari keeps 600 s, Firefox allows more).
    max_age=7200,
)

from goatlib.auth import JOSEError  # noqa: E402
from goatobs import build_auth_context_middleware  # noqa: E402

from core.deps.auth import decode_token  # noqa: E402

app.middleware("http")(
    build_auth_context_middleware(decode_token, decode_errors=(JOSEError,))
)


@app.get("/api/healthz", description="Health Check", tags=["Health Check"])
def ping() -> dict[str, str]:
    """Health check."""
    return {"ping": "pong!"}


app.include_router(api_router_v2, prefix=settings.API_V2_STR)


@app.exception_handler(ChangedElsewhereError)
async def changed_elsewhere_handler(
    request: Request, exc: ChangedElsewhereError
) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=exc.content())


@app.exception_handler(IntegrityError)
async def item_already_exists_handler(
    request: Request, exc: IntegrityError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "message": "object with a unique field already exists.",
            "detail": str(exc.__dict__.get("orig")),
        },
    )
