"""Gateway metrics: three instruments labelled by organization, kind, route
and outcome only, and one log line per request without the upstream URL."""

from collections.abc import Iterator
from typing import Any, get_args
from uuid import UUID

import opentelemetry.metrics._internal as otel_metrics_internal
import pytest
import structlog
from opentelemetry import metrics as otel_metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from geoapi.services.gateway_metrics import (
    GatewayMetrics,
    GatewayRoute,
    gateway_metrics,
)

CONNECTION_ID = UUID("6f1c2b9e-4d3a-4b8f-9c1e-2a7d5e8f0b13")
LABELS = {"organization", "kind", "route", "outcome"}


@pytest.fixture
def reader() -> InMemoryMetricReader:
    return InMemoryMetricReader()


@pytest.fixture
def metrics(reader: InMemoryMetricReader) -> GatewayMetrics:
    return GatewayMetrics(MeterProvider(metric_readers=[reader]).get_meter("t"))


def _record(metrics: GatewayMetrics, **overrides: Any) -> None:
    values: dict[str, Any] = {
        "organization": "org-1",
        "kind": "wms",
        "route": "tile",
        "outcome": "ok",
        "bytes_sent": 1234,
        "upstream_seconds": 0.25,
        "connection_id": CONNECTION_ID,
        "layer_id": "0b5e4a4c-0000-4000-8000-000000000001",
        "status": 200,
    }
    values.update(overrides)
    metrics.record(**values)


def _points(reader: InMemoryMetricReader) -> dict[str, tuple[str, list[Any]]]:
    data = reader.get_metrics_data()
    found: dict[str, tuple[str, list[Any]]] = {}
    for resource_metrics in data.resource_metrics if data else []:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                found[metric.name] = (metric.unit, list(metric.data.data_points))
    return found


def test_metric_labels(metrics: GatewayMetrics, reader: InMemoryMetricReader) -> None:
    _record(metrics)

    points = _points(reader)
    assert set(points) == {
        "goat_gateway_requests",
        "goat_gateway_response_bytes",
        "goat_gateway_upstream_duration",
    }
    for _unit, data_points in points.values():
        assert data_points
        for point in data_points:
            assert set(point.attributes) == LABELS
            assert dict(point.attributes) == {
                "organization": "org-1",
                "kind": "wms",
                "route": "tile",
                "outcome": "ok",
            }


def test_every_gateway_route_is_a_label(
    metrics: GatewayMetrics, reader: InMemoryMetricReader
) -> None:
    routes = get_args(GatewayRoute)
    assert set(routes) == {
        "inspect",
        "resolve",
        "access",
        "bounds",
        "tile",
        "legend",
        "preview",
    }
    for route in routes:
        _record(metrics, route=route)

    _unit, requests = _points(reader)["goat_gateway_requests"]
    assert {point.attributes["route"] for point in requests} == set(routes)


def test_metric_values_and_units(
    metrics: GatewayMetrics, reader: InMemoryMetricReader
) -> None:
    _record(metrics)
    _record(metrics, bytes_sent=66, upstream_seconds=0.75)

    points = _points(reader)
    unit, [requests] = points["goat_gateway_requests"]
    assert requests.value == 2
    unit, [response_bytes] = points["goat_gateway_response_bytes"]
    assert unit == "By"
    assert response_bytes.value == 1300
    unit, [duration] = points["goat_gateway_upstream_duration"]
    assert unit == "s"
    assert duration.count == 2
    assert duration.sum == pytest.approx(1.0)


def test_upstream_duration_buckets_are_seconds(
    metrics: GatewayMetrics, reader: InMemoryMetricReader
) -> None:
    """The SDK's default buckets are milliseconds: a duration in seconds would
    land in the first one almost always."""
    _record(metrics, upstream_seconds=0.3)

    _unit, [duration] = _points(reader)["goat_gateway_upstream_duration"]
    assert duration.explicit_bounds[0] < 0.1
    assert 0.25 in duration.explicit_bounds
    assert 0.5 in duration.explicit_bounds
    assert duration.explicit_bounds[-1] >= 10


def test_no_upstream_duration_without_an_upstream_request(
    metrics: GatewayMetrics, reader: InMemoryMetricReader
) -> None:
    _record(metrics, outcome="refused", upstream_seconds=None, bytes_sent=0)

    points = _points(reader)
    assert "goat_gateway_upstream_duration" not in points
    _unit, [requests] = points["goat_gateway_requests"]
    assert requests.attributes["outcome"] == "refused"


def test_log_line_has_no_url(metrics: GatewayMetrics) -> None:
    with structlog.testing.capture_logs() as logs:
        _record(metrics)

    [line] = logs
    assert set(line) == {
        "event",
        "log_level",
        "connection_id",
        "layer_id",
        "route",
        "status",
        "bytes",
        "duration_ms",
        "outcome",
    }
    assert line["event"] == "gateway.request"
    assert line["log_level"] == "info"
    assert line["connection_id"] == str(CONNECTION_ID)
    assert line["layer_id"] == "0b5e4a4c-0000-4000-8000-000000000001"
    assert line["route"] == "tile"
    assert line["status"] == 200
    assert line["bytes"] == 1234
    assert line["duration_ms"] == 250
    assert line["outcome"] == "ok"


def test_log_line_without_connection_layer_or_upstream(metrics: GatewayMetrics) -> None:
    with structlog.testing.capture_logs() as logs:
        _record(
            metrics,
            route="inspect",
            outcome="timeout",
            connection_id=None,
            layer_id=None,
            upstream_seconds=None,
            status=504,
            bytes_sent=0,
        )

    [line] = logs
    assert line["connection_id"] is None
    assert line["layer_id"] is None
    assert line["duration_ms"] is None
    assert line["status"] == 504


def test_the_module_instance_records_without_a_meter_provider() -> None:
    """At import no meter provider is set yet: recording is a no-op then, and
    the instruments bind to the provider `setup_observability` installs."""
    with structlog.testing.capture_logs() as logs:
        gateway_metrics.record(
            organization="none",
            kind="xyz",
            route="preview",
            outcome="upstream_error",
            bytes_sent=0,
            upstream_seconds=0.1,
            connection_id=CONNECTION_ID,
            layer_id=None,
            status=502,
        )

    assert [line["event"] for line in logs] == ["gateway.request"]


@pytest.fixture
def global_reader() -> Iterator[InMemoryMetricReader]:
    """A global meter provider set after `gateway_metrics` was made, as
    `setup_observability` sets it; OTel allows setting it once per process,
    so the guard is reset afterwards."""
    state = otel_metrics_internal
    saved = (state._METER_PROVIDER, state._METER_PROVIDER_SET_ONCE._done)
    state._METER_PROVIDER = None
    state._METER_PROVIDER_SET_ONCE._done = False
    reader = InMemoryMetricReader()
    otel_metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
    yield reader
    state._METER_PROVIDER, state._METER_PROVIDER_SET_ONCE._done = saved


def test_the_module_instance_binds_to_a_provider_set_later(
    global_reader: InMemoryMetricReader,
) -> None:
    _record(gateway_metrics, upstream_seconds=0.3, bytes_sent=77)

    points = _points(global_reader)
    _unit, [requests] = points["goat_gateway_requests"]
    assert requests.value == 1
    assert set(requests.attributes) == LABELS
    _unit, [response_bytes] = points["goat_gateway_response_bytes"]
    assert response_bytes.value == 77
    unit, [duration] = points["goat_gateway_upstream_duration"]
    assert unit == "s"
    assert duration.count == 1
    assert duration.explicit_bounds == (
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
