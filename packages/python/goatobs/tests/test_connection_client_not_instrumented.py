"""The client that reaches saved connections' sources stays uninstrumented.

``setup_tracing`` patches httpx's own transport classes, so every httpx
client of a service sends trace context. goatlib's connection client sends
its requests through a transport of its own, which the patch never wraps,
and removes trace headers itself (goatlib's ``test_fetch_headers``).
``NO_PROPAGATION`` names it, and these tests pin both.
"""

import asyncio

import httpx
import opentelemetry.trace as otel_trace_module
import pytest
from goatlib.connections import fetch
from goatobs.tracing import NO_PROPAGATION, setup_tracing
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource


@pytest.fixture(autouse=True)
def _reset_tracing():
    yield
    otel_trace_module._TRACER_PROVIDER_SET_ONCE._done = False
    otel_trace_module._TRACER_PROVIDER = None
    HTTPXClientInstrumentor().uninstrument()


def test_no_propagation_names_the_connection_client():
    assert NO_PROPAGATION == ("goatlib.connections.fetch",)
    assert fetch.__name__ in NO_PROPAGATION


def test_setup_tracing_never_wraps_the_connection_transport():
    setup_tracing(
        resource=Resource.create({"service.name": "testsvc"}), otlp_endpoint=None
    )
    # The patch is in place for httpx's own transport ...
    assert hasattr(httpx.AsyncHTTPTransport.handle_async_request, "__wrapped__")
    # ... and not for the connection client's.
    transport = fetch._PinnedTransport
    assert not issubclass(transport, httpx.AsyncHTTPTransport)
    assert not hasattr(transport.handle_async_request, "__wrapped__")
    client = fetch.UpstreamClient(private_hosts=frozenset())
    try:
        handle = client._client._transport.handle_async_request
        assert not hasattr(handle, "__wrapped__")
    finally:
        asyncio.run(client.aclose())
