"""Requests to a saved connection's source carry no trace context.

geoapi traces with goatobs: ``setup_tracing`` instruments the app and patches
httpx's own transports, so an outgoing httpx request inside a traced request
carries ``traceparent`` and ``baggage``. The gateway's tile proxy (and the
description cache behind it), ``POST /connections/inspect`` and a WFS copy
reach a local recording server over real sockets through the connection
client; the server must see GOAT's own headers and the sign-in, never trace
context, baggage, Sentry's header or a cookie, also when the request to the
gateway carried them.

Needs no database: the connection store is a stand-in, the description cache
is the real one over it. Sockets are real, on 127.0.0.1, which the client
reaches as a host in its private hosts list.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

import httpx
import opentelemetry.trace as otel_trace_module
import pytest
from fastapi import FastAPI, HTTPException, Request
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.copy import copy_wfs_layer
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.model import FetchedDocument
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.resources import WfsResource, parse_resource
from goatlib.connections.wfs import WfsAdapter
from goatlib.secrets import parse_keys
from goatobs.tracing import setup_tracing
from opentelemetry import trace as otel_trace
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import SpanKind
from pydantic import SecretStr

from geoapi.config import settings
from geoapi.deps.auth import get_user_id
from geoapi.routers import gateway
from geoapi.services import gateway_state
from geoapi.services.connection_store import ConnectionRecord, LayerConnection
from geoapi.services.description_cache import description_cache_for
from geoapi.services.gateway_signing import sign, signing_keys

pytestmark = pytest.mark.integration

LAYER = "8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f6"
CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")
ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
MEMBER = UUID("11111111-1111-1111-1111-111111111111")
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
EPOCH = 1_800_000_000
PNG = b"\x89PNG\r\n\x1a\n-tile"
HOST = "127.0.0.1"
KEY = "s3cr3t-key"

# What the request to the gateway carries, and what never goes upstream.
INBOUND_TRACE = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
INBOUND = {
    "traceparent": INBOUND_TRACE,
    "tracestate": "vendor=value",
    "baggage": "user_id=u1",
    "sentry-trace": "0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-1",
    "cookie": "session=abc",
}
NEVER_UPSTREAM = {
    "traceparent",
    "tracestate",
    "baggage",
    "sentry-trace",
    "b3",
    "x-b3-traceid",
    "cookie",
}
GOAT_HEADERS = {"host", "accept", "accept-encoding", "user-agent"}
# What each kind of request asks for.
ACCEPT = {
    "GETMAP": "image/*",
    "GETCAPABILITIES": "application/xml, text/xml, application/json;q=0.9, */*;q=0.5",
    "GETFEATURE": "application/json, application/geo+json, application/gml+xml, "
    "text/xml;q=0.9",
}


def _wms_caps(base: str) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Orthophotos</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="{base}/wms?"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Orthophotos</Title>
      <CRS>EPSG:3857</CRS>
      <Layer><Name>dop</Name><Title>DOP</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
""".encode()


def _wfs_caps(base: str) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Parcels</ows:Title><ows:ServiceType>WFS</ows:ServiceType><ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion></ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetFeature">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="{base}/wfs?"/></ows:HTTP></ows:DCP>
      <ows:Parameter name="outputFormat">
        <ows:AllowedValues><ows:Value>application/json</ows:Value></ows:AllowedValues>
      </ows:Parameter>
    </ows:Operation>
  </ows:OperationsMetadata>
  <wfs:FeatureTypeList>
    <wfs:FeatureType><wfs:Name>parcels</wfs:Name><wfs:Title>Parcels</wfs:Title><wfs:DefaultCRS>urn:ogc:def:crs:EPSG::4326</wfs:DefaultCRS>
      <ows:WGS84BoundingBox><ows:LowerCorner>7.0 51.0</ows:LowerCorner><ows:UpperCorner>7.1 51.1</ows:UpperCorner></ows:WGS84BoundingBox></wfs:FeatureType>
  </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>
""".encode()


FEATURES = (
    b'{"type":"FeatureCollection","features":['
    b'{"type":"Feature","properties":{"n":1},'
    b'"geometry":{"type":"Point","coordinates":[7.05,51.05]}}]}'
)


class RecordingServer:
    """A plain http service on 127.0.0.1: a WMS under ``/wms``, a WFS under
    ``/wfs``; keeps the head of every request it receives."""

    def __init__(self) -> None:
        self.heads: list[tuple[str, dict[str, str]]] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    @property
    def base(self) -> str:
        return f"http://{HOST}:{self.port}"

    def _answer(self, target: str) -> tuple[bytes, bytes]:
        path = urlsplit(target).path
        query = {k.upper(): v.upper() for k, v in parse_qsl(urlsplit(target).query)}
        request = query.get("REQUEST")
        if path == "/wms" and request == "GETCAPABILITIES":
            return b"text/xml", _wms_caps(self.base)
        if path == "/wms" and request == "GETMAP":
            return b"image/png", PNG
        if path == "/wfs" and request == "GETCAPABILITIES":
            return b"text/xml", _wfs_caps(self.base)
        if path == "/wfs" and request == "GETFEATURE":
            return b"application/json", FEATURES
        return b"", b""

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            target = lines[0].split(" ")[1]
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if line:
                    name, _, value = line.partition(":")
                    headers[name.strip().lower()] = value.strip()
            self.heads.append((target, headers))
            content_type, body = self._answer(target)
            if body:
                status = b"200 OK"
                typed = b"Content-Type: %s\r\n" % content_type
            else:
                status, typed = b"404 Not Found", b""
            writer.write(
                b"HTTP/1.1 %s\r\n%sContent-Length: %d\r\nConnection: close\r\n\r\n%s"
                % (status, typed, len(body), body)
            )
            await writer.drain()
        finally:
            writer.close()

    async def __aenter__(self) -> RecordingServer:
        self._server = await asyncio.start_server(self._handle, HOST, 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *args: object) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    def names(self) -> set[str]:
        return {name for _, headers in self.heads for name in headers}


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """goatobs' tracing as a service sets it up (no OTLP endpoint), with an
    in-memory exporter beside its own."""
    setup_tracing(
        resource=Resource.create({"service.name": "geoapi-test"}), otlp_endpoint=None
    )
    exporter = InMemorySpanExporter()
    provider = otel_trace.get_tracer_provider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))  # type: ignore[attr-defined]
    try:
        yield exporter
    finally:
        otel_trace_module._TRACER_PROVIDER_SET_ONCE._done = False
        otel_trace_module._TRACER_PROVIDER = None
        HTTPXClientInstrumentor().uninstrument()
        SQLAlchemyInstrumentor().uninstrument()
        AsyncPGInstrumentor().uninstrument()


@pytest.fixture
async def server() -> AsyncIterator[RecordingServer]:
    async with RecordingServer() as running:
        yield running


def _store(layer: LayerConnection) -> AsyncMock:
    store = AsyncMock()
    store.layer.return_value = layer
    store.connection.return_value = layer.connection
    store.stored_description.return_value = None
    store.store_description.return_value = True
    store.user_organization.return_value = ORG
    return store


async def _user(request: Request) -> UUID:
    if request.headers.get("X-Test-User") != str(MEMBER):
        raise HTTPException(401, "Not signed in")
    return MEMBER


def _tile_query() -> dict[str, str]:
    exp = EPOCH + 900
    key = signing_keys(parse_keys(SECRETS_KEY))[0]
    return {
        "v": "1",
        "exp": str(exp),
        "sig": sign(key, "layer-tile", f"{LAYER}|1|", exp),  # type: ignore[arg-type]
    }


async def test_gateway_tile_inspect_and_wfs_copy_send_no_trace_headers(
    spans: InMemorySpanExporter,
    server: RecordingServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sign_in = UpstreamAuth(
        kind="api_key", host=HOST, key=KEY, key_in="header", key_name="X-Api-Key"
    )
    connection = ConnectionRecord(
        id=CONN,
        kind="wms",
        url=f"{server.base}/wms",
        delivery="server",
        allow_public=False,
        status="ok",
        organization_id=ORG,
        deleted=False,
        auth=sign_in,
        config={},
        version=1,
    )
    layer = LayerConnection(
        layer_id=LAYER,
        deleted=False,
        connection=connection,
        resource=parse_resource("wms", {"layers": ["dop"]}),
        state="ok",
    )
    client = UpstreamClient(private_hosts={HOST})
    monkeypatch.setattr(gateway, "connection_store", _store(layer))
    monkeypatch.setattr(
        "geoapi.services.description_cache.connection_store", _store(layer)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    monkeypatch.setattr(
        gateway_state, "description_cache", description_cache_for(client)
    )
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    monkeypatch.setattr(gateway, "_epoch", lambda: EPOCH)
    gateway._fetching.clear()
    gateway._preview_requests.clear()

    traced = FastAPI()
    traced.include_router(gateway.router)
    traced.dependency_overrides[get_user_id] = _user
    FastAPIInstrumentor.instrument_app(traced)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=traced), base_url="http://test"
        ) as c:
            tile = await c.get(
                f"/layers/{LAYER}/proxy/tiles/3/2/5",
                params=_tile_query(),
                headers=INBOUND,
            )
            assert tile.status_code == 200, tile.text
            assert tile.content == PNG
            inspected = await c.post(
                "/connections/inspect",
                json={
                    "url": f"{server.base}/wfs",
                    "kind": "wfs",
                    "delivery": "server",
                    "auth_kind": "api_key",
                    "key": KEY,
                    "api_key_in": "header",
                    "api_key_name": "X-Api-Key",
                },
                headers={**INBOUND, "X-Test-User": str(MEMBER)},
            )
            assert inspected.status_code == 200, inspected.text
            assert inspected.json()["state"] == "described", inspected.text

        # A WFS copy, as a tools worker runs it: inside a traced span.
        caps_url = capabilities_request_url(f"{server.base}/wfs", "wfs")
        description = WfsAdapter().parse(
            f"{server.base}/wfs",
            {
                caps_url: FetchedDocument(
                    url=caps_url, status=200, body=_wfs_caps(server.base)
                )
            },
        )
        work_dir = tmp_path / "copy"
        work_dir.mkdir()
        tracer = otel_trace.get_tracer("worker")
        with tracer.start_as_current_span("copy"):
            copied = await copy_wfs_layer(
                client, description, WfsResource(type_name="parcels"), sign_in, work_dir
            )
        assert copied.parquet.exists()

        # Control: the same process's own httpx clients do propagate.
        with tracer.start_as_current_span("control"):
            async with httpx.AsyncClient() as plain:
                await plain.get(f"{server.base}/control")
    finally:
        FastAPIInstrumentor.uninstrument_app(traced)
        await client.aclose()
        gateway._fetching.clear()
        gateway._preview_requests.clear()

    *upstream, (control_target, control) = server.heads
    assert control_target == "/control"
    assert "traceparent" in control

    targets = [target for target, _ in upstream]
    assert any("GETMAP" in target.upper() for target in targets)
    assert sum("GETCAPABILITIES" in target.upper() for target in targets) >= 2
    assert any("GETFEATURE" in target.upper() for target in targets)
    for target, headers in upstream:
        assert not set(headers) & NEVER_UPSTREAM, (target, headers)
        assert set(headers) <= GOAT_HEADERS | {"x-api-key"}, (target, headers)
        assert headers["user-agent"].startswith("GOAT/")
        assert headers["x-api-key"] == KEY
        request = dict(parse_qsl(urlsplit(target).query))
        kind = {k.upper(): v.upper() for k, v in request.items()}.get("REQUEST")
        assert headers["accept"] == ACCEPT[kind], (target, headers)

    # The gateway's requests ran inside the server span the inbound
    # traceparent started: there was a context to propagate.
    server_spans = [
        span for span in spans.get_finished_spans() if span.kind is SpanKind.SERVER
    ]
    assert any(
        format(span.context.trace_id, "032x") == INBOUND_TRACE.split("-")[1]
        for span in server_spans
    )
