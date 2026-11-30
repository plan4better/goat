"""Unit tests for goatobs.tracing.

We test that setup_tracing() registers a TracerProvider with the
expected service.name resource attribute, that bound user context
appears as span attributes when a span is started, and that an outgoing
httpx span names the address without its query or user info, so a key a
URL carries (`apikey=`, a signed link) never reaches a trace.
"""

from typing import Any

import httpcore
import httpx
import pytest
from goatobs import tracing
from goatobs.context import bind_user_context
from goatobs.tracing import setup_tracing
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import SpanKind


@pytest.fixture(autouse=True)
def _reset_tracer_provider():
    """OTel global state needs explicit reset between tests.

    The SDK only allows set_tracer_provider() once per process (uses a
    Once guard). We reset both the global _TRACER_PROVIDER and the
    _TRACER_PROVIDER_SET_ONCE guard directly so each test starts fresh.
    """
    import opentelemetry.trace as _ot

    yield

    # Reset the Once guard so set_tracer_provider works in the next test.
    _ot._TRACER_PROVIDER_SET_ONCE._done = False
    _ot._TRACER_PROVIDER = None

    # Uninstrument all auto-instrumentors so they can be re-instrumented.
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    FastAPIInstrumentor().uninstrument()
    SQLAlchemyInstrumentor().uninstrument()
    HTTPXClientInstrumentor().uninstrument()
    AsyncPGInstrumentor().uninstrument()


def _resource(service_name: str = "testsvc", environment: str = "test") -> Resource:
    return Resource.create(
        {"service.name": service_name, "deployment.environment": environment}
    )


def test_setup_tracing_registers_provider_with_service_name():
    setup_tracing(resource=_resource(), otlp_endpoint=None)

    provider = otel_trace.get_tracer_provider()
    resource = provider.resource  # type: ignore[attr-defined]
    assert resource.attributes["service.name"] == "testsvc"
    assert resource.attributes["deployment.environment"] == "test"


def test_user_context_attached_to_active_span():
    """When a span is active and user is bound, span attributes include user.id/email/realm."""
    setup_tracing(resource=_resource(), otlp_endpoint=None)
    tracer = otel_trace.get_tracer("test")

    with bind_user_context(user_id="u1", email="a@b.com", realm="p4b"):
        with tracer.start_as_current_span("op") as span:
            # The user-context span processor copies contextvars onto
            # the span at start; assert by reading the span directly.
            attrs = span.attributes or {}
            assert attrs.get("user.id") == "u1"
            assert attrs.get("user.email") == "a@b.com"
            assert attrs.get("user.realm") == "p4b"


def test_setup_tracing_with_no_otlp_endpoint_uses_only_console_exporter(capsys):
    """When otlp_endpoint=None, traces emit to stdout (useful for local dev)."""
    setup_tracing(resource=_resource(), otlp_endpoint=None)
    tracer = otel_trace.get_tracer("test")
    with tracer.start_as_current_span("dev_span"):
        pass
    out = capsys.readouterr().out
    assert "dev_span" in out


URL = "https://user:s3cretpw@a.example.org/x?apikey=abc&format=png#frag"


class _Pool:
    """Stands in for the connection pool behind httpx's own transports, the
    classes the instrumentation wraps (a `MockTransport` is never traced)."""

    def handle_request(self, request: httpcore.Request) -> httpcore.Response:
        return httpcore.Response(200, content=b"ok")

    async def handle_async_request(
        self, request: httpcore.Request
    ) -> httpcore.Response:
        return httpcore.Response(200, content=b"ok")

    def __enter__(self) -> "_Pool":
        return self

    def __exit__(self, *args: object) -> None:
        pass

    async def __aenter__(self) -> "_Pool":
        return self

    async def __aexit__(self, *args: object) -> None:
        pass


def _traced() -> InMemorySpanExporter:
    """`setup_tracing` as a service runs it, with an in-memory exporter added
    to the provider it installs."""
    setup_tracing(resource=_resource(), otlp_endpoint=None)
    spans = InMemorySpanExporter()
    provider = otel_trace.get_tracer_provider()
    provider.add_span_processor(SimpleSpanProcessor(spans))  # type: ignore[attr-defined]
    return spans


def _client_span(spans: InMemorySpanExporter) -> ReadableSpan:
    [span] = [s for s in spans.get_finished_spans() if s.kind is SpanKind.CLIENT]
    return span


def _assert_no_query(span: ReadableSpan) -> None:
    attributes = dict(span.attributes or {})
    values = [str(value) for value in attributes.values()]
    assert not [value for value in values if "abc" in value or "s3cretpw" in value]
    assert attributes["http.url"] == "https://a.example.org/x"
    assert attributes["url.full"] == "https://a.example.org/x"


def test_httpx_span_drops_query():
    spans = _traced()
    transport = httpx.HTTPTransport()
    transport._pool = _Pool()  # type: ignore[assignment]
    with httpx.Client(transport=transport) as client:
        assert client.get(URL).status_code == 200

    _assert_no_query(_client_span(spans))


async def test_async_httpx_span_drops_query():
    """The instrumentation drops an async hook that is not a coroutine
    function without a word, so the async client needs its own."""
    spans = _traced()
    transport = httpx.AsyncHTTPTransport()
    transport._pool = _Pool()  # type: ignore[assignment]
    async with httpx.AsyncClient(transport=transport) as client:
        assert (await client.get(URL)).status_code == 200

    _assert_no_query(_client_span(spans))


class _Span:
    def __init__(self) -> None:
        self.attributes: dict[str, Any] = {}

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value


class _Request:
    def __init__(self, url: object) -> None:
        self.url = url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://a.example.org:8443/x/y?k=1", "https://a.example.org:8443/x/y"),
        ("http://[fd00::1]:8080/wms?apikey=abc", "http://[fd00::1]:8080/wms"),
        ("https://u:p@a.example.org?token=abc", "https://a.example.org"),
        (
            httpx.URL("https://a.example.org/t/1/2/3.png?sig=abc"),
            "https://a.example.org/t/1/2/3.png",
        ),
    ],
)
def test_the_url_keeps_scheme_host_port_and_path(url: object, expected: str):
    span = _Span()

    tracing._url_without_query(span, _Request(url))  # type: ignore[arg-type]

    assert span.attributes == {"url.full": expected, "http.url": expected}


@pytest.mark.parametrize(
    "url",
    [
        # The parameters httpx before 0.20 handed its transports.
        (b"https", b"a.example.org", None, b"/x?apikey=abc"),
        "/x?apikey=abc",
    ],
)
def test_a_url_without_scheme_and_host_is_replaced(url: object):
    span = _Span()

    tracing._url_without_query(span, _Request(url))  # type: ignore[arg-type]

    assert span.attributes == {"url.full": "REDACTED", "http.url": "REDACTED"}


def test_a_url_that_cannot_be_read_is_replaced_not_raised():
    """The hook runs inside every outgoing request: it must never fail one,
    and never fall back to the address it could not shorten."""

    class _Broken:
        def __str__(self) -> str:
            raise RuntimeError("no text")

    span = _Span()

    tracing._url_without_query(span, _Request(_Broken()))  # type: ignore[arg-type]

    assert span.attributes == {"url.full": "REDACTED", "http.url": "REDACTED"}
