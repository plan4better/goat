"""``project_create_layer``: rows checked and placed here, written as a typed
Parquet file, uploaded through the URL core signs and imported by processes
into the open project; nothing created when the rows do not fit."""

import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

import duckdb
import httpx
import pytest
from pydantic_ai.exceptions import ToolFailed

from assistant.context import parse_context
from assistant.login import StaticLogin
from assistant.tools import layers
from assistant.tools.http import upload_presigned
from assistant.tools.layers import CREATE_LAYER
from assistant.tools.runtime import InputInvalid, execute
from assistant.tools.testing import Recorder, fake_clients, tool_env

PROJECT = UUID(int=7)
KEY = "users/1/imports/uploads/goat-ai-layer.parquet"
UPLOAD_URL = f"https://s3.example.org/bucket/{KEY}?X-Amz-Signature=abc"
RESULT = {
    "layer_id": "5b1a0000-0000-0000-0000-000000000001",
    "layer_project_id": 42,
    "name": "Standorte",
    "type": "feature",
    "geometry_type": "point",
    "feature_count": 3,
}


def _hit(
    label: str, lon: float, lat: float, layer: str, match: str, **props: str
) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"label": label, "layer": layer, "match_type": match, **props},
    }


def _pelias(request: httpx.Request) -> httpx.Response:
    text = request.url.params["text"]
    features = {
        "Giselherstraße 33, 53179 Bonn": [
            _hit("Giselherstraße 33, Bonn", 7.1574123, 50.6611234, "address", "exact")
        ],
        "Giselherstraße, Bonn": [
            _hit("Giselherstraße, Bonn", 7.16, 50.66, "street", "fallback")
        ],
        # An address with a number found only as its postcode: not found.
        "Nirgendwo 1": [_hit("53111 Bonn", 7.1, 50.73, "postalcode", "fallback")],
        # Pelias, the number missing from its data: another one on a street of
        # that name in another town, still rated exact.
        "Am Wiesenring 25, Landsberg am Lech": [
            _hit("9 Am Wiesenring", 10.92, 48.05, "address", "exact", housenumber="9")
        ],
        # A Kita not in its data: another Kita, still rated exact.
        "Kinderkrippe Lechwichtel, Landsberg am Lech": [
            _hit(
                "Kinderkrippe Zwergenstadl",
                10.81,
                48.12,
                "venue",
                "exact",
                name="Kinderkrippe Zwergenstadl",
            )
        ],
        "Kinderhaus an der Römerauterrasse, Landsberg": [
            _hit(
                "Kinderhaus an der Römerauterrasse",
                10.854,
                48.048,
                "venue",
                "exact",
                name="Kinderhaus an der Römerauterrasse",
            )
        ],
    }.get(text, [])
    return httpx.Response(200, json={"features": features})


class Services:
    """Fakes of core, storage, processes and the geocoder, recording what they got."""

    def __init__(
        self,
        *,
        job: list[dict[str, Any]] | None = None,
        execute: httpx.Response | None = None,
        geocoder: bool = True,
        refused: dict[str, int] | None = None,
        geocoder_kind: str = "pelias",
    ) -> None:
        self.geocoder_kind = geocoder_kind
        self.core = Recorder(
            {
                ("POST", "/api/v2/datasets/request-upload"): {
                    "url": UPLOAD_URL,
                    "key": KEY,
                    "headers": {
                        "Content-Type": "application/octet-stream",
                        "Authorization": "not for storage",
                    },
                }
            }
        )
        self.storage = Recorder({("PUT", f"/bucket/{KEY}"): httpx.Response(200)})
        states = list(
            job
            or [
                {"jobID": "job-1", "status": "running"},
                {"jobID": "job-1", "status": "successful", "result": RESULT},
            ]
        )

        def status(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json=states.pop(0) if len(states) > 1 else states[0]
            )

        self.processes = Recorder(
            {
                ("POST", "/processes/layer_import/execution"): execute
                or httpx.Response(201, json={"jobID": "job-1", "status": "accepted"}),
                ("GET", "/jobs/job-1"): status,
                ("DELETE", "/jobs/job-1"): {"jobID": "job-1", "status": "dismissed"},
            }
        )

        def search(request: httpx.Request) -> httpx.Response:
            # A query the geocoder answers with an error status.
            status = (refused or {}).get(request.url.params["text"])
            if status is not None:
                return httpx.Response(status, json={"error": "refused"})
            return _pelias(request)

        self.geocoder = Recorder({("GET", "/v1/search"): search}) if geocoder else None

    def env(self, surface: str = "project.map", locale: str = "de") -> Any:
        return tool_env(
            fake_clients(
                core=self.core,
                processes=self.processes,
                storage=self.storage,
                geocoder=self.geocoder,
                geocoder_kind=self.geocoder_kind,
            ),
            login=StaticLogin("user-token"),
            page=parse_context(
                {
                    "surface": surface,
                    "project_id": str(PROJECT),
                    "viewport": {"center": [7.1, 50.7], "zoom": 12},
                }
            ),
            locale=locale,  # type: ignore[arg-type]
        )

    def uploaded(self) -> list[tuple[str, str]]:
        """The uploaded Parquet file's columns, (name, type)."""
        return [(row[0], row[1]) for row in self.query("DESCRIBE SELECT * FROM t")]

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.parquet"
            path.write_bytes(self.storage.requests[0].content)
            connection = duckdb.connect()
            try:
                connection.execute(f"CREATE VIEW t AS SELECT * FROM '{path}'")
                return connection.execute(sql).fetchall()
            finally:
                connection.close()


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(layers, "POLL_SECONDS", 0.0)


SITES = {
    "name": "Standorte",
    "geometry_type": "point",
    "fields": [
        {"name": "nutzung", "type": "text"},
        {"name": "grz", "type": "number"},
        {"name": "geschosse", "type": "integer"},
        {"name": "beschlossen", "type": "date"},
    ],
    "rows": [
        {
            "address": "Giselherstraße 33, 53179 Bonn",
            "values": {"nutzung": "MU1a", "grz": "0,6", "geschosse": 3},
        },
        {"address": "Nirgendwo 1", "values": {"nutzung": "x"}},
        {
            "position": [7.0966, 50.732],
            "values": {"nutzung": "Bahnhof", "beschlossen": "2023-05-04"},
        },
        {"address": "Giselherstraße, Bonn", "values": {"grz": 0.8}},
    ],
    "source": "[Bebauungsplan.pdf, p. 4]",
}


async def test_points_by_address_and_coordinates_become_a_typed_layer() -> None:
    services = Services()
    result = await execute(CREATE_LAYER, services.env(), SITES)

    assert result["status"] == "created"
    assert result["layers"] == [
        {
            "layer_project_id": 42,
            "name": "Standorte",
            "type": "feature",
            "geometry_type": "point",
        }
    ]
    assert result["rows"] == 3
    # Not found: left out and named; found only as a street: placed and named.
    assert result["not_found"] == ["Nirgendwo 1"]
    assert result["approximate"] == ["Giselherstraße, Bonn"]

    # The file holds the declared types, what the geocoder found, and WKT.
    assert services.uploaded() == [
        ("nutzung", "VARCHAR"),
        ("grz", "DOUBLE"),
        ("geschosse", "BIGINT"),
        ("beschlossen", "DATE"),
        ("geocoded_address", "VARCHAR"),
        ("geocoding_match", "VARCHAR"),
        ("geometry", "VARCHAR"),
    ]
    rows = services.query(
        "SELECT nutzung, grz, geschosse, CAST(beschlossen AS VARCHAR), "
        "geocoded_address, geocoding_match, geometry FROM t"
    )
    assert rows == [
        (
            "MU1a",
            0.6,
            3,
            None,
            "Giselherstraße 33, Bonn",
            "exact",
            "POINT (7.157412 50.661123)",
        ),
        ("Bahnhof", None, None, "2023-05-04", None, None, "POINT (7.0966 50.732)"),
        (
            None,
            0.8,
            None,
            None,
            "Giselherstraße, Bonn",
            "fallback",
            "POINT (7.16 50.66)",
        ),
    ]

    # Uploaded with core's headers alone, the user's token to core only.
    request_upload = services.core.requests[0]
    assert request_upload.headers["authorization"] == "Bearer user-token"
    body = services.core.bodies()[0]
    assert body["file_size"] == len(services.storage.requests[0].content)
    assert body["filename"].endswith(".parquet")
    put = services.storage.requests[0]
    assert put.method == "PUT" and str(put.url) == UPLOAD_URL
    assert put.headers["content-type"] == "application/octet-stream"
    assert "authorization" not in put.headers

    # Imported into the open project, described with its source.
    started = services.processes.bodies()[0]
    assert started == {
        "inputs": {
            "s3_key": KEY,
            "name": "Standorte",
            "description": "Von GOAT AI angelegt. Quelle: [Bebauungsplan.pdf, p. 4]",
            "project_id": str(PROJECT),
        }
    }
    assert (
        services.processes.requests[0].headers["authorization"] == "Bearer user-token"
    )


async def test_a_table_has_no_geometry_column() -> None:
    services = Services()
    await execute(
        CREATE_LAYER,
        services.env(locale="en"),
        {
            "name": "Lärmpegelbereiche",
            "fields": [
                {"name": "lpb", "type": "text"},
                {"name": "pegel", "type": "text"},
            ],
            "rows": [
                {"values": {"lpb": "I", "pegel": "bis 55"}},
                {"values": {"lpb": "II", "pegel": "56 bis 60"}},
            ],
        },
    )
    assert services.uploaded() == [("lpb", "VARCHAR"), ("pegel", "VARCHAR")]
    assert services.geocoder is not None and services.geocoder.requests == []
    assert (
        services.processes.bodies()[0]["inputs"]["description"] == "Created by GOAT AI."
    )


async def test_polygons_from_geojson_geometries() -> None:
    services = Services()
    ring = [[7.0, 50.0], [7.1, 50.0], [7.1, 50.1], [7.0, 50.0]]
    await execute(
        CREATE_LAYER,
        services.env(),
        {
            "name": "Flächen",
            "geometry_type": "polygon",
            "fields": [{"name": "art", "type": "text"}],
            "rows": [
                {"geometry": {"type": "Polygon", "coordinates": [ring]}},
                {
                    "geometry": {
                        "type": "MultiPolygon",
                        "coordinates": [[ring], [ring]],
                    },
                    "values": {"art": "MU"},
                },
            ],
        },
    )
    assert services.query("SELECT geometry FROM t") == [
        ("POLYGON ((7 50, 7.1 50, 7.1 50.1, 7 50))",),
        (
            "MULTIPOLYGON (((7 50, 7.1 50, 7.1 50.1, 7 50)), ((7 50, 7.1 50, 7.1 50.1, 7 50)))",
        ),
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"fields": [{"name": "geometry", "type": "text"}]}, "uses that name itself"),
        (
            {"fields": [{"name": "a", "type": "text"}, {"name": "A", "type": "text"}]},
            "declared twice",
        ),
        ({"fields": [{"name": "1a", "type": "text"}]}, "starting with a letter"),
        (
            {"rows": [{"position": [7, 50], "values": {"b": 1}}]},
            "not a declared field",
        ),
        (
            {
                "fields": [{"name": "n", "type": "integer"}],
                "rows": [{"position": [7, 50], "values": {"n": "drei"}}],
            },
            "Row 1, n: 'drei' is not a whole number",
        ),
        (
            {
                "fields": [{"name": "d", "type": "date"}],
                "rows": [{"position": [7, 50], "values": {"d": "4.5.2023"}}],
            },
            "not a date as YYYY-MM-DD",
        ),
        (
            {
                "fields": [{"name": "n", "type": "integer"}],
                "rows": [{"position": [7, 50], "values": {"n": 2**63}}],
            },
            "too large for an integer field",
        ),
        (
            {
                "fields": [{"name": "t", "type": "text"}],
                "rows": [{"position": [7, 50], "values": {"t": "a\x00b"}}],
            },
            "NUL character",
        ),
        ({"rows": [{"values": {}}]}, "exactly one of address"),
        ({"rows": [{"position": [7]}]}, r"a position is \[longitude, latitude\]"),
        ({"rows": [{"position": [700, 50]}]}, "no WGS84 longitude and latitude"),
        (
            {"geometry_type": None, "fields": [{"name": "a", "type": "text"}]},
            "a table has no geometry",
        ),
        (
            {"geometry_type": None, "fields": [], "rows": [{"values": {}}]},
            "at least one field",
        ),
        (
            {
                "geometry_type": "polygon",
                "rows": [
                    {
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[7, 50], [7.1, 50], [7.1, 50.1], [7, 50.1]]
                            ],
                        }
                    }
                ],
            },
            "ends where it starts",
        ),
        (
            {"geometry_type": "line", "rows": [{"address": "Bonn Hbf"}]},
            "a line needs a geometry",
        ),
        (
            {
                "geometry_type": "line",
                "rows": [{"geometry": {"type": "Point", "coordinates": [7, 50]}}],
            },
            "is a Point, not a line",
        ),
        (
            {"rows": [{"geometry": {"type": "Point", "coordinates": [700, 50]}}]},
            "no WGS84 longitude and latitude",
        ),
    ],
)
async def test_rows_that_do_not_fit_create_nothing(change: dict, message: str) -> None:
    services = Services()
    args = {
        "name": "Test",
        "geometry_type": "point",
        "fields": [],
        "rows": [{"address": "Bonn Hbf"}],
        **change,
    }
    with pytest.raises(InputInvalid, match=message) as caught:
        await execute(CREATE_LAYER, services.env(), args)
    assert caught.value.message.startswith("Nothing was created.")
    assert services.core.requests == services.storage.requests == []
    assert services.processes.requests == []


async def test_a_hit_that_is_not_what_was_asked_counts_as_not_found() -> None:
    """Live (Landsberg Pelias, 07.12.2026): Pelias rated another house number
    and another Kita exact. Such a row is left out and named, never placed."""
    services = Services()
    result = await execute(
        CREATE_LAYER,
        services.env(),
        {
            "name": "Kitas",
            "geometry_type": "point",
            "rows": [
                {"address": "Am Wiesenring 25, Landsberg am Lech"},
                {"address": "Kinderkrippe Lechwichtel, Landsberg am Lech"},
                {"address": "Kinderhaus an der Römerauterrasse, Landsberg"},
            ],
        },
    )
    assert result["not_found"] == [
        "Am Wiesenring 25, Landsberg am Lech",
        "Kinderkrippe Lechwichtel, Landsberg am Lech",
    ]
    assert services.query("SELECT geocoded_address FROM t") == [
        ("Kinderhaus an der Römerauterrasse",)
    ]


async def test_no_address_found_creates_nothing() -> None:
    services = Services()
    with pytest.raises(ToolFailed, match="None of the addresses was found"):
        await execute(
            CREATE_LAYER,
            services.env(),
            {
                "name": "x",
                "geometry_type": "point",
                "rows": [{"address": "Nirgendwo 1"}],
            },
        )
    assert services.core.requests == []


async def test_addresses_need_a_geocoder() -> None:
    services = Services(geocoder=False)
    with pytest.raises(ToolFailed, match="Address search is not set up"):
        await execute(
            CREATE_LAYER,
            services.env(),
            {"name": "x", "geometry_type": "point", "rows": [{"address": "Bonn Hbf"}]},
        )
    assert services.core.requests == []


@pytest.mark.parametrize("status", [400, 414, 422])
async def test_a_query_the_geocoder_refuses_is_an_address_not_found(
    status: int,
) -> None:
    services = Services(refused={"Hauptstraße 1; Hinterhaus": status})
    args = {
        **SITES,
        "rows": [*SITES["rows"], {"address": "Hauptstraße 1; Hinterhaus"}],
    }
    result = await execute(CREATE_LAYER, services.env(), args)
    assert (result["status"], result["rows"]) == ("created", 3)
    assert result["not_found"] == ["Nirgendwo 1", "Hauptstraße 1; Hinterhaus"]


@pytest.mark.parametrize("status", [500, 503, 401, 403, 404, 429])
async def test_a_geocoder_failing_on_one_query_creates_nothing(status: int) -> None:
    # A wrong key, a rate limit or an outage is no address not found.
    services = Services(refused={"Giselherstraße, Bonn": status})
    with pytest.raises(ToolFailed):
        await execute(CREATE_LAYER, services.env(), SITES)
    assert services.core.requests == services.storage.requests == []
    assert services.processes.requests == []


POINT = {
    "name": "x",
    "geometry_type": "point",
    "rows": [{"position": [7, 50]}],
}


async def test_rows_are_placed_by_address_only_through_pelias() -> None:
    # Mapbox's search results may be shown but not kept, and a layer keeps them.
    services = Services(geocoder_kind="mapbox")
    with pytest.raises(ToolFailed, match="needs a Pelias geocoder"):
        await execute(CREATE_LAYER, services.env(), SITES)
    assert services.geocoder is not None and services.geocoder.requests == []
    assert services.core.requests == services.storage.requests == []
    assert services.processes.requests == []
    # Rows by position and tables are made as with Pelias.
    result = await execute(CREATE_LAYER, services.env(), POINT)
    assert result["status"] == "created"
    assert services.geocoder.requests == []


async def test_a_viewer_is_told_and_a_failed_import_says_why() -> None:
    viewer = Services(execute=httpx.Response(403, json={"detail": "no write access"}))
    with pytest.raises(ToolFailed, match="did not accept the new layer"):
        await execute(CREATE_LAYER, viewer.env(), POINT)
    failed = Services(
        job=[{"jobID": "job-1", "status": "failed", "message": "Invalid geometry"}]
    )
    with pytest.raises(ToolFailed, match=r"import failed \(Invalid geometry\)"):
        await execute(CREATE_LAYER, failed.env(), POINT)


async def test_an_import_still_running_is_reported_not_repeated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(layers, "IMPORT_WAIT_SECONDS", 0.0)
    services = Services(job=[{"jobID": "job-1", "status": "running"}])
    result = await execute(CREATE_LAYER, services.env(), POINT)
    assert (result["status"], result["layers"]) == ("importing", [])
    assert "Do not create it again" in result["note"]
    assert ("DELETE", "/jobs/job-1") not in [
        (r.method, r.url.path) for r in services.processes.requests
    ]


async def test_a_created_layer_whose_details_cannot_be_read_is_not_a_failure() -> None:
    # The job succeeded without a result and its results cannot be read.
    services = Services(job=[{"jobID": "job-1", "status": "successful"}])
    result = await execute(CREATE_LAYER, services.env(), POINT)
    assert (result["status"], result["rows"]) == ("created", 1)


async def test_only_a_storage_url_from_core_is_uploaded_to() -> None:
    storage = Recorder()
    clients = fake_clients(storage=storage)
    for url in (
        "file:///etc/passwd",
        "https://user:pw@s3.example.org/x",
        "s3.example.org/x",
    ):
        with pytest.raises(ToolFailed, match="not set up"):
            await upload_presigned(clients, url, b"data")
    assert storage.requests == []
    with pytest.raises(ToolFailed, match="refused the upload"):
        await upload_presigned(clients, "https://s3.example.org/x", b"data")


def test_the_tool_is_on_the_map_only() -> None:
    assert CREATE_LAYER.surfaces == frozenset({"project.map"})
    assert (CREATE_LAYER.risk, CREATE_LAYER.scope) == ("write", "goat:write")


def test_a_place_written_another_way_is_still_what_was_asked() -> None:
    """"St." for "Sankt" and "ss" for "ß" name the same place; another
    name is still another place."""
    from assistant.tools.address import AddressHit
    from assistant.tools.layers import _not_what_was_asked

    def venue(name: str) -> AddressHit:
        return AddressHit.model_construct(kind="venue", name=name, housenumber=None)

    assert not _not_what_was_asked(
        "Kindergarten Sankt Martin", venue("Kindergarten St. Martin")
    )
    assert not _not_what_was_asked("Kita Lindenstraße", venue("Kita Lindenstrasse"))
    assert _not_what_was_asked(
        "Kinderkrippe Lechwichtel", venue("Kinderkrippe Sonnenschein")
    )
