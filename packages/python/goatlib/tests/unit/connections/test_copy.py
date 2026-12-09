"""WFS copies: GetFeature pages downloaded with our own client, read from
local files with DuckDB (JSON, simple GML) or pyogrio (application-schema
GML). No reader is ever handed a URL."""

import base64
import json
import logging
import os
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pyogrio
import pytest
from goatlib.connections import copy
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.copy import (
    CRS84,
    WFS_MAX_FEATURES,
    CopyCapped,
    CopyTooLarge,
    GmlPage,
    copy_wfs_layer,
    download_gml_pages,
    download_json_pages,
    read_gml_pages,
    read_gml_pages_pyogrio,
    read_json_pages,
    scan_gml_page,
    srs_name_for,
)
from goatlib.connections.fetch import DOCUMENT_LIMITS, UpstreamClient, UpstreamError
from goatlib.connections.model import (
    FetchedDocument,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.resources import WfsResource
from goatlib.connections.wfs import WfsAdapter
from goatlib.io.ingest import convert_any

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"
GML_FIXTURES = FIXTURES / "gml"

ADDRESS = (
    "https://geo.example.org/geobasis/wfs_alkis?SERVICE=WFS&REQUEST=GetCapabilities"
)
V11_ADDRESS = "https://geo.example.org/wfs"
HOST = "geo.example.org"
NONE = UpstreamAuth("none", HOST)
FLURSTUECK = WfsResource(type_name="ave:Flurstueck")
GEBAEUDE = WfsResource(type_name="ave:GebaeudeBauwerk")
BAEUME = WfsResource(type_name="app:baeume")
# The WGS84 bounds wfs-2.0.0.xml gives ave:Flurstueck.
BBOX = (5.8, 50.3, 9.5, 52.6)
GML_32 = "application/gml+xml; version=3.2"


def parse(name: str, address: str = ADDRESS) -> ServiceDescription:
    url = capabilities_request_url(address, "wfs")
    body = (FIXTURES / name).read_bytes()
    return WfsAdapter().parse(
        address, {url: FetchedDocument(url=url, status=200, body=body)}
    )


def v20(**update: Any) -> ServiceDescription:
    return parse("wfs-2.0.0.xml").model_copy(update=update)


def gml_only(**update: Any) -> ServiceDescription:
    return v20(json_format=None, output_formats=[GML_32], **update)


def v11(**update: Any) -> ServiceDescription:
    return parse("wfs-1.1.0.xml", V11_ADDRESS).model_copy(update=update)


def with_layer(
    description: ServiceDescription, name: str, **update: Any
) -> ServiceDescription:
    layers = [
        layer.model_copy(update=update) if layer.name == name else layer
        for layer in description.layers
    ]
    return description.model_copy(update={"layers": layers})


# Where a feature lies as the answer writes it.
Position = Callable[[int], tuple[float, float]]


def lon_lat(i: int) -> tuple[float, float]:
    """Inside ave:Flurstueck's bounds, longitude first."""
    return (7.0 + i * 1e-6, 51.0 + i * 1e-6)


def lat_lon(i: int) -> tuple[float, float]:
    x, y = lon_lat(i)
    return (y, x)


def query(request: httpx.Request) -> dict[str, str]:
    return {name.upper(): value for name, value in request.url.params.multi_items()}


def exception_report(text: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" version="2.0.0">'
        f'<ows:Exception exceptionCode="InvalidParameterValue"><ows:ExceptionText>{text}'
        "</ows:ExceptionText></ows:Exception></ows:ExceptionReport>"
    ).encode()


def json_body(
    type_name: str,
    ids: range,
    position: Position,
    *,
    number_matched: int | None = None,
    with_ids: bool = True,
) -> bytes:
    features = []
    for i in ids:
        feature: dict[str, Any] = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": list(position(i))},
            "properties": {"nr": i, "name": f"feature {i}"},
        }
        if with_ids:
            feature["id"] = f"{type_name.split(':')[-1]}.{i}"
        features.append(feature)
    page: dict[str, Any] = {"type": "FeatureCollection", "features": features}
    if number_matched is not None:
        page["numberMatched"] = number_matched
    return json.dumps(page).encode()


def gml_body(
    type_name: str,
    ids: range,
    position: Position,
    *,
    srs: str,
    version: str = "2.0",
    number_matched: int | None = None,
    with_ids: bool = True,
    geometry: bool = True,
) -> bytes:
    prefix, _, local = type_name.partition(":")
    if version == "2.0":
        wfs, gml, member = "http://www.opengis.net/wfs/2.0", "3.2", "wfs:member"
        counts = f' numberReturned="{len(ids)}"'
        if number_matched is not None:
            counts += f' numberMatched="{number_matched}"'
    else:
        wfs, gml, member = "http://www.opengis.net/wfs", "", "gml:featureMember"
        counts = f' numberOfFeatures="{len(ids)}"'
    gml_ns = "http://www.opengis.net/gml" + (f"/{gml}" if gml else "")
    members = []
    for i in ids:
        x, y = position(i)
        identity = f' gml:id="{local}.{i}"' if with_ids else ""
        shape = (
            f'<{prefix}:geom><gml:Point srsName="{srs}"><gml:pos>{x} {y}</gml:pos>'
            f"</gml:Point></{prefix}:geom>"
            if geometry
            else ""
        )
        members.append(
            f"<{member}><{type_name}{identity}><{prefix}:nr>{i}</{prefix}:nr>"
            f"{shape}</{type_name}></{member}>"
        )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><wfs:FeatureCollection{counts}'
        f' xmlns:wfs="{wfs}" xmlns:gml="{gml_ns}"'
        f' xmlns:{prefix}="http://example.org/{prefix}">{"".join(members)}'
        "</wfs:FeatureCollection>"
    ).encode()


class FakeWfs:
    """A WFS on a MockTransport: answers GetFeature from ``total`` features,
    every request recorded. ``cap`` is the most one answer holds whatever
    COUNT says; ``ignore_start`` answers every page from the first feature;
    ``matched`` puts numberMatched into every page (the total, or the number
    given); ``refused`` output
    formats answer an exception report; ``answers`` replace the answer to
    the request with that number (1 is the first); ``empty`` is the body
    of a GML page past the last feature."""

    def __init__(
        self,
        total: int,
        *,
        cap: int | None = None,
        ignore_start: bool = False,
        matched: bool | int = False,
        position: Position = lon_lat,
        srs: str = "urn:ogc:def:crs:EPSG::4326",
        gml_version: str = "2.0",
        refused: tuple[str, ...] = (),
        answers: dict[int, httpx.Response] | None = None,
        empty: bytes | None = None,
        with_ids: bool = True,
    ) -> None:
        self.total = total
        self.cap = cap
        self.ignore_start = ignore_start
        self.matched = matched
        self.position = position
        self.srs = srs
        self.gml_version = gml_version
        self.refused = refused
        self.answers = answers or {}
        self.empty = empty
        self.with_ids = with_ids
        self.requests: list[httpx.Request] = []

    def queries(self) -> list[dict[str, str]]:
        return [query(request) for request in self.requests]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(len(self.requests))
        if answer is not None:
            return answer
        q = query(request)
        assert q["REQUEST"] == "GetFeature"
        output_format = q.get("OUTPUTFORMAT")
        if output_format in self.refused:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/xml"},
                content=exception_report(f"Unknown output format {output_format}"),
            )
        start = 0 if self.ignore_start else int(q.get("STARTINDEX", "0"))
        count = int(q.get("COUNT") or q.get("MAXFEATURES") or self.total)
        if self.cap is not None:
            count = min(count, self.cap)
        ids = range(start, min(start + count, self.total))
        type_name = q.get("TYPENAMES") or q["TYPENAME"]
        if isinstance(self.matched, bool):
            matched = self.total if self.matched else None
        else:
            matched = self.matched
        if output_format and "json" in output_format.lower():
            body = json_body(
                type_name,
                ids,
                self.position,
                number_matched=matched,
                with_ids=self.with_ids,
            )
            return httpx.Response(
                200, headers={"Content-Type": "application/json"}, content=body
            )
        if not ids and self.empty is not None:
            body = self.empty
        else:
            body = gml_body(
                type_name,
                ids,
                self.position,
                srs=self.srs,
                version=self.gml_version,
                number_matched=matched,
                with_ids=self.with_ids,
            )
        return httpx.Response(200, headers={"Content-Type": GML_32}, content=body)


def client_for(
    upstream: Callable[[httpx.Request], httpx.Response],
) -> UpstreamClient:
    return UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )


async def copy_with(
    service: FakeWfs,
    description: ServiceDescription,
    work_dir: Path,
    *,
    resource: WfsResource = FLURSTUECK,
    auth: UpstreamAuth = NONE,
) -> copy.CopyResult:
    work_dir.mkdir(parents=True, exist_ok=True)
    client = client_for(service)
    try:
        return await copy_wfs_layer(client, description, resource, auth, work_dir)
    finally:
        await client.aclose()


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    return con


def rows(path: Path) -> int:
    with connect() as con:
        result = con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)])
        return int(result.fetchone()[0])  # type: ignore[index]


def extent(path: Path) -> tuple[float, float, float, float]:
    """West, south, east, north of the parquet's geometry column (GEOMETRY
    after convert_any, WKT before)."""
    with connect() as con:
        kind = con.execute(
            "SELECT column_type FROM (DESCRIBE SELECT * FROM read_parquet(?)) "
            "WHERE column_name = 'geometry'",
            [str(path)],
        ).fetchone()
        assert kind is not None, "no geometry column"
        geometry = "ST_GeomFromText(geometry)" if kind[0] == "VARCHAR" else "geometry"
        box = con.execute(
            f"SELECT min(ST_XMin({geometry})), min(ST_YMin({geometry})), "
            f"max(ST_XMax({geometry})), max(ST_YMax({geometry})) "
            "FROM read_parquet(?)",
            [str(path)],
        ).fetchone()
    assert box is not None and None not in box
    return box  # type: ignore[return-value]


def within(
    box: tuple[float, float, float, float],
    x: tuple[float, float],
    y: tuple[float, float],
) -> bool:
    west, south, east, north = box
    return x[0] <= west <= east <= x[1] and y[0] <= south <= north <= y[1]


class RecordingConnection:
    """A DuckDB connection whose statements are recorded."""

    def __init__(self, con: duckdb.DuckDBPyConnection, log: list[str]) -> None:
        self._con = con
        self._log = log

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        self._log.append(sql)
        return self._con.execute(sql, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every SQL statement the copy's DuckDB connections execute."""
    log: list[str] = []
    real = copy._connect
    monkeypatch.setattr(copy, "_connect", lambda: RecordingConnection(real(), log))
    return log


@pytest.fixture
def no_duckdb(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise AssertionError("DuckDB was opened")

    monkeypatch.setattr(copy, "_connect", refuse)


@pytest.fixture
def read_arrow_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every pyogrio.read_arrow call: its path, its options and what the
    path's directory held at that moment."""
    calls: list[dict[str, Any]] = []
    real = pyogrio.read_arrow

    def recording(path: Any, **kwargs: Any) -> Any:
        calls.append(
            {
                "path": path,
                "kwargs": kwargs,
                "listing": sorted(os.listdir(os.path.dirname(str(path)))),
            }
        )
        return real(path, **kwargs)

    monkeypatch.setattr(pyogrio, "read_arrow", recording)
    return calls


def aaa_page(directory: Path, body: bytes | None = None) -> Path:
    directory.mkdir(parents=True)
    page = directory / "adv_AX_Bahnstrecke.gml"
    page.write_bytes(body or (GML_FIXTURES / "aaa-bahnstrecke.gml").read_bytes())
    return page


def parquet_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.parquet"))


# JSON


async def test_json_path_pages(tmp_path: Path) -> None:
    service = FakeWfs(25_000, matched=True)
    result = await copy_with(service, v20(), tmp_path / "work")
    assert [(q["STARTINDEX"], q["COUNT"]) for q in service.queries()] == [
        ("0", "10000"),
        ("10000", "10000"),
        ("20000", "10000"),
    ]
    assert {q["SRSNAME"] for q in service.queries()} == {"EPSG:4326"}
    assert {q["OUTPUTFORMAT"] for q in service.queries()} == {"application/json"}
    assert result.route == "json"
    assert rows(result.parquet) == 25_000
    assert result.metadata.feature_count == 25_000
    assert result.metadata.geometry_type == "POINT"
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))


async def test_silent_cap_advances_by_received(tmp_path: Path) -> None:
    service = FakeWfs(2_500, cap=1_000)
    result = await copy_with(service, v20(), tmp_path / "work")
    assert [q["STARTINDEX"] for q in service.queries()] == ["0", "1000", "2000", "2500"]
    assert {q["COUNT"] for q in service.queries()} == {"10000"}
    assert rows(result.parquet) == 2_500


async def test_paging_stops_at_number_matched(tmp_path: Path) -> None:
    service = FakeWfs(1_500, cap=1_000, matched=True)
    result = await copy_with(service, v20(), tmp_path / "work")
    assert [q["STARTINDEX"] for q in service.queries()] == ["0", "1000"]
    assert rows(result.parquet) == 1_500


async def test_json_11_maxfeatures(tmp_path: Path) -> None:
    description = v11(
        json_format="application/json",
        output_formats=["text/xml; subtype=gml/3.1.1", "application/json"],
    )
    service = FakeWfs(
        3, position=lambda i: (390_000.0 + i, 5_820_000.0), srs="EPSG:25833"
    )
    result = await copy_with(service, description, tmp_path / "work", resource=BAEUME)
    (q,) = service.queries()
    assert q["MAXFEATURES"] == "500001"
    assert q["TYPENAME"] == "app:baeume"
    assert "STARTINDEX" not in q and "COUNT" not in q
    assert q["SRSNAME"] == "EPSG:25833"
    assert result.route == "json"
    # EPSG:25833 reprojected: Berlin.
    assert within(extent(result.parquet), (13.0, 13.6), (52.4, 52.7))


async def test_feature_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert WFS_MAX_FEATURES == 500_000
    monkeypatch.setattr(copy, "WFS_MAX_FEATURES", 10)
    service = FakeWfs(25, cap=8)
    with pytest.raises(CopyTooLarge, match="exceeds the maximum limit of 10"):
        await copy_with(service, v20(), tmp_path / "work")
    assert parquet_files(tmp_path) == []

    unpaged = FakeWfs(25)
    with pytest.raises(CopyTooLarge, match="exceeds the maximum limit of 10"):
        await copy_with(unpaged, v20(paging=False), tmp_path / "unpaged")
    assert unpaged.queries()[0]["COUNT"] == "11"


@pytest.mark.parametrize("refusal", [CopyCapped, CopyTooLarge])
async def test_a_redacted_refusal_keeps_its_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: type[ValueError]
) -> None:
    """A refresh tells a cap or size refusal from other refusals by its
    class, also when the copy redacts its message."""
    auth = UpstreamAuth("basic", HOST, "user", "pa55word")

    async def refuse(*args: object) -> None:
        raise refusal("Stopped at https://geo.example.org/?password=pa55word")

    monkeypatch.setattr(copy, "_copy", refuse)
    with pytest.raises(refusal) as raised:
        await copy_with(FakeWfs(1), v20(), tmp_path / "work", auth=auth)
    assert "pa55word" not in str(raised.value)


@pytest.mark.parametrize("description", [v20(), gml_only()], ids=["json", "gml"])
async def test_an_empty_first_page_is_copy_empty(
    tmp_path: Path, description: ServiceDescription
) -> None:
    """A feature type without features refuses the copy with its own class,
    so a refresh can hold it as zero rows instead of failing; the message
    stays the one an import shows."""
    with pytest.raises(copy.CopyEmpty, match="returned no features for ave:Flurstueck"):
        await copy_with(FakeWfs(0), description, tmp_path / "work")


async def test_a_redacted_empty_copy_keeps_its_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = UpstreamAuth("basic", HOST, "user", "pa55word")

    async def refuse(*args: object) -> None:
        raise copy.CopyEmpty(
            "No features at https://geo.example.org/?password=pa55word"
        )

    monkeypatch.setattr(copy, "_copy", refuse)
    with pytest.raises(copy.CopyEmpty) as raised:
        await copy_with(FakeWfs(1), v20(), tmp_path / "work", auth=auth)
    assert "pa55word" not in str(raised.value)


async def test_download_uses_sign_in(tmp_path: Path) -> None:
    auth = UpstreamAuth("basic", HOST, "user", "pa55word")
    service = FakeWfs(1_500, cap=1_000)
    await copy_with(service, v20(), tmp_path / "work", auth=auth)
    assert len(service.requests) == 3
    assert all(
        request.headers.get("Authorization", "").startswith("Basic ")
        for request in service.requests
    )


@pytest.mark.parametrize(
    "spelling",
    [
        "urn:ogc:def:crs:OGC:1.3:CRS84",
        "CRS:84",
        "OGC:CRS84",
        "http://www.opengis.net/def/crs/OGC/1.3/CRS84",
    ],
)
def test_srs_name_for_crs84(spelling: str) -> None:
    listed = ServiceLayer(
        name="a", title="a", crs=["EPSG:25832", spelling, "EPSG:4326"]
    )
    assert srs_name_for(listed) == CRS84
    default = ServiceLayer(name="a", title="a", default_crs=spelling, crs=[spelling])
    assert srs_name_for(default) == CRS84


def test_srs_name_for_order() -> None:
    layer = ServiceLayer(
        name="a",
        title="a",
        default_crs="urn:ogc:def:crs:EPSG::25832",
        crs=["EPSG:25832", "EPSG:4326"],
    )
    assert srs_name_for(layer) == "EPSG:4326"
    only = layer.model_copy(update={"crs": ["EPSG:25832"]})
    assert srs_name_for(only) == "urn:ogc:def:crs:EPSG::25832"


async def test_json_requests_crs84_when_listed(tmp_path: Path) -> None:
    description = with_layer(
        v20(), "ave:Flurstueck", crs=["EPSG:25832", CRS84, "EPSG:4326"]
    )
    service = FakeWfs(3)
    result = await copy_with(service, description, tmp_path / "crs84")
    assert service.queries()[0]["SRSNAME"] == CRS84
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))

    plain = FakeWfs(3)
    await copy_with(plain, v20(), tmp_path / "epsg")
    assert plain.queries()[0]["SRSNAME"] == "EPSG:4326"


async def test_json_lat_lon_swapped(tmp_path: Path) -> None:
    swapped = FakeWfs(5, position=lat_lon)
    result = await copy_with(swapped, v20(), tmp_path / "swapped")
    assert within(extent(result.parquet), (5.8, 9.5), (50.3, 52.6))

    plain = FakeWfs(5)
    result = await copy_with(plain, v20(), tmp_path / "plain")
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))


async def test_count_default_clamps_page_size(tmp_path: Path) -> None:
    service = FakeWfs(2_500)
    result = await copy_with(service, parse("wfs-2.0.0-capped.xml"), tmp_path / "w")
    assert {q["COUNT"] for q in service.queries()} == {"1000"}
    assert [q["STARTINDEX"] for q in service.queries()] == ["0", "1000", "2000", "2500"]
    assert rows(result.parquet) == 2_500


async def test_no_paging_constraint_single_request(tmp_path: Path) -> None:
    service = FakeWfs(1_200)
    result = await copy_with(service, v20(paging=False), tmp_path / "work")
    (q,) = service.queries()
    assert q["COUNT"] == "500001" and "STARTINDEX" not in q
    assert rows(result.parquet) == 1_200


@pytest.mark.parametrize(
    ("cap", "asked"), [(600_000, "500001"), (500_000, "500000"), (2_000, "2000")]
)
async def test_unpaged_count_within_cap(tmp_path: Path, cap: int, asked: str) -> None:
    service = FakeWfs(1_200)
    result = await copy_with(
        service, v20(paging=False, count_default=cap), tmp_path / "work"
    )
    (q,) = service.queries()
    assert q["COUNT"] == asked
    assert rows(result.parquet) == 1_200


async def test_repeated_first_feature_stops(tmp_path: Path) -> None:
    service = FakeWfs(5_000, cap=1_000, ignore_start=True)
    with pytest.raises(CopyCapped, match="at most 1,000 features per request"):
        await copy_with(service, v20(), tmp_path / "work")
    assert len(service.requests) == 2
    assert parquet_files(tmp_path) == []


async def test_truncated_at_server_cap_refused(tmp_path: Path) -> None:
    description = parse("wfs-1.1.0-capped.xml", V11_ADDRESS)
    service = FakeWfs(
        800,
        cap=500,
        position=lambda i: (390_000.0 + i, 5_820_000.0),
        srs="EPSG:25833",
        gml_version="1.1",
    )
    with pytest.raises(CopyCapped, match="at most 500 features per request"):
        await copy_with(service, description, tmp_path / "work", resource=BAEUME)
    (q,) = service.queries()
    # Never more than the advertised cap: strict servers refuse that.
    assert q["MAXFEATURES"] == "500"
    assert parquet_files(tmp_path) == []


async def test_exception_on_later_page_refused(tmp_path: Path, no_duckdb: None) -> None:
    auth = UpstreamAuth("api_key", HOST, key="K1")
    refusal = httpx.Response(
        200,
        headers={"Content-Type": "text/xml"},
        content=exception_report("Too many requests for apikey=K1, try later"),
    )
    service = FakeWfs(3_000, cap=1_000, answers={2: refusal})
    with pytest.raises(ServiceRefused) as caught:
        await copy_with(service, v20(), tmp_path / "work", auth=auth)
    assert caught.value.reason == "unrecognised"
    assert caught.value.detail is not None
    assert "Too many requests" in caught.value.detail
    assert "K1" not in caught.value.detail and "K1" not in str(caught.value)
    assert len(service.requests) == 2
    assert parquet_files(tmp_path) == []


async def test_json_exception_tries_next_json_name(tmp_path: Path) -> None:
    description = v20(output_formats=[GML_32, "application/json", "GEOJSON"])
    service = FakeWfs(3, matched=True, refused=("application/json",))
    result = await copy_with(service, description, tmp_path / "work")
    assert [q["OUTPUTFORMAT"] for q in service.queries()] == [
        "application/json",
        "GEOJSON",
    ]
    assert result.route == "json"
    assert rows(result.parquet) == 3


async def test_json_exception_falls_to_gml(tmp_path: Path) -> None:
    service = FakeWfs(3, matched=True, refused=("application/json",))
    result = await copy_with(service, v20(), tmp_path / "work")
    queries = service.queries()
    assert queries[0]["OUTPUTFORMAT"] == "application/json"
    assert [q.get("OUTPUTFORMAT") for q in queries[1:]] == [None]
    assert result.route == "gml"
    assert rows(result.parquet) == 3


async def test_srsname_falls_back_to_default_crs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    # EPSG:25832 eastings and northings around Bonn.
    service = FakeWfs(3, position=lambda i: (365_000.0 + i, 5_621_000.0))
    result = await copy_with(service, v20(), tmp_path / "work", resource=GEBAEUDE)
    assert service.queries()[0]["SRSNAME"] == "urn:ogc:def:crs:EPSG::25832"
    assert within(extent(result.parquet), (6.9, 7.3), (50.6, 50.8))
    assert "axis_check" not in caplog.text


@pytest.mark.parametrize("kind", ["json", "gml"])
def test_axis_validity_before_bbox(tmp_path: Path, kind: str) -> None:
    def read(position: Position, name: str) -> tuple[float, float, float, float]:
        directory = tmp_path / name
        directory.mkdir()
        out = tmp_path / f"{name}.parquet"
        if kind == "json":
            page = directory / "page-1.json"
            page.write_bytes(json_body("ave:Flurstueck", range(1), position))
            assert (
                read_json_pages([page], out, wgs84_bbox=None, srs_name="EPSG:4326") == 1
            )
        else:
            page = directory / "ave_Flurstueck.gml"
            # The short code: GDAL keeps the axes as written.
            page.write_bytes(
                gml_body("ave:Flurstueck", range(1), position, srs="EPSG:4326")
            )
            assert (
                read_gml_pages([page], out, srs_name="EPSG:4326", wgs84_bbox=None) == 1
            )
        return extent(out)

    # y > 90 as written, valid swapped: flipped by validity alone.
    assert read(lambda i: (35.7, 139.7), "tokyo")[:2] == (139.7, 35.7)
    # Both readings valid and no bounds to decide by: untouched.
    assert read(lambda i: (10.0, 50.0), "both")[:2] == (10.0, 50.0)


async def test_copy_error_redacted(tmp_path: Path) -> None:
    auth = UpstreamAuth("api_key", HOST, key="s3cr3tK3y")
    service = FakeWfs(3, answers={1: httpx.Response(401, content=b"bad key s3cr3tK3y")})
    with pytest.raises(UpstreamError) as caught:
        await copy_with(service, v20(), tmp_path / "work", auth=auth)
    assert "s3cr3tK3y" in str(service.requests[0].url)
    assert "s3cr3tK3y" not in str(caught.value)
    assert caught.value.upstream_status == 401


async def test_copy_log_redacted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    auth = UpstreamAuth("api_key", HOST, key="s3cr3tK3y")
    service = FakeWfs(1_500, cap=1_000)
    result = await copy_with(service, v20(), tmp_path / "work", auth=auth)
    assert all("s3cr3tK3y" in str(request.url) for request in service.requests)
    assert result.route == "json"
    assert "wfs.copy route=json features=1500 type=ave:Flurstueck" in caplog.text
    assert "s3cr3tK3y" not in caplog.text
    assert "GetFeature" not in caplog.text


async def test_other_host_refused(tmp_path: Path) -> None:
    body = (
        (FIXTURES / "wfs-2.0.0.xml")
        .read_bytes()
        .replace(
            b"https://geo.example.org/geobasis/wfs_alkis?",
            b"https://other.example.com/wfs?",
        )
    )
    address = "https://geo.example.org/caps/wfs.xml"
    url = capabilities_request_url(address, "wfs")
    description = WfsAdapter().parse(
        address, {url: FetchedDocument(url=url, status=200, body=body)}
    )
    assert description.get_map_base == "https://other.example.com/wfs"
    service = FakeWfs(3)
    with pytest.raises(ValueError, match="another host"):
        await copy_with(service, description, tmp_path / "work")
    assert service.requests == []


async def test_connection_reset_retried_once(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    service = FakeWfs(3, matched=True)

    def reset_once(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadError("Connection reset by peer")
        return service(request)

    client = client_for(reset_once)
    work = tmp_path / "reset"
    work.mkdir()
    try:
        result = await copy_wfs_layer(client, v20(), FLURSTUECK, NONE, work)
    finally:
        await client.aclose()
    assert len(calls) == 2
    assert rows(result.parquet) == 3

    failures: list[httpx.Request] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        failures.append(request)
        raise httpx.ConnectError("Connection refused")

    client = client_for(refuse)
    work = tmp_path / "refused"
    work.mkdir()
    try:
        with pytest.raises(UpstreamError):
            await copy_wfs_layer(client, v20(), FLURSTUECK, NONE, work)
    finally:
        await client.aclose()
    assert len(failures) == 1


# GML


async def test_gml_pages_are_written_alone(tmp_path: Path) -> None:
    service = FakeWfs(3)
    client = client_for(service)
    work = tmp_path / "work"
    try:
        pages = await download_gml_pages(client, gml_only(), FLURSTUECK, NONE, work)
    finally:
        await client.aclose()
    assert pages == [work / "gml" / "page-1" / "ave_Flurstueck.gml"]
    assert sorted(os.listdir(work / "gml" / "page-1")) == ["ave_Flurstueck.gml"]
    assert "OUTPUTFORMAT" not in service.queries()[0]

    copied = FakeWfs(3)
    result = await copy_with(copied, gml_only(), tmp_path / "copy")
    assert result.route == "gml"
    assert rows(result.parquet) == 3
    assert not list((tmp_path / "copy").rglob("*.xsd"))
    assert {q["REQUEST"] for q in copied.queries()} == {"GetFeature"}
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))


async def test_gml_without_geometry_reads_with_pyogrio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    read_arrow_calls: list[dict[str, Any]],
) -> None:
    caplog.set_level(logging.INFO)
    seen: list[list[Path]] = []

    def no_geometry(pages: list[Path], out: Path, **kwargs: Any) -> None:
        seen.append(list(pages))
        return None

    monkeypatch.setattr(copy, "read_gml_pages", no_geometry)
    service = FakeWfs(3)
    work = tmp_path / "work"
    result = await copy_with(service, gml_only(paging=False), work)
    assert result.route == "gml_pyogrio"
    assert len(service.requests) == 1
    (pages,) = seen
    (call,) = read_arrow_calls
    read = Path(call["path"])
    assert read == work / "pyogrio" / "page-1" / "ave_Flurstueck.gml"
    assert os.stat(read).st_ino == os.stat(pages[0]).st_ino
    assert rows(result.parquet) == 3
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))
    assert "wfs.copy route=gml_pyogrio features=3 type=ave:Flurstueck" in caplog.text


def test_read_gml_pages_without_geometry(tmp_path: Path) -> None:
    directory = tmp_path / "gml" / "page-1"
    directory.mkdir(parents=True)
    page = directory / "ave_Flurstueck.gml"
    page.write_bytes(
        gml_body("ave:Flurstueck", range(2), lon_lat, srs="x", geometry=False)
    )
    out = tmp_path / "out.parquet"
    assert read_gml_pages([page], out, srs_name="EPSG:4326") is None
    assert not out.exists()
    # pyogrio finds none either: the rows are kept, as a table.
    assert read_gml_pages_pyogrio([page], out, tmp_path / "work") == 2
    with connect() as con:
        columns = [
            row[0]
            for row in con.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)", [str(out)]
            ).fetchall()
        ]
    assert "geometry" not in columns and "nr" in columns


def test_pyogrio_reads_application_schema_gml(tmp_path: Path) -> None:
    page = aaa_page(tmp_path / "gml" / "page-1")
    out = tmp_path / "copy" / "aaa.parquet"
    out.parent.mkdir()
    assert read_gml_pages_pyogrio([page], out, tmp_path / "work") == 2
    ((converted, metadata),) = convert_any(
        src_path=str(out), dest_dir=tmp_path / "converted", target_crs="EPSG:4326"
    )
    assert metadata.geometry_type == "LINESTRING"
    assert metadata.feature_count == 2
    # EPSG:25832 reprojected: Bavaria.
    assert within(extent(converted), (8.9, 13.9), (47.2, 50.6))


def test_pyogrio_never_fetches_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    class Recording(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.path)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Recording)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("GDAL_HTTP_TIMEOUT", "5")
    try:
        port = server.server_address[1]
        # GDAL fetches a schema named as a DescribeFeatureType request, the
        # form WFS answers use.
        schema = (
            f"http://127.0.0.1:{port}/wfs?SERVICE=WFS&amp;VERSION=2.0.0"
            "&amp;REQUEST=DescribeFeatureType&amp;TYPENAMES=AX_Bahnstrecke"
            "&amp;typename=AX_Bahnstrecke"
        ).encode()
        body = (
            (GML_FIXTURES / "aaa-bahnstrecke.gml")
            .read_bytes()
            .replace(b"http://schema.example.org/aaa.xsd", schema)
        )
        page = aaa_page(tmp_path / "gml" / "page-1", body)
        out = tmp_path / "pyogrio.parquet"
        assert read_gml_pages_pyogrio([page], out, tmp_path / "work") == 2
        assert extent(out)
        duck_out = tmp_path / "duckdb.parquet"
        assert read_gml_pages([page], duck_out, srs_name=None) == 2
    finally:
        server.shutdown()
        server.server_close()
    assert seen == []


def test_pyogrio_always_download_schema_no(
    tmp_path: Path, read_arrow_calls: list[dict[str, Any]]
) -> None:
    pages = [aaa_page(tmp_path / "gml" / f"page-{n}") for n in (1, 2)]
    out = tmp_path / "out.parquet"
    assert read_gml_pages_pyogrio(pages, out, tmp_path / "work") == 4
    assert len(read_arrow_calls) == 2
    for call in read_arrow_calls:
        assert call["kwargs"].get("DOWNLOAD_SCHEMA") == "NO"
        path = str(call["path"])
        assert Path(path).is_absolute() or Path(path).exists()
        assert "http" not in path.lower() and "WFS:" not in path


def test_pyogrio_reads_in_fresh_dirs(
    tmp_path: Path, read_arrow_calls: list[dict[str, Any]]
) -> None:
    page = aaa_page(tmp_path / "gml" / "page-1")
    # A guess file without geometry, as a first read by DuckDB's GDAL may
    # leave one; GDAL prefers it to its own guess.
    page.with_suffix(".gfs").write_text(
        "<GMLFeatureClassList><GMLFeatureClass><Name>AX_Bahnstrecke</Name>"
        "<ElementPath>AX_Bahnstrecke</ElementPath><GeometryType>100</GeometryType>"
        "<PropertyDefn><Name>bahnkategorie</Name><ElementPath>bahnkategorie"
        "</ElementPath><Type>Integer</Type></PropertyDefn></GMLFeatureClass>"
        "</GMLFeatureClassList>"
    )
    out = tmp_path / "out.parquet"
    work = tmp_path / "work"
    assert read_gml_pages_pyogrio([page], out, work) == 2
    (call,) = read_arrow_calls
    assert Path(call["path"]).parent == work / "pyogrio" / "page-1"
    assert call["listing"] == ["adv_AX_Bahnstrecke.gml"]
    # The geometry was read (and reprojected from EPSG:25832).
    assert within(extent(out), (8.9, 13.9), (47.2, 50.6))
    # A work directory is never reused.
    with pytest.raises(FileExistsError):
        read_gml_pages_pyogrio([page], tmp_path / "again.parquet", work)


async def test_copy_needs_an_empty_work_dir(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "left.txt").write_text("x")
    service = FakeWfs(3)
    client = client_for(service)
    try:
        with pytest.raises(ValueError, match="empty"):
            await copy_wfs_layer(client, v20(), FLURSTUECK, NONE, work)
    finally:
        await client.aclose()
    assert service.requests == []


@pytest.mark.parametrize(
    "fixture", ["empty-page-returned-0.gml", "empty-page-no-member.gml"]
)
async def test_empty_last_page_ends_paging(
    tmp_path: Path,
    fixture: str,
    statements: list[str],
    read_arrow_calls: list[dict[str, Any]],
) -> None:
    service = FakeWfs(1_964, cap=1_000, empty=(GML_FIXTURES / fixture).read_bytes())
    work = tmp_path / "work"
    result = await copy_with(service, gml_only(), work)
    assert [q["STARTINDEX"] for q in service.queries()] == ["0", "1000", "1964"]
    assert result.route == "gml"
    assert rows(result.parquet) == 1_964
    assert not (work / "gml" / "page-3").exists()
    assert statements and not any("page-3" in sql for sql in statements)
    assert not any("page-3" in str(call["path"]) for call in read_arrow_calls)


async def test_gml_pages_without_ids_are_not_a_repeat(tmp_path: Path) -> None:
    service = FakeWfs(2_500, cap=1_000, with_ids=False)
    result = await copy_with(service, gml_only(), tmp_path / "work")
    assert len(service.requests) == 4
    assert rows(result.parquet) == 2_500


async def test_gml_exception_report_refused(tmp_path: Path) -> None:
    auth = UpstreamAuth("api_key", HOST, key="K1")
    refusal = httpx.Response(
        200,
        headers={"Content-Type": "text/xml"},
        content=exception_report("Feature type unknown (apikey=K1)"),
    )
    service = FakeWfs(3, answers={1: refusal})
    with pytest.raises(ServiceRefused) as caught:
        await copy_with(service, gml_only(), tmp_path / "work", auth=auth)
    assert caught.value.reason == "unrecognised"
    assert caught.value.detail is not None
    assert "Feature type unknown" in caught.value.detail
    assert "K1" not in caught.value.detail
    assert len(service.requests) == 1


async def test_gml_lat_lon_swapped(tmp_path: Path) -> None:
    # The short code with latitude first: GDAL keeps the axes as written.
    swapped = FakeWfs(5, position=lat_lon, srs="EPSG:4326")
    result = await copy_with(swapped, gml_only(), tmp_path / "swapped")
    assert result.route == "gml"
    assert within(extent(result.parquet), (5.8, 9.5), (50.3, 52.6))

    # The URN with latitude first, as WFS 2.0 writes it: GDAL turns it.
    urn = FakeWfs(5, position=lat_lon, srs="urn:ogc:def:crs:EPSG::4326")
    result = await copy_with(urn, gml_only(), tmp_path / "urn")
    assert within(extent(result.parquet), (6.9, 7.1), (50.9, 51.1))


async def test_empty_layer_refused(tmp_path: Path) -> None:
    service = FakeWfs(0)
    with pytest.raises(ValueError, match="no features"):
        await copy_with(service, v20(), tmp_path / "work")


def _scan(tmp_path: Path, body: bytes) -> GmlPage:
    page = tmp_path / "page.gml"
    page.write_bytes(body)
    return scan_gml_page(page)


def test_scan_gml_page(tmp_path: Path) -> None:
    page = _scan(
        tmp_path,
        gml_body("ave:F", range(3), lon_lat, srs="EPSG:4326", number_matched=10),
    )
    assert (page.count, page.first_id, page.number_matched) == (3, "F.0", 10)
    unknown = _scan(
        tmp_path,
        gml_body("ave:F", range(2), lon_lat, srs="EPSG:4326").replace(
            b'numberReturned="2"', b'numberReturned="2" numberMatched="unknown"'
        ),
    )
    assert (unknown.count, unknown.number_matched) == (2, None)
    v11_page = _scan(
        tmp_path,
        gml_body("app:b", range(4), lon_lat, srs="EPSG:25833", version="1.1"),
    )
    assert (v11_page.count, v11_page.first_id) == (4, "b.0")
    counted = _scan(
        tmp_path,
        gml_body("ave:F", range(2), lon_lat, srs="EPSG:4326").replace(
            b' numberReturned="2"', b""
        ),
    )
    assert counted.count == 2
    members = _scan(
        tmp_path,
        b'<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" '
        b'xmlns:gml="http://www.opengis.net/gml" xmlns:a="http://example.org/a">'
        b'<gml:featureMembers><a:t fid="t.7"/><a:t fid="t.8"/></gml:featureMembers>'
        b"</wfs:FeatureCollection>",
    )
    assert (members.count, members.first_id) == (2, "t.7")
    for name in ("empty-page-returned-0.gml", "empty-page-no-member.gml"):
        empty = scan_gml_page(GML_FIXTURES / name)
        assert (empty.count, empty.first_id) == (0, None)
    aaa = scan_gml_page(GML_FIXTURES / "aaa-bahnstrecke.gml")
    assert (aaa.count, aaa.first_id, aaa.number_matched) == (
        2,
        "DEBYBDLMFV00006E",
        None,
    )


def test_scan_gml_page_refuses_other_documents(tmp_path: Path) -> None:
    with pytest.raises(ServiceRefused):
        _scan(tmp_path, b'{"type": "FeatureCollection"}')
    with pytest.raises(ServiceRefused):
        _scan(tmp_path, b"<html><body>Login</body></html>")
    with pytest.raises(ValueError):
        _scan(
            tmp_path,
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]>'
            b'<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0">&e;'
            b"</wfs:FeatureCollection>",
        )


async def test_no_url_reaches_duckdb(tmp_path: Path, statements: list[str]) -> None:
    await copy_with(FakeWfs(1_500, cap=1_000), v20(), tmp_path / "json")
    await copy_with(FakeWfs(5), gml_only(), tmp_path / "gml")
    page = aaa_page(tmp_path / "aaa" / "page-1")
    read_gml_pages_pyogrio([page], tmp_path / "aaa.parquet", tmp_path / "aaa-work")
    assert len(statements) > 5
    assert not [sql for sql in statements if "http" in sql.lower()]


async def test_download_json_pages_direct(tmp_path: Path) -> None:
    service = FakeWfs(1_500, cap=1_000)
    client = client_for(service)
    try:
        pages = await download_json_pages(client, v20(), FLURSTUECK, NONE, tmp_path)
    finally:
        await client.aclose()
    assert [page.name for page in pages] == ["page-1.json", "page-2.json"]
    assert all(page.exists() for page in pages)
    assert not (tmp_path / "json" / "page-3.json").exists()


# A local server: plain http with the sign-in to a host the administrator
# lists as private. Opt-in like the other WFS network tests.

requires_network = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_WFS") != "1",
    reason="network WFS test; set RUN_LIVE_WFS=1 to run",
)


@pytest.fixture
def local_wfs() -> Iterator[tuple[str, list[str]]]:
    """A WFS 2.0 on 127.0.0.1 that answers only with the right sign-in;
    yields its address and the requests it saw."""
    expected = "Basic " + base64.b64encode(b"user:pa55word").decode()
    seen: list[str] = []
    capabilities = (FIXTURES / "wfs-2.0.0.xml").read_bytes()

    class Service(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.path)
            if self.headers.get("Authorization") != expected:
                self._answer(401, "text/plain", b"sign in")
                return
            params = {
                key.upper(): value
                for key, value in httpx.URL(self.path).params.multi_items()
            }
            if params.get("REQUEST") == "GetCapabilities":
                self._answer(200, "text/xml", capabilities)
            else:
                start = int(params.get("STARTINDEX", "0"))
                ids = range(start, min(start + 2, 3))
                body = json_body("ave:Flurstueck", ids, lon_lat, number_matched=3)
                self._answer(200, "application/json", body)

        def _answer(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/wfs", seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.network
@requires_network
async def test_wfs_basic_auth_local_server(
    tmp_path: Path, local_wfs: tuple[str, list[str]]
) -> None:
    address, seen = local_wfs
    auth = UpstreamAuth("basic", "127.0.0.1", "user", "pa55word")
    client = UpstreamClient(private_hosts={"127.0.0.1"})
    try:
        url = capabilities_request_url(address, "wfs")
        answer = await client.get(
            url, auth=auth, limits=DOCUMENT_LIMITS, connection_id=None
        )
        description = WfsAdapter().parse(address, {url: answer.to_document(url)})
        result = await copy_wfs_layer(client, description, FLURSTUECK, auth, tmp_path)
    finally:
        await client.aclose()
    assert result.route == "json"
    assert rows(result.parquet) == 3
    assert len(seen) == 3


def test_no_system_gdal_imported() -> None:
    source = Path(copy.__file__).read_text()
    assert "osgeo" not in source


def test_work_files_stay_local() -> None:
    # The type name becomes a file name: nothing it holds leaves the page's
    # directory.
    assert copy._file_stem("adv:AX_Bahnstrecke") == "adv_AX_Bahnstrecke"
    assert "/" not in copy._file_stem("../../etc/passwd")
    assert len(copy._file_stem("a" * 600)) <= 120


# Fix round 1


VRT_NS = (
    ' xmlns:wfs="http://www.opengis.net/wfs/2.0"'
    ' xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:ave="http://example.org/ave"'
)


def vrt_member(i: int) -> str:
    return (
        f'<wfs:member><ave:Flurstueck gml:id="F.{i}"><ave:nr>{i}</ave:nr>'
        "</ave:Flurstueck></wfs:member>"
    )


def vrt_payload(source: Path) -> bytes:
    """A page that names one feature and carries an OGR VRT definition after
    its root, the VRT driver's marker in a leading comment."""
    return (
        '<?xml version="1.0"?><!-- <OGRVRTDataSource> -->'
        f'<wfs:FeatureCollection numberReturned="1"{VRT_NS}>{vrt_member(1)}'
        "</wfs:FeatureCollection>"
        '<OGRVRTDataSource><OGRVRTLayer name="ave_Flurstueck">'
        f"<SrcDataSource>{source}</SrcDataSource><SrcLayer>secret</SrcLayer>"
        "</OGRVRTLayer></OGRVRTDataSource>"
    ).encode()


async def test_vrt_payload_page_refused(tmp_path: Path) -> None:
    secret = tmp_path / "outside" / "secret.csv"
    secret.parent.mkdir()
    secret.write_text("secret_col\nTOPSECRET\n")
    # Page 1 has no geometry, so every page would go to pyogrio.
    clean = (
        f'<?xml version="1.0"?><wfs:FeatureCollection numberReturned="1"{VRT_NS}>'
        f"{vrt_member(0)}</wfs:FeatureCollection>"
    ).encode()
    pages = {"0": clean, "1": vrt_payload(secret)}
    empty = (GML_FIXTURES / "empty-page-returned-0.gml").read_bytes()

    def service(request: httpx.Request) -> httpx.Response:
        body = pages.get(query(request).get("STARTINDEX", ""), empty)
        return httpx.Response(200, headers={"Content-Type": GML_32}, content=body)

    work = tmp_path / "work"
    work.mkdir()
    client = client_for(service)
    try:
        with pytest.raises(ServiceRefused) as caught:
            await copy_wfs_layer(client, gml_only(), FLURSTUECK, NONE, work)
    finally:
        await client.aclose()
    assert caught.value.reason == "unrecognised"
    assert parquet_files(work) == []
    assert not any("TOPSECRET" in path.read_text() for path in work.rglob("*.gml"))


@pytest.mark.parametrize(
    "body",
    [
        # Content after the document element.
        f'<wfs:FeatureCollection numberReturned="1"{VRT_NS}>{vrt_member(1)}'
        "</wfs:FeatureCollection><OGRVRTDataSource/>",
        f'<wfs:FeatureCollection numberReturned="1"{VRT_NS}>{vrt_member(1)}'
        "</wfs:FeatureCollection><!-- after -->",
        # Anything but the declaration before it.
        f'<!-- <OGRVRTDataSource> --><wfs:FeatureCollection numberReturned="1"{VRT_NS}>'
        f"{vrt_member(1)}</wfs:FeatureCollection>",
        f'<?gdal x?><wfs:FeatureCollection numberReturned="1"{VRT_NS}>'
        f"{vrt_member(1)}</wfs:FeatureCollection>",
        # A driver's own document inside it, in GDAL's header bytes.
        f'<wfs:FeatureCollection numberReturned="1"{VRT_NS}><OGRVRTDataSource>'
        "<OGRVRTLayer/></OGRVRTDataSource></wfs:FeatureCollection>",
        f'<wfs:FeatureCollection numberReturned="1"{VRT_NS}><OGRWFSDataSource/>'
        "</wfs:FeatureCollection>",
        # Cut off after the count and the first feature.
        f'<wfs:FeatureCollection numberReturned="2"{VRT_NS}>{vrt_member(1)}<wfs:mem',
    ],
    ids=[
        "element-after",
        "comment-after",
        "comment-before",
        "pi-before",
        "vrt-inside",
        "wfs-inside",
        "truncated",
    ],
)
def test_scan_refuses_anything_but_one_feature_collection(
    tmp_path: Path, body: str
) -> None:
    with pytest.raises(ServiceRefused):
        _scan(tmp_path, ('<?xml version="1.0" encoding="UTF-8"?>\n' + body).encode())


def test_scan_reads_to_the_end(tmp_path: Path) -> None:
    # Comments inside the collection are part of it; the declaration and
    # whitespace around the root are allowed.
    body = (
        '\ufeff<?xml version="1.0"?>\n'
        f'<wfs:FeatureCollection numberReturned="2"{VRT_NS}><!-- inside -->'
        f"{vrt_member(1)}{vrt_member(2)}</wfs:FeatureCollection>\n"
    ).encode()
    assert _scan(tmp_path, body).count == 2


async def test_unpaged_below_number_matched_refused(tmp_path: Path) -> None:
    service = FakeWfs(800, cap=500, matched=True)
    with pytest.raises(CopyCapped, match="at most 500 features per request"):
        await copy_with(service, v20(paging=False), tmp_path / "work")
    assert len(service.requests) == 1
    assert parquet_files(tmp_path) == []


async def test_paged_shortfall_kept_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    service = FakeWfs(1_500, cap=1_000, matched=2_000)
    result = await copy_with(service, v20(), tmp_path / "work")
    assert [q["STARTINDEX"] for q in service.queries()] == ["0", "1000", "1500"]
    assert rows(result.parquet) == 1_500
    assert "wfs.copy shortfall received=1500 number_matched=2000" in caplog.text


def test_copy_connection_is_bounded() -> None:
    con = copy._connect()
    try:
        threads, limit = con.execute(
            "SELECT current_setting('threads'), current_setting('memory_limit')"
        ).fetchone()  # type: ignore[misc]
    finally:
        con.close()
    assert threads == 1
    assert limit.endswith("MiB") and float(limit.split()[0]) < 1024


def test_json_page_streamed_one_feature_per_line(tmp_path: Path) -> None:
    # Pretty-printed: newlines inside every feature.
    page = tmp_path / "page-1.json"
    data = json.loads(json_body("ave:Flurstueck", range(3), lon_lat))
    page.write_text(json.dumps(data, indent=2))
    lines = tmp_path / "page-1.ndjson"
    with lines.open("w") as sink:
        walked = copy._walk_json_page(page, sink)
    assert walked.count == 3
    records = lines.read_text().splitlines()
    assert [json.loads(line)["id"] for line in records] == [
        "Flurstueck.0",
        "Flurstueck.1",
        "Flurstueck.2",
    ]
    out = tmp_path / "out.parquet"
    assert read_json_pages([page], out, wgs84_bbox=BBOX, srs_name="EPSG:4326") == 3
    assert not lines.with_name("out.page-1.ndjson").exists()


@pytest.mark.parametrize(
    "body",
    [
        b"[]",
        b'{"features": [}',
        b'{"features": []} x',
        b'{"features": [], "features": []}',
    ],
)
def test_json_page_refused(tmp_path: Path, body: bytes) -> None:
    page = tmp_path / "page.json"
    page.write_bytes(body)
    with pytest.raises(ServiceRefused):
        copy._scan_json_page(page)


async def test_features_without_id_identified_whole(tmp_path: Path) -> None:
    # Every first feature has the same point, only the properties differ.
    service = FakeWfs(2_500, cap=1_000, with_ids=False, position=lambda i: (7.0, 51.0))
    result = await copy_with(service, v20(), tmp_path / "work")
    assert rows(result.parquet) == 2_500


def test_json_crs_member_wins(tmp_path: Path) -> None:
    page = tmp_path / "page-1.json"
    data = json.loads(
        json_body("ave:Flurstueck", range(2), lambda i: (365_000.0 + i, 5_621_000.0))
    )
    data["crs"] = {
        "type": "name",
        "properties": {"name": "urn:ogc:def:crs:EPSG::25832"},
    }
    page.write_text(json.dumps(data))
    out = tmp_path / "out.parquet"
    assert read_json_pages([page], out, wgs84_bbox=None, srs_name="EPSG:4326") == 2
    assert within(extent(out), (6.9, 7.3), (50.6, 50.8))

    other = tmp_path / "page-2.json"
    data["crs"] = {"type": "name", "properties": {"name": "EPSG:4326"}}
    other.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="different coordinate reference systems"):
        read_json_pages(
            [page, other], tmp_path / "mixed.parquet", wgs84_bbox=None, srs_name=None
        )


async def test_count_read_must_match_the_pages(tmp_path: Path) -> None:
    # The page claims three features and holds two.
    body = gml_body("ave:Flurstueck", range(2), lat_lon, srs="EPSG:4326").replace(
        b'numberReturned="2"', b'numberReturned="3"'
    )
    answer = httpx.Response(200, headers={"Content-Type": GML_32}, content=body)
    service = FakeWfs(3, answers={1: answer})
    with pytest.raises(ValueError, match="hold 3 features, but 2 were read"):
        await copy_with(service, gml_only(paging=False), tmp_path / "work")


def test_later_gml_page_without_geometry(tmp_path: Path) -> None:
    pages = []
    for number, geometry in ((1, True), (2, False)):
        directory = tmp_path / "gml" / f"page-{number}"
        directory.mkdir(parents=True)
        page = directory / "ave_Flurstueck.gml"
        page.write_bytes(
            gml_body(
                "ave:Flurstueck",
                range(number * 10, number * 10 + 2),
                lon_lat,
                srs="EPSG:4326",
                geometry=geometry,
            )
        )
        pages.append(page)
    out = tmp_path / "out.parquet"
    assert read_gml_pages(pages, out, srs_name="EPSG:4326") == 4
    with connect() as con:
        missing = con.execute(
            "SELECT count(*) FROM read_parquet(?) WHERE geometry IS NULL", [str(out)]
        ).fetchone()
    assert missing == (2,)
