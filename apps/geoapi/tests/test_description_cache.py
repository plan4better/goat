"""The connections gateway's description cache, the server reads behind it and
the map requests built from a description."""

import asyncio
import base64
import gc
import threading
import weakref
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient, UpstreamError
from goatlib.connections.inspect import Described, inspect_step, resolve
from goatlib.connections.model import (
    FetchedDocument,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.resources import (
    EmptyResource,
    WfsResource,
    WmsResource,
    WmtsResource,
)

from geoapi.services import description_cache as cache_module
from geoapi.services.connection_store import (
    ConnectionRecord,
    ConnectionStore,
    LayerConnection,
    StoredDescription,
)
from geoapi.services.description_cache import (
    DESCRIPTION_MAX_AGE_SECONDS,
    DESCRIPTION_TTL_SECONDS,
    FAILURE_TTL_SECONDS,
    MAX_DESCRIPTIONS,
    DescriptionCache,
    fetch_description,
    map_request_for,
    styled_resource,
)

CONNECTION_ID = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")
ADDRESS = "https://geo.example.org/geobasis/wms_nw_dop"
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)

WMS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Orthophotos</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/geobasis/wms_nw_dop?"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Orthophotos NRW</Title>
      <CRS>EPSG:3857</CRS>
      <EX_GeographicBoundingBox><westBoundLongitude>5.8</westBoundLongitude><eastBoundLongitude>9.5</eastBoundLongitude><southBoundLatitude>50.3</southBoundLatitude><northBoundLatitude>52.6</northBoundLatitude></EX_GeographicBoundingBox>
      <Layer>
        <Name>nw_dop_rgb</Name>
        <Title>DOP colour</Title>
        <Style><Name>default</Name><Title>Default</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/day.png"/></LegendURL></Style>
        <Style><Name>night</Name><Title>Night</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/night.png"/></LegendURL></Style>
      </Layer>
      <Layer><Name>nw_dop_cir</Name><Title>DOP colour infrared</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""

WFS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:ave="http://example.org/ave">
  <ows:ServiceIdentification><ows:Title>Parcels</ows:Title><ows:ServiceType>WFS</ows:ServiceType><ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion></ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetFeature">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="https://geo.example.org/geobasis/wms_nw_dop?"/></ows:HTTP></ows:DCP>
      <ows:Parameter name="outputFormat"><ows:AllowedValues><ows:Value>application/json</ows:Value></ows:AllowedValues></ows:Parameter>
    </ows:Operation>
  </ows:OperationsMetadata>
  <wfs:FeatureTypeList>
    <wfs:FeatureType><wfs:Name>ave:Flurstueck</wfs:Name><wfs:Title>Parcel</wfs:Title><wfs:DefaultCRS>urn:ogc:def:crs:EPSG::25832</wfs:DefaultCRS>
      <ows:WGS84BoundingBox><ows:LowerCorner>5.8 50.3</ows:LowerCorner><ows:UpperCorner>9.5 52.6</ows:UpperCorner></ows:WGS84BoundingBox></wfs:FeatureType>
    <wfs:FeatureType><wfs:Name>ave:Gebaeude</wfs:Name><wfs:Title>Building</wfs:Title><wfs:DefaultCRS>urn:ogc:def:crs:EPSG::25832</wfs:DefaultCRS></wfs:FeatureType>
  </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>
"""


def _record(
    version: int = 1,
    *,
    url: str = ADDRESS,
    kind: str = "wms",
    auth: UpstreamAuth | None = None,
    connection_id: UUID = CONNECTION_ID,
) -> ConnectionRecord:
    return ConnectionRecord(
        id=connection_id,
        kind=kind,
        url=url,
        delivery="server",
        allow_public=False,
        status="ok",
        organization_id=None,
        deleted=False,
        auth=auth or UpstreamAuth(kind="none", host="geo.example.org"),
        config={},
        version=version,
    )


def _description(title: str = "Orthophotos") -> ServiceDescription:
    return ServiceDescription(
        kind="wms",
        address=ADDRESS,
        title=title,
        multiple=True,
        mode="live",
        direct=False,
    )


def _described(address: str, caps: bytes) -> ServiceDescription:
    """The description the engine gives for WMS capabilities, the WFS
    capabilities of the same address answering 404."""
    documents: dict[str, FetchedDocument] = {}
    while True:
        step = inspect_step(address, kind="wms", documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            if not documents:
                documents[url] = FetchedDocument(url=url, status=200, body=caps)
            else:
                documents[url] = FetchedDocument(url=url, status=404)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Calls:
    """An async callable that counts its calls and answers from ``answer``."""

    def __init__(self, answer: Callable[..., object]) -> None:
        self.answer = answer
        self.calls: list[tuple[object, ...]] = []

    async def __call__(self, *args: object) -> object:
        self.calls.append(args)
        result = self.answer(*args)
        if asyncio.iscoroutine(result):
            result = await result
        return result


def _nothing_stored(connection_id: UUID) -> None:
    return None


def _stored_ok(connection: ConnectionRecord, description: ServiceDescription) -> bool:
    return True


def _cache(
    fetch: Calls,
    *,
    load_stored: Calls | None = None,
    store: Calls | None = None,
    clock: Clock | None = None,
) -> DescriptionCache:
    return DescriptionCache(
        fetch=fetch,  # type: ignore[arg-type]
        load_stored=load_stored or Calls(_nothing_stored),  # type: ignore[arg-type]
        store=store or Calls(_stored_ok),  # type: ignore[arg-type]
        clock=clock or Clock(),
        now=lambda: NOW,
    )


def test_constants() -> None:
    assert DESCRIPTION_TTL_SECONDS == 3600
    assert FAILURE_TTL_SECONDS == 30
    assert MAX_DESCRIPTIONS == 200
    assert DESCRIPTION_MAX_AGE_SECONDS == 86400


async def test_single_flight() -> None:
    description = _description()

    async def slow(connection: ConnectionRecord) -> ServiceDescription:
        await asyncio.sleep(0.05)
        return description

    fetch = Calls(slow)
    cache = _cache(fetch)
    results = await asyncio.gather(*(cache.get(_record()) for _ in range(10)))
    assert len(fetch.calls) == 1
    assert all(result is description for result in results)


async def test_cancelled_caller_leaves_the_flight_running() -> None:
    description = _description()
    started = asyncio.Event()

    async def slow(connection: ConnectionRecord) -> ServiceDescription:
        started.set()
        await asyncio.sleep(0.05)
        return description

    fetch = Calls(slow)
    cache = _cache(fetch)
    first = asyncio.create_task(cache.get(_record()))
    await started.wait()
    second = asyncio.create_task(cache.get(_record()))
    await asyncio.sleep(0)
    first.cancel()
    assert await second is description
    assert len(fetch.calls) == 1


async def test_new_version_fetches_again() -> None:
    fetch = Calls(lambda connection: _description(f"v{connection.version}"))
    cache = _cache(fetch)
    assert (await cache.get(_record(1))).title == "v1"
    assert (await cache.get(_record(2))).title == "v2"
    assert len(fetch.calls) == 2
    # The older version stays for callers still holding the older row.
    assert (await cache.get(_record(1))).title == "v1"
    assert (await cache.get(_record(2))).title == "v2"
    assert len(fetch.calls) == 2


async def test_older_version_is_kept_beside_the_newer() -> None:
    """A pod where one layer reloaded the row (version 2) while sibling
    layers still hold version 1: their tiles read the old address once, not
    on every request, whether that read succeeds or fails."""
    for fail_old in (False, True):
        fetches: list[int] = []

        def answer(connection: ConnectionRecord, fail: bool = fail_old) -> object:
            fetches.append(connection.version)
            if fail and connection.version == 1:
                raise ServiceRefused("unreachable")
            return _description(f"v{connection.version}")

        cache = _cache(Calls(answer))
        await cache.get(_record(2))
        for _ in range(5):
            try:
                assert (await cache.get(_record(1))).title == "v1"
            except ServiceRefused:
                assert fail_old
        assert fetches == [2, 1], fail_old
        assert (await cache.get(_record(2))).title == "v2"
        assert fetches == [2, 1]


async def test_older_versions_bounded_per_connection() -> None:
    fetch = Calls(lambda connection: _description(f"v{connection.version}"))
    cache = _cache(fetch)
    for version in (1, 2, 3):
        await cache.get(_record(version))
    assert sorted(key for key in cache._entries) == [
        (CONNECTION_ID, 2),
        (CONNECTION_ID, 3),
    ]
    # A read for a version older than both kept ones is answered, not kept.
    assert (await cache.get(_record(1))).title == "v1"
    assert sorted(key for key in cache._entries) == [
        (CONNECTION_ID, 2),
        (CONNECTION_ID, 3),
    ]


async def test_older_version_expires_with_the_normal_ttl() -> None:
    clock = Clock()
    fetch = Calls(lambda connection: _description(f"v{connection.version}"))
    cache = _cache(fetch, clock=clock)
    await cache.get(_record(1))
    await cache.get(_record(2))
    clock.t += DESCRIPTION_TTL_SECONDS + 1
    await cache.get(_record(1))
    assert [call[0].version for call in fetch.calls] == [1, 2, 1]  # type: ignore[attr-defined]


async def test_ttl() -> None:
    clock = Clock()
    fetch = Calls(lambda connection: _description())
    cache = _cache(fetch, clock=clock)
    await cache.get(_record())
    clock.t += DESCRIPTION_TTL_SECONDS - 1
    await cache.get(_record())
    assert len(fetch.calls) == 1
    clock.t += 2
    await cache.get(_record())
    assert len(fetch.calls) == 2


async def test_failure_cached_briefly() -> None:
    clock = Clock()

    def fail(connection: ConnectionRecord) -> ServiceDescription:
        raise UpstreamError(502, "upstream_error")

    fetch = Calls(fail)
    cache = _cache(fetch, clock=clock)
    with pytest.raises(UpstreamError):
        await cache.get(_record())
    clock.t += FAILURE_TTL_SECONDS - 1
    with pytest.raises(UpstreamError):
        await cache.get(_record())
    assert len(fetch.calls) == 1
    clock.t += 2
    with pytest.raises(UpstreamError):
        await cache.get(_record())
    assert len(fetch.calls) == 2


async def test_lru_beyond_max_descriptions() -> None:
    fetch = Calls(lambda connection: _description())
    cache = _cache(fetch)
    first = _record(connection_id=uuid4())
    await cache.get(first)
    for _ in range(MAX_DESCRIPTIONS - 1):
        await cache.get(_record(connection_id=uuid4()))
    # A hit makes the first one the most recently used.
    await cache.get(first)
    await cache.get(_record(connection_id=uuid4()))
    assert len(cache._entries) == MAX_DESCRIPTIONS
    assert (first.id, first.version) in cache._entries
    assert len(fetch.calls) == MAX_DESCRIPTIONS + 1


async def test_drop_forgets_every_version() -> None:
    fetch = Calls(lambda connection: _description())
    cache = _cache(fetch)
    await cache.get(_record())
    cache.drop(CONNECTION_ID)
    await cache.get(_record())
    assert len(fetch.calls) == 2


def _stored(
    age: timedelta, *, current: bool = True, title: str = "stored", version: int = 1
) -> StoredDescription:
    return StoredDescription(
        description=_description(title),
        described_at=NOW - age,
        current=current,
        version=version,
    )


async def test_cache_falls_back_to_stored_description() -> None:
    clock = Clock()
    load_stored = Calls(lambda connection_id: _stored(timedelta(minutes=10)))
    fetch = Calls(lambda connection: _description("fetched"))
    store = Calls(_stored_ok)
    cache = _cache(fetch, load_stored=load_stored, store=store, clock=clock)
    assert (await cache.get(_record())).title == "stored"
    assert load_stored.calls == [(CONNECTION_ID,)]
    assert fetch.calls == []
    assert store.calls == []
    # Its age counts from described_at: 50 more minutes reach the TTL.
    clock.t += 50 * 60 - 1
    assert (await cache.get(_record())).title == "stored"
    clock.t += 2
    load_stored.answer = lambda connection_id: _stored(timedelta(minutes=61))
    assert (await cache.get(_record())).title == "fetched"
    assert len(fetch.calls) == 1


async def test_stored_description_gets_the_address_keys_back() -> None:
    stored = _description().model_copy(
        update={"get_map_base": "https://geo.example.org/geobasis/wms_nw_dop?"}
    )
    load_stored = Calls(
        lambda connection_id: StoredDescription(
            description=stored, described_at=NOW, current=True, version=1
        )
    )
    cache = _cache(Calls(lambda connection: _description()), load_stored=load_stored)
    got = await cache.get(_record(url=f"{ADDRESS}?token=T1"))
    assert got.get_map_base is not None
    assert got.get_map_base.endswith("token=T1")


async def test_cache_fetches_when_stored_is_older_than_ttl() -> None:
    fetched = _description("fetched")
    fetch = Calls(lambda connection: fetched)
    store = Calls(_stored_ok)
    cache = _cache(
        fetch,
        load_stored=Calls(lambda connection_id: _stored(timedelta(hours=2))),
        store=store,
    )
    connection = _record()
    assert await cache.get(connection) is fetched
    assert len(fetch.calls) == 1
    assert store.calls == [(connection, fetched)]


async def test_cache_fetches_when_updated_after_described() -> None:
    fetch = Calls(lambda connection: _description("fetched"))
    cache = _cache(
        fetch,
        load_stored=Calls(
            lambda connection_id: _stored(timedelta(minutes=10), current=False)
        ),
    )
    assert (await cache.get(_record())).title == "fetched"
    assert len(fetch.calls) == 1


async def test_stored_description_of_a_newer_version_is_not_used() -> None:
    # An address change (v1 -> v2): another pod read the new address with the
    # v2 row and stored it; this pod still holds the v1 record.
    fetch = Calls(lambda connection: _description("read for v1"))
    store = Calls(_stored_ok)
    load_stored = Calls(
        lambda connection_id: _stored(
            timedelta(minutes=10), title="stored for v2", version=2
        )
    )
    cache = _cache(fetch, load_stored=load_stored, store=store)
    old = _record(1)
    assert (await cache.get(old)).title == "read for v1"
    assert fetch.calls == [(old,)]
    # With the v2 record the stored description is taken.
    assert (await cache.get(_record(2))).title == "stored for v2"
    assert len(fetch.calls) == 1


async def test_stored_description_parsed_off_the_event_loop() -> None:
    """The stored JSON is validated in a worker thread: a description of
    thousands of layers would otherwise hold the event loop on every read."""
    description = _described(ADDRESS, WMS_CAPS)

    class Db:
        async def fetchrow(self, query: str, *args: object) -> dict[str, object]:
            return {
                "description": description.model_dump_json(),
                "described_at": NOW,
                "current": True,
                "version": 1,
            }

        async def fetch(self, query: str, *args: object) -> list[object]:
            return []

    loop_thread = threading.get_ident()
    threads: list[int] = []
    validate = ServiceDescription.model_validate_json

    def spy(data: str | bytes) -> ServiceDescription:
        threads.append(threading.get_ident())
        return validate(data)

    store = ConnectionStore(Db(), secret_box=lambda: None)
    with patch.object(ServiceDescription, "model_validate_json", spy):
        stored = await store.stored_description(CONNECTION_ID)
    assert stored is not None
    assert stored.description == description
    assert threads and loop_thread not in threads


async def test_failing_load_stored_reads_the_service() -> None:
    def broken(connection_id: UUID) -> StoredDescription:
        raise OSError("database down")

    fetch = Calls(lambda connection: _description("fetched"))
    cache = _cache(fetch, load_stored=Calls(broken))
    assert (await cache.get(_record())).title == "fetched"


async def test_fresh_fetch_is_stored() -> None:
    fetched = _description("fetched")
    fetch = Calls(lambda connection: fetched)
    store = Calls(_stored_ok)
    cache = _cache(fetch, store=store)
    connection = _record()
    assert await cache.get(connection) is fetched
    assert store.calls == [(connection, fetched)]

    def broken(connection: ConnectionRecord, description: ServiceDescription) -> bool:
        raise OSError("database down")

    other = _record(connection_id=uuid4())
    broken_store = Calls(broken)
    cache = _cache(fetch, store=broken_store)
    assert await cache.get(other) is fetched
    assert len(broken_store.calls) == 1


async def test_refresh_is_single_flight() -> None:
    fetched = _description("refreshed")

    async def slow(connection: ConnectionRecord) -> ServiceDescription:
        await asyncio.sleep(0.05)
        return fetched

    fetch = Calls(slow)
    store = Calls(_stored_ok)
    load_stored = Calls(lambda connection_id: _stored(timedelta(minutes=1)))
    cache = _cache(fetch, load_stored=load_stored, store=store)
    results = await asyncio.gather(*(cache.refresh(_record()) for _ in range(5)))
    assert all(result is fetched for result in results)
    assert len(fetch.calls) == 1
    assert len(store.calls) == 1
    assert load_stored.calls == []
    # The result replaced the memory entry.
    assert await cache.get(_record()) is fetched
    assert len(fetch.calls) == 1


async def test_refresh_single_flight_per_version() -> None:
    async def slow(connection: ConnectionRecord) -> ServiceDescription:
        await asyncio.sleep(0.05)
        return _description(f"v{connection.version}")

    fetch = Calls(slow)
    cache = _cache(fetch)
    older, newer, again = await asyncio.gather(
        cache.refresh(_record(1)), cache.refresh(_record(2)), cache.refresh(_record(2))
    )
    assert (older.title, newer.title) == ("v1", "v2")
    assert again is newer
    assert [call[0].version for call in fetch.calls] == [1, 2]  # type: ignore[attr-defined]


async def test_failed_refresh_keeps_the_entry() -> None:
    first = _description("first")
    fetch = Calls(lambda connection: first)
    cache = _cache(fetch)
    await cache.get(_record())

    def fail(connection: ConnectionRecord) -> ServiceDescription:
        raise UpstreamError(504, "timeout", network=True)

    fetch.answer = fail
    with pytest.raises(UpstreamError):
        await cache.refresh(_record())
    assert await cache.get(_record()) is first


# --- server reads ----------------------------------------------------------


class Upstream:
    """Answers WMS capabilities, WFS capabilities for SERVICE=WFS, or what
    ``answer`` says; every request recorded."""

    def __init__(
        self, answer: Callable[[httpx.Request], httpx.Response] | None = None
    ) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer(request)
        params = {k.upper(): v for k, v in parse_qsl(urlsplit(str(request.url)).query)}
        body = WFS_CAPS if params.get("SERVICE", "").upper() == "WFS" else WMS_CAPS
        return httpx.Response(
            200, headers={"Content-Type": "application/xml"}, content=body
        )


def _client(upstream: Upstream) -> UpstreamClient:
    """A client whose connection layer is the mock: the HTTP side (sign-in,
    limits, errors) without resolving or pinning."""
    return UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )


BASIC = UpstreamAuth(
    kind="basic", host="geo.example.org", username="reader", password="pw-s3cr3t"
)


async def test_fetch_description_rounds() -> None:
    upstream = Upstream()
    client = _client(upstream)
    try:
        description = await fetch_description(_record(auth=BASIC), client)
    finally:
        await client.aclose()
    assert description.also_wfs is not None
    assert description.also_wfs.count == 2
    assert len(upstream.requests) == 2
    expected = "Basic " + base64.b64encode(b"reader:pw-s3cr3t").decode()
    assert all(r.headers["Authorization"] == expected for r in upstream.requests)
    assert all(r.headers["Host"] == "geo.example.org" for r in upstream.requests)


async def test_fetch_description_401() -> None:
    client = _client(Upstream(lambda request: httpx.Response(401)))
    try:
        with pytest.raises(ServiceRefused) as refused:
            await fetch_description(_record(auth=BASIC), client)
    finally:
        await client.aclose()
    assert refused.value.reason == "refused_sign_in"
    assert refused.value.upstream_status == 401

    page = Upstream(
        lambda request: httpx.Response(
            200, headers={"Content-Type": "text/html"}, content=b"<html>Hi</html>"
        )
    )
    client = _client(page)
    try:
        with pytest.raises(ServiceRefused) as refused:
            await fetch_description(_record(auth=BASIC), client)
    finally:
        await client.aclose()
    assert refused.value.reason == "unrecognised"


async def test_fetch_description_redacts_the_secret_from_the_detail() -> None:
    report = (
        b'<?xml version="1.0"?><ServiceExceptionReport><ServiceException>'
        b"Unknown user pw-s3cr3t</ServiceException></ServiceExceptionReport>"
    )
    client = _client(
        Upstream(
            lambda request: httpx.Response(
                200, headers={"Content-Type": "text/xml"}, content=report
            )
        )
    )
    try:
        with pytest.raises(ServiceRefused) as refused:
            await fetch_description(_record(auth=BASIC), client)
    finally:
        await client.aclose()
    assert refused.value.reason == "unrecognised"
    assert refused.value.detail is not None
    assert "pw-s3cr3t" not in refused.value.detail


async def test_fetch_description_network_failure() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = _client(Upstream(down))
    try:
        with pytest.raises(ServiceRefused) as refused:
            await fetch_description(_record(), client)
    finally:
        await client.aclose()
    assert refused.value.reason == "unreachable"


async def test_fetch_description_reports_its_first_answer() -> None:
    """Reading the service is a capabilities read: what its first document
    answered goes to the connection's status, success included, so a read
    that works again clears a refused sign-in."""
    report = AsyncMock()
    client = _client(Upstream())
    try:
        await fetch_description(_record(auth=BASIC), client, report=report)
    finally:
        await client.aclose()
    report.assert_awaited_once_with(
        CONNECTION_ID, outcome="ok", upstream_status=200, capabilities=True
    )

    report = AsyncMock()
    client = _client(Upstream(lambda request: httpx.Response(401)))
    try:
        with pytest.raises(ServiceRefused):
            await fetch_description(_record(auth=BASIC), client, report=report)
    finally:
        await client.aclose()
    report.assert_awaited_once_with(
        CONNECTION_ID,
        outcome="upstream_error",
        upstream_status=401,
        capabilities=True,
    )

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    report = AsyncMock()
    client = _client(Upstream(down))
    try:
        with pytest.raises(ServiceRefused):
            await fetch_description(_record(), client, report=report)
    finally:
        await client.aclose()
    report.assert_awaited_once_with(
        CONNECTION_ID,
        outcome="upstream_error",
        upstream_status=None,
        capabilities=True,
    )


async def test_the_process_cache_reports_to_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = cache_module.connection_store
    report = AsyncMock()
    monkeypatch.setattr(store, "report", report)
    monkeypatch.setattr(store, "stored_description", AsyncMock(return_value=None))
    monkeypatch.setattr(store, "store_description", AsyncMock(return_value=True))
    client = _client(Upstream())
    try:
        await cache_module.description_cache_for(client).get(_record(auth=BASIC))
    finally:
        await client.aclose()
    report.assert_awaited_once_with(
        CONNECTION_ID, outcome="ok", upstream_status=200, capabilities=True
    )


# --- map requests ----------------------------------------------------------


def _layer(
    resource: object, *, version: int = 1, url: str = ADDRESS, layer_id: str = ""
) -> LayerConnection:
    return LayerConnection(
        layer_id=layer_id or str(uuid4()),
        deleted=False,
        connection=_record(version, url=url),
        resource=resource,  # type: ignore[arg-type]
        state="ok",
    )


async def test_map_request_memo_keyed_by_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    real = resolve

    def counting(*args: object, **kwargs: object) -> object:
        calls.append(args)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cache_module, "resolve", counting)
    description = _described(ADDRESS, WMS_CAPS)
    layer = _layer(WmsResource(layers=["nw_dop_rgb"]))
    plain = map_request_for(layer, description)
    assert plain is not None
    assert map_request_for(layer, description) is plain
    assert len(calls) == 1

    night = map_request_for(layer, description, style="night")
    assert night is not None
    assert "STYLES=night" in night.template
    assert night.legend_urls == ["https://geo.example.org/legend/night.png"]
    assert map_request_for(layer, description) is plain
    assert len(calls) == 2

    newer = replace(layer, connection=_record(2))
    assert map_request_for(newer, description) is not None
    assert len(calls) == 3


async def test_map_request_memo_keeps_no_description_alive() -> None:
    description = _described(ADDRESS, WMS_CAPS)
    layer = _layer(WmsResource(layers=["nw_dop_rgb"]))
    assert map_request_for(layer, description) is not None
    held = weakref.ref(description)
    del description
    gc.collect()
    assert held() is None


async def test_map_request_memo_follows_a_new_description() -> None:
    description = _described(ADDRESS, WMS_CAPS)
    layer = _layer(WmsResource(layers=["nw_dop_cir"]))
    assert map_request_for(layer, description) is not None
    # The service stopped offering the layer: a fetch at the same version.
    without = description.model_copy(
        update={"layers": [x for x in description.layers if x.name != "nw_dop_cir"]}
    )
    assert map_request_for(layer, without) is None


async def test_map_request_on_subdomain_template() -> None:
    template = "https://{s}.tile.example.org/{z}/{x}/{y}.png"
    description = ServiceDescription(
        kind="xyz",
        address=template,
        title="Tiles",
        multiple=False,
        mode="live",
        direct=True,
    )
    request = map_request_for(
        _layer(EmptyResource(), url=template), description, style=""
    )
    assert request is not None
    assert request.template.startswith("https://a.tile.example.org/")


def test_styled_resource() -> None:
    wms = WmsResource(layers=["a"])
    assert styled_resource(wms, "") is wms
    assert styled_resource(wms, "night") == WmsResource(layers=["a"], styles=["night"])
    wmts = WmtsResource(layer="a")
    assert styled_resource(wmts, "night") == WmtsResource(layer="a", style="night")
    with pytest.raises(ValueError):
        styled_resource(WmsResource(layers=["a", "b"]), "night")
    with pytest.raises(ValueError):
        styled_resource(WfsResource(type_name="a"), "night")
    with pytest.raises(ValueError):
        styled_resource(EmptyResource(), "night")
