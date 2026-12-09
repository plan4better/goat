"""Metrics and the log line of the connections gateway.

Every gateway request (inspect, resolve, a layer's access or bounds, a tile,
a legend, a preview tile) counts once, its bytes to the browser are summed
and the time the upstream service took is a histogram. The labels are exactly organization, kind,
route and outcome: bounded sets, so no per-connection or per-layer series.
The connection and the layer go into the one log line per request instead,
which names no URL, query or header, so a key or a sign-in never reaches it.
"""

from typing import Literal
from uuid import UUID

import structlog
from goatlib.connections.model import Outcome
from opentelemetry import metrics as otel_metrics
from opentelemetry.metrics import Meter

GatewayRoute = Literal[
    "inspect", "resolve", "access", "bounds", "tile", "legend", "preview"
]

# Bucket bounds in seconds, those of OTel's HTTP duration histograms: the
# SDK's default bounds are meant for milliseconds.
_DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.075,
    0.1,
    0.25,
    0.5,
    0.75,
    1,
    2.5,
    5,
    7.5,
    10,
)

logger = structlog.get_logger("geoapi.gateway")


class GatewayMetrics:
    """The gateway's instruments. The default meter comes from the global
    provider: made at import, before `setup_observability` installs it, the
    instruments bind to it once it is set (and record nothing without it)."""

    def __init__(self, meter: Meter | None = None) -> None:
        meter = meter or otel_metrics.get_meter("geoapi.gateway")
        self._requests = meter.create_counter(
            "goat_gateway_requests",
            description="Requests the connections gateway answered.",
        )
        self._response_bytes = meter.create_counter(
            "goat_gateway_response_bytes",
            unit="By",
            description="Bytes the connections gateway sent to the browser.",
        )
        self._upstream_duration = meter.create_histogram(
            "goat_gateway_upstream_duration",
            unit="s",
            description="Time the upstream service took to answer the gateway.",
            explicit_bucket_boundaries_advisory=_DURATION_BUCKETS,
        )

    def record(
        self,
        *,
        organization: str,
        kind: str,
        route: GatewayRoute,
        outcome: Outcome,
        bytes_sent: int,
        upstream_seconds: float | None,
        connection_id: UUID | None,
        layer_id: str | None,
        status: int,
    ) -> None:
        """Count one gateway request and write its log line. `upstream_seconds`
        is None when no upstream request was made (refused before it)."""
        labels = {
            "organization": organization,
            "kind": kind,
            "route": route,
            "outcome": outcome,
        }
        self._requests.add(1, labels)
        self._response_bytes.add(bytes_sent, labels)
        if upstream_seconds is not None:
            self._upstream_duration.record(upstream_seconds, labels)
        logger.info(
            "gateway.request",
            connection_id=str(connection_id) if connection_id else None,
            layer_id=layer_id,
            route=route,
            status=status,
            bytes=bytes_sent,
            duration_ms=(
                round(upstream_seconds * 1000) if upstream_seconds is not None else None
            ),
            outcome=outcome,
        )


gateway_metrics = GatewayMetrics()
