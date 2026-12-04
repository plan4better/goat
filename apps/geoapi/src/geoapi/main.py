"""GOAT GeoAPI - OGC Features, Tiles, and Processes API.

A clean FastAPI implementation for serving vector tiles, features,
and analytical processes from DuckLake/DuckDB storage.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import (
    request_validation_exception_handler as default_request_validation_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from goatlib.api import RootPathMiddleware, mount_api_docs
from goatlib.auth import JOSEError
from goatlib.connections.fetch import UpstreamClient
from goatlib.utils.credentials import (
    RedactingExceptionFilter,
    RedactingLogFilter,
    redact_exception_text,
)
from goatobs import build_auth_context_middleware, setup_observability
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware, GZipResponder
from starlette.responses import JSONResponse
from starlette.types import Message

from geoapi.catalog_events import start_subscriber, stop_subscriber
from geoapi.config import settings
from geoapi.deps.auth import decode_token
from geoapi.ducklake import ducklake_manager
from geoapi.ducklake_pool import ducklake_pool
from geoapi.ducklake_write import ducklake_write_manager
from geoapi.middleware import credit_metering
from geoapi.middleware.credit_metering import CreditMeteringMiddleware
from geoapi.models import HealthCheck
from geoapi.routers import (
    bundle_edits_router,
    download_router,
    explorer_router,
    expressions_router,
    features_router,
    features_write_router,
    gateway_router,
    metadata_router,
    pt_edits_router,
    rasters_router,
    tiles_router,
)
from geoapi.routers.explorer import cleanup_explorer_dir
from geoapi.services import gateway_state
from geoapi.services.description_cache import description_cache_for
from geoapi.services.layer_service import layer_service

# Configure logging. Without OTEL_ENABLED, the root handler's filter redacts
# the message, its arguments and the traceback (an upstream error names its
# URL with any key) of every record that reaches it. With OTEL_ENABLED,
# goatobs replaces this handler and its structlog chain redacts the traceback
# only (setup_observability below), not messages: code that logs URLs (the
# connections gateway's upstream client) must redact its own log lines with a
# filter on its logger, which holds in both modes.
_log_handler = logging.StreamHandler()
_log_handler.addFilter(RedactingLogFilter())
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[_log_handler],
)
# An unhandled route error is logged on uvicorn's error logger, whose own
# handler bypasses the root one. A filter on the logger, because uvicorn
# installs its handlers after importing this module, and for the traceback
# only, because uvicorn's formatters read the message's arguments again.
logging.getLogger("uvicorn.error").addFilter(RedactingExceptionFilter())
logger = logging.getLogger(__name__)


class TimeoutMiddleware(BaseHTTPMiddleware):
    """Middleware to enforce request timeouts based on endpoint type."""

    async def dispatch(self, request: Request, call_next):
        """Process request with timeout based on path."""
        # Determine timeout based on endpoint
        path = request.url.path

        # Saving the Explorer's edits keeps its own time (pt_edits): stopped
        # here, its write would run on unseen, holding the bundle's lock.
        if request.method == "POST" and path.endswith("/changes"):
            return await call_next(request)

        if "/tiles/" in path:
            timeout = settings.TILE_TIMEOUT
        elif "/download" in path:
            timeout = settings.DOWNLOAD_TIMEOUT
        elif "/items" in path or "/features" in path:
            timeout = settings.FEATURE_TIMEOUT
        else:
            timeout = settings.REQUEST_TIMEOUT

        try:
            response = await asyncio.wait_for(call_next(request), timeout=timeout)
            return response
        except asyncio.TimeoutError:
            logger.error(f"Request timeout ({timeout}s) exceeded for {path}")
            return JSONResponse(
                status_code=504,
                content={
                    "error": "Gateway Timeout",
                    "message": f"Request exceeded {timeout} second timeout",
                    "path": path,
                },
            )


class _GZipResponderExceptImages(GZipResponder):
    """Starlette's gzip responder that leaves images as they are: a raster
    tile is compressed already (gzip makes it larger), and passed on as it is
    it keeps its Content-Length. The responder decides on the response's
    start; an excluded content type passes through unbuffered."""

    async def send_with_compression(self, message: Message) -> None:
        await super().send_with_compression(message)
        if message["type"] == "http.response.start":
            content_type = Headers(raw=message["headers"]).get("content-type", "")
            if content_type.startswith("image/"):
                self.content_type_is_excluded = True


class GZipExceptParquet(GZipMiddleware):
    """Compression, except for the Explorer's Parquet files and images: they
    are compressed already, and gzipping them would cost CPU and drop the
    Content-Length (a browser reports download progress from it)."""

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] == "http" and scope["path"].endswith(".parquet"):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http" and "gzip" in Headers(scope=scope).get(
            "Accept-Encoding", ""
        ):
            responder = _GZipResponderExceptImages(
                self.app, self.minimum_size, compresslevel=self.compresslevel
            )
            await responder(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


async def _clean_explorer_hourly() -> None:
    """Remove stale Explorer build folders: now, then every hour."""
    while True:
        try:
            removed = await asyncio.to_thread(cleanup_explorer_dir)
            if removed:
                logger.info("Removed %d stale Explorer snapshot entries", removed)
        except Exception as e:  # never fatal: the next round tries again
            logger.warning("Explorer cleanup failed: %s", e)
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan manager.

    Initializes DuckLake connection and layer service on startup,
    cleans up on shutdown.
    """
    logger.info("Starting GeoAPI...")

    # Initialize DuckLake connection pool for tiles (4 concurrent connections)
    ducklake_pool.init()

    # Initialize single DuckLake connection for schema lookups / downloads.
    ducklake_manager.init(settings)

    # The write-capable DuckLake connection is created lazily on first write
    # (see ducklake_write.LazyDuckLakeWriteManager) to avoid paying its catalog
    # memory floor on pods that only serve reads.

    # Initialize layer service (PostgreSQL pool for metadata)
    await layer_service.init()

    # Start the cross-pod catalog-change subscriber (best-effort Redis pub/sub)
    start_subscriber()

    # The connections gateway's upstream client. Connections may reach only
    # CONNECTION_PRIVATE_HOSTS beyond public addresses, never the raster list
    # (it names GOAT's own object store).
    gateway_state.upstream_client = UpstreamClient(
        private_hosts=settings.connection_private_hosts
    )
    gateway_state.description_cache = description_cache_for(
        gateway_state.upstream_client
    )

    explorer_cleanup = asyncio.create_task(_clean_explorer_hourly())
    # Writes the metering counts to Redis every few seconds (billing on only).
    meter_flusher = (
        asyncio.create_task(credit_metering.run_flusher())
        if settings.BILLING_ENABLED
        else None
    )

    logger.info("GeoAPI started successfully")

    yield

    # Cleanup
    logger.info("Shutting down GeoAPI...")
    explorer_cleanup.cancel()
    if meter_flusher is not None:
        # Cancelling runs one last flush, so no counts are lost on shutdown.
        meter_flusher.cancel()
        await asyncio.gather(meter_flusher, return_exceptions=True)
    await layer_service.close()
    gateway_state.description_cache = None
    if gateway_state.upstream_client is not None:
        await gateway_state.upstream_client.aclose()
        gateway_state.upstream_client = None
    stop_subscriber()
    ducklake_pool.close()
    ducklake_write_manager.close()
    ducklake_manager.close()
    logger.info("GeoAPI shutdown complete")


# Create FastAPI application
app = FastAPI(
    title=settings.APP_NAME,
    version="2.0.0",
    description="OGC Features and Tiles API for GOAT layers, powered by DuckDB/DuckLake",
    openapi_url="/api/openapi.json",
    root_path=settings.ROOT_PATH,
    # Both docs pages are served by goatlib.api.mount_api_docs below;
    # FastAPI's built-ins cannot carry a favicon.
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

# Docs pages + shared GOAT favicon, one implementation for all services.
mount_api_docs(app)
# Stripped-prefix requests look like unstripped ones (see ROOT_PATH).
app.add_middleware(RootPathMiddleware)

# OTel auto-instrumentation + structlog. Module-top so middleware is
# installed before the first request arrives. Env-var-gated — no-op
# when OTEL_ENABLED is unset/false.
setup_observability(
    service_name="geoapi",
    fastapi_app=app,
    extra_log_processors=[redact_exception_text],
)

# Bind user_id/email/realm onto logs, spans, and uvicorn access logs
# for any request carrying a valid Bearer token.
app.middleware("http")(
    build_auth_context_middleware(decode_token, decode_errors=(JOSEError,))
)


# Add timeout middleware (first, so it wraps all other middleware)
app.add_middleware(TimeoutMiddleware)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    # Chromium caps preflight caching at two hours (Safari keeps 600 s, Firefox allows more).
    max_age=7200,
)

# Add compression middleware. Level 6 over the default 9: on multi-MB items
# responses level 9 costs ~2x the CPU for ~4% smaller output.
app.add_middleware(GZipExceptParquet, minimum_size=1000, compresslevel=6)

# Egress metering for credits (billing on only): counts response bytes per
# organization and layer in Redis; the traffic_rollup task charges them.
if settings.BILLING_ENABLED:
    app.add_middleware(CreditMeteringMiddleware)

# Include routers
app.include_router(metadata_router)
app.include_router(features_router)
app.include_router(features_write_router)
app.include_router(bundle_edits_router)
app.include_router(tiles_router)
app.include_router(rasters_router)
app.include_router(expressions_router)
app.include_router(download_router)
app.include_router(explorer_router)
app.include_router(gateway_router)
app.include_router(pt_edits_router)


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """FastAPI's 422, except under /connections/: there a body carries a
    password or key, and a missing-field error puts the whole body into its
    `input` (and a validator's error into `ctx`), so both are left out. The
    path is compared without the root path, which RootPathMiddleware puts in
    front of it."""
    path = request.scope.get("path", "")
    root_path = request.scope.get("root_path", "")
    if root_path and (path == root_path or path.startswith(f"{root_path}/")):
        path = path[len(root_path) :]
    if path.startswith("/connections/"):
        errors = [
            {key: value for key, value in error.items() if key not in ("input", "ctx")}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422, content={"detail": jsonable_encoder(errors)}
        )
    return await default_request_validation_handler(request, exc)


@app.get(
    "/healthz",
    summary="Health check",
    response_model=HealthCheck,
    tags=["Health"],
)
async def health_check() -> HealthCheck:
    """Health check endpoint."""
    return HealthCheck(status="ok", ping="pong")
