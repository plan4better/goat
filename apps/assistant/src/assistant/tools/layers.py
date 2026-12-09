"""``project.create_layer``: a new layer in the open project from rows the
model gives, as the user asked: points by address or by coordinates a tool
returned, lines and polygons as GeoJSON geometries a tool returned, or a table
without geometry.

The rows take the way of a user's upload, so the layer is made by the code
that makes every uploaded one:

1. checked here (declared fields and their types, one position per row), and
   addresses geocoded here through Pelias alone (``tools.address.geocode``;
   Mapbox's results may be shown but not stored), never by the model: a
   row's position is a geocoder's hit or coordinates a tool returned, and a
   row whose address is not found is left out and named in the result;
2. written as a Parquet file with the declared column types by DuckDB, in
   memory and without any extension, the geometry as WKT text in a column
   named ``geometry``, which the import reads as WGS84;
3. put into storage through the URL core signs for an upload
   (``datasets/request-upload``, which checks the organization's storage):
   the one request of a tool that leaves GOAT's services, to a URL core gave
   and never the model (``http.upload_presigned``);
4. imported by processes' ``layer_import`` job into the open project, whose
   write access processes checks. One job makes the layer with its data, so
   a failure leaves no empty layer behind.
"""

import asyncio
import logging
import math
import re
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import anyio
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.exceptions import ToolFailed

from assistant.surfaces import Locale
from assistant.tools.address import AddressHit, geocode
from assistant.tools.http import (
    SIGN_IN_EXPIRED,
    ServiceError,
    service_failed,
    sign_in_expired,
    upload_presigned,
)
from assistant.tools.runtime import InputInvalid, ToolEnv, ToolSpec
from assistant.tools.workflows import AddedLayer, AddedLayers, open_project

logger = logging.getLogger(__name__)

MAX_ROWS = 200
MAX_FIELDS = 30
#: Addresses geocoded at once.
GEOCODE_CONCURRENCY = 5
#: The geocoder's answers that refuse the one query (a 400 for a query it
#: cannot parse, a 414 for one too long): that address is not found. Any
#: other error (a wrong key, a rate limit, an outage) fails the tool.
REFUSED_QUERY = frozenset({400, 414, 422})
#: How often the import is asked about, and how long it is waited for: one
#: still running after that is reported as running, and appears when it ends.
POLL_SECONDS = 2.0
IMPORT_WAIT_SECONDS = 120.0
#: Problems named at once when rows do not fit their fields.
MAX_PROBLEMS = 8

FieldType = Literal["text", "integer", "number", "boolean", "date"]
GeometryType = Literal["point", "line", "polygon"]
#: The Parquet column type each field type is written as.
COLUMN_TYPES: dict[str, str] = {
    "text": "VARCHAR",
    "integer": "BIGINT",
    "number": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
}
#: The column the import reads WKT from (``goatlib.io.converter``).
GEOMETRY_COLUMN = "geometry"
#: Columns added to a layer with rows placed by address: what the geocoder
#: found and how exactly.
ADDRESS_FIELD = "geocoded_address"
MATCH_FIELD = "geocoding_match"
#: Names a field cannot take: the geometry column and the other names the
#: import reads geometry from, and the columns the import or this tool add.
RESERVED = frozenset(
    {"geometry", "geom", "wkt", "wkt_geom", "the_geom", "id", "bbox"}
    | {ADDRESS_FIELD, MATCH_FIELD}
)
#: What the BIGINT column of an integer field holds.
_MIN_INTEGER, _MAX_INTEGER = -(2**63), 2**63 - 1
_FIELD_NAME = re.compile(r"[^\W\d]\w*")
_GEOJSON_TYPES: dict[str, frozenset[str]] = {
    "point": frozenset({"Point"}),
    "line": frozenset({"LineString", "MultiLineString"}),
    "polygon": frozenset({"Polygon", "MultiPolygon"}),
}
#: Hits that are not the address asked for (``tools.address``): a street is
#: placed and named as approximate ...
_EXACT_KINDS = frozenset({"address", "venue", "poi"})
_PARTIAL_MATCHES = frozenset({"fallback", "street"})
#: ... while an area (Pelias' and Mapbox' kinds) for an address with a number
#: in it, a house number or postcode, is no place for it: not found.
_AREA_KINDS = frozenset(
    {"postcode", "postalcode", "place", "locality", "localadmin", "neighborhood"}
    | {"neighbourhood", "district", "borough", "county", "region", "country"}
)
_DESCRIPTION = {
    "de": ("Von GOAT AI angelegt", "Quelle"),
    "en": ("Created by GOAT AI", "Source"),
}

VIEWER = (
    "The project did not accept the new layer: this account can only view it, or its "
    "sign-in no longer allows edits. Nothing was added. Do not tell the user to ask "
    "the owner for edit rights: they may be the owner."
)
NO_GEOCODER = (
    "Address search is not set up on this GOAT, so no row can be placed by its "
    "address: give coordinates a tool returned instead."
)
#: Mapbox's search results may be shown but not stored, and a layer stores them.
ADDRESS_NEEDS_PELIAS = (
    "Rows cannot be placed by their address on this GOAT (that needs a Pelias "
    "geocoder, GEOCODING_URL): tell the user so, and do not place them with "
    "coordinates from map_find_address instead. Rows with coordinates from a "
    "layer still work."
)
CREATED_NOTE = (
    "Created and added to the project. Tell the user which addresses were not "
    "found (left out) and which were placed only approximately (a street or a "
    "town, not the address). map_update's set_view with fit_layer_project_id shows it."
)
IMPORTING_NOTE = (
    "The import is still running: the layer appears in the project when it ends. "
    "Do not create it again."
)


class LayerField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=63,
        description="Letters, digits, _; starts with a letter.",
    )
    type: FieldType = Field(
        description="text, integer, number, boolean or date (YYYY-MM-DD).",
    )


class LayerRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, str | int | float | bool | None] = Field(
        default_factory=dict,
        description="By field name; a missing field stays empty.",
    )
    address: str | None = Field(
        default=None,
        min_length=2,
        max_length=200,
        description="Point: an address or place with its town.",
    )
    position: list[float] | None = Field(
        default=None,
        description="Point: [longitude, latitude] from a tool's result.",
    )
    geometry: dict[str, Any] | None = Field(
        default=None,
        description="Line or polygon: GeoJSON geometry from a tool's result.",
    )


class CreateLayerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100, description="The layer's name.")
    geometry_type: GeometryType | None = Field(
        default=None,
        description="Left out: a table.",
    )
    fields: list[LayerField] = Field(
        default_factory=list,
        max_length=MAX_FIELDS,
        description="Fields and types.",
    )
    rows: list[LayerRow] = Field(
        min_length=1,
        max_length=MAX_ROWS,
        description="Each placed by one of address, position, geometry.",
    )
    source: str | None = Field(
        default=None,
        max_length=300,
        description="The source as cited, e.g. '[Plan.pdf, p. 4]'; goes into the layer's description.",
    )


class CreatedLayer(AddedLayers):
    #: ``importing``: the import was still running when the wait ended.
    status: Literal["created", "importing"] = "created"
    #: Rows that went into the layer.
    rows: int = 0
    #: Addresses not found: their rows were left out.
    not_found: list[str] | None = None
    #: Addresses found only in part (a street or a town): placed there.
    approximate: list[str] | None = None
    note: str = CREATED_NOTE


# -- checking the rows ---------------------------------------------------------


def _value(kind: str, value: Any) -> Any:
    """``value`` as a field of ``kind`` stores it. Raises ``ValueError``."""
    if value is None:
        return None
    if kind == "text":
        text = str(value).lower() if isinstance(value, bool) else str(value)
        if "\x00" in text:
            raise ValueError("the text holds a NUL character")
        return text
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        raise ValueError(f"{value!r} is not true or false")
    if kind == "date":
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                pass
        raise ValueError(f"{value!r} is not a date as YYYY-MM-DD")
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is true or false, not a number")
    if kind == "integer":
        whole: int | None = None
        if isinstance(value, int):
            whole = value
        elif isinstance(value, float) and value.is_integer():
            whole = int(value)
        elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
            whole = int(value.strip())
        if whole is None:
            raise ValueError(f"{value!r} is not a whole number")
        if not _MIN_INTEGER <= whole <= _MAX_INTEGER:
            raise ValueError(f"{value!r} is too large for an integer field (use text)")
        return whole
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        # A German decimal comma, as a document prints it.
        if re.fullmatch(r"[+-]?\d+,\d+", text):
            text = text.replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            number = None
    if number is None or not math.isfinite(number):
        raise ValueError(f"{value!r} is not a number")
    return number


def _coordinate(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("a coordinate is a number")
    if not math.isfinite(value):
        raise ValueError("a coordinate is a finite number")
    # 7 decimals: about a centimetre.
    return f"{float(value):.7f}".rstrip("0").rstrip(".")


def _position(value: Any) -> str:
    if not isinstance(value, list) or len(value) < 2:
        raise ValueError("a position is [longitude, latitude]")
    longitude, latitude = value[0], value[1]
    text = f"{_coordinate(longitude)} {_coordinate(latitude)}"
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise ValueError(
            f"[{text}] is no WGS84 longitude and latitude (EPSG:4326 is expected)"
        )
    return text


def _path(value: Any, *, ring: bool = False) -> str:
    least = 4 if ring else 2
    if not isinstance(value, list) or len(value) < least:
        raise ValueError(
            f"a {'polygon ring' if ring else 'line'} has at least {least} positions"
        )
    positions = [_position(item) for item in value]
    if ring and positions[0] != positions[-1]:
        raise ValueError("a polygon ring ends where it starts")
    return "(" + ", ".join(positions) + ")"


def _polygon(value: Any) -> str:
    if not isinstance(value, list) or not value:
        raise ValueError("a polygon has at least one ring")
    return "(" + ", ".join(_path(ring, ring=True) for ring in value) + ")"


def _parts(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"a {what} has at least one part")
    return value


def to_wkt(geometry: Mapping[str, Any]) -> tuple[str, str]:
    """A GeoJSON geometry as (its type, WKT). Raises ``ValueError``."""
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Point":
        return kind, f"POINT ({_position(coordinates)})"
    if kind == "LineString":
        return kind, f"LINESTRING {_path(coordinates)}"
    if kind == "MultiLineString":
        lines = _parts(coordinates, "MultiLineString")
        return kind, "MULTILINESTRING (" + ", ".join(map(_path, lines)) + ")"
    if kind == "Polygon":
        return kind, f"POLYGON {_polygon(coordinates)}"
    if kind == "MultiPolygon":
        polygons = _parts(coordinates, "MultiPolygon")
        return kind, "MULTIPOLYGON (" + ", ".join(map(_polygon, polygons)) + ")"
    raise ValueError(
        "a geometry is a GeoJSON Point, LineString, MultiLineString, Polygon or "
        "MultiPolygon"
    )


def _point(longitude: float, latitude: float) -> str:
    return f"POINT ({_coordinate(longitude)} {_coordinate(latitude)})"


def _location(
    geometry_type: GeometryType | None, row: LayerRow
) -> tuple[str | None, str | None]:
    """The row's geometry as WKT, or the address to find for it (one of the
    two, both None in a table). Raises ``ValueError``."""
    given = [
        name
        for name, present in (
            ("an address", row.address is not None),
            ("a position", row.position is not None),
            ("a geometry", row.geometry is not None),
        )
        if present
    ]
    if geometry_type is None:
        if given:
            raise ValueError(
                f"it has {given[0]}, but a table has no geometry (set geometry_type)"
            )
        return None, None
    if len(given) != 1:
        raise ValueError("it needs exactly one of address, position or geometry")
    if row.address is not None or row.position is not None:
        if geometry_type != "point":
            raise ValueError(
                f"an address or a position places a point, a {geometry_type} needs a geometry"
            )
        if row.address is not None:
            return None, row.address.strip()
        if len(row.position or []) != 2:
            raise ValueError("a position is [longitude, latitude]")
        return f"POINT ({_position(row.position)})", None
    kind, text = to_wkt(row.geometry or {})
    if kind not in _GEOJSON_TYPES[geometry_type]:
        raise ValueError(f"its geometry is a {kind}, not a {geometry_type}")
    return text, None


@dataclass
class _Rows:
    #: Each row's values, in the order of the fields.
    values: list[list[Any]] = field(default_factory=list)
    #: Each row's geometry as WKT, None until its address is found.
    geometries: list[str | None] = field(default_factory=list)
    addresses: list[str | None] = field(default_factory=list)


def _checked(args: CreateLayerInput) -> _Rows:
    """The rows as they are stored. Raises ``InputInvalid`` naming what does
    not fit, before anything is created."""
    problems: list[str] = []
    seen: set[str] = set()
    for item in args.fields:
        key = item.name.casefold()
        if not _FIELD_NAME.fullmatch(item.name):
            problems.append(
                f"Field {item.name!r}: a name is letters, digits and _, starting "
                "with a letter."
            )
        elif key in RESERVED:
            problems.append(f"Field {item.name!r}: the layer uses that name itself.")
        elif key in seen:
            problems.append(f"Field {item.name!r} is declared twice.")
        seen.add(key)
    if args.geometry_type is None and not args.fields:
        problems.append("A table needs at least one field.")
    declared = {item.name for item in args.fields}
    rows = _Rows()
    for number, row in enumerate(args.rows, start=1):
        unknown = sorted(set(row.values) - declared)
        if unknown:
            problems.append(
                f"Row {number}: {', '.join(map(repr, unknown))} is not a declared field."
            )
        values = []
        for item in args.fields:
            try:
                values.append(_value(item.type, row.values.get(item.name)))
            except ValueError as exc:
                problems.append(f"Row {number}, {item.name}: {exc}.")
                values.append(None)
        try:
            geometry, address = _location(args.geometry_type, row)
        except ValueError as exc:
            problems.append(f"Row {number}: {exc}.")
            geometry = address = None
        rows.values.append(values)
        rows.geometries.append(geometry)
        rows.addresses.append(address)
    if problems:
        more = len(problems) - MAX_PROBLEMS
        raise InputInvalid(
            "Nothing was created. "
            + " ".join(problems[:MAX_PROBLEMS])
            + (f" And {more} more." if more > 0 else "")
        )
    return rows


# -- placing rows by address --------------------------------------------------


async def _found(env: ToolEnv, queries: set[str]) -> dict[str, AddressHit | None]:
    if env.services.geocoder is None:
        raise ToolFailed(NO_GEOCODER)
    if env.services.geocoder_kind != "pelias":
        raise ToolFailed(ADDRESS_NEEDS_PELIAS)
    limit = asyncio.Semaphore(GEOCODE_CONCURRENCY)

    async def one(query: str) -> tuple[str, AddressHit | None]:
        async with limit:
            try:
                hits = await geocode(env, query, 1)
            except ServiceError as exc:
                if exc.status not in REFUSED_QUERY:
                    raise
                hits = []
        hit = hits[0] if hits else None
        if hit is not None and hit.kind in _AREA_KINDS and re.search(r"\d", query):
            return query, None
        if hit is not None and _not_what_was_asked(query, hit):
            return query, None
        return query, hit

    return dict(await asyncio.gather(*(one(query) for query in sorted(queries))))


def _approximate(hit: AddressHit) -> bool:
    return hit.kind not in _EXACT_KINDS or hit.match in _PARTIAL_MATCHES


#: The house number of an address: up to four digits and a letter, never a
#: postcode, nor the number in a name (B17) or a slash number (17/1).
_HOUSE_NUMBER = re.compile(r"(?<![\w/.-])(\d{1,4}(?:\s?[a-z])?)(?=[\s,;]|$)", re.I)
#: A word of a place's name that its hit must hold: four letters or more.
_NAME_WORD = re.compile(r"[^\W\d_]{4,}")


def _not_what_was_asked(query: str, hit: AddressHit) -> bool:
    """A hit Pelias rates exact that is not what was asked: another house
    number (where the number is missing from its data, Pelias returns another
    one on a street of that name, often in another town), or a place whose
    name lacks a word of the name asked for after its first (another Kita
    for "Kinderkrippe Lechwichtel")."""
    asked = _HOUSE_NUMBER.search(query)
    if asked is not None and hit.housenumber:
        return _plain_number(asked.group(1)) != _plain_number(hit.housenumber)
    name = query.split(",")[0]
    if hit.kind in ("venue", "poi") and hit.name and not re.search(r"\d", name):
        found = _plain_name(hit.name)
        return any(w not in found for w in _NAME_WORD.findall(_plain_name(name))[1:])
    return False


def _plain_number(number: str) -> str:
    return "".join(number.split()).casefold()


#: Spellings a place's name is written in either way: "St. Martin" for
#: "Sankt Martin", "Strasse" for "Straße".
_SPELLINGS = (
    (re.compile(r"\bst\.\s*"), "sankt "),
    (re.compile(r"\bstr\.\s*"), "strasse "),
)


def _plain_name(name: str) -> str:
    plain = name.casefold().replace("ß", "ss")
    for pattern, spelled in _SPELLINGS:
        plain = pattern.sub(spelled, plain)
    return plain


# -- writing, uploading, importing --------------------------------------------


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def write_parquet(columns: list[tuple[str, str]], rows: list[list[Any]]) -> bytes:
    """``rows`` as a Parquet file with ``columns`` as (name, DuckDB type)."""
    # Imported here: the service imports without DuckDB (test_production_imports).
    import duckdb

    connection = duckdb.connect(
        config={
            # Parquet is built in: nothing is fetched or loaded.
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
        }
    )
    try:
        connection.execute(
            "CREATE TABLE layer ("
            + ", ".join(f"{_quoted(name)} {kind}" for name, kind in columns)
            + ")"
        )
        connection.executemany(
            "INSERT INTO layer VALUES (" + ", ".join("?" for _ in columns) + ")",
            rows,
        )
        with tempfile.TemporaryDirectory(prefix="goat-ai-layer-") as folder:
            path = Path(folder) / "layer.parquet"
            target = str(path).replace("'", "''")
            connection.execute(f"COPY layer TO '{target}' (FORMAT parquet)")
            return path.read_bytes()
    finally:
        connection.close()


async def _upload(env: ToolEnv, data: bytes) -> str:
    """Puts the file into storage the way core hands out uploads; its key."""
    try:
        presigned = await env.call(
            "core",
            "POST",
            "/api/v2/datasets/request-upload",
            json_body={
                # Unique: uploads of a user share one folder in storage.
                "filename": f"goat-ai-layer-{uuid.uuid4().hex[:12]}.parquet",
                "content_type": "application/octet-stream",
                "file_size": len(data),
            },
        )
    except ServiceError as exc:
        if sign_in_expired(exc):
            raise ToolFailed(SIGN_IN_EXPIRED) from exc
        raise
    if (
        not isinstance(presigned, dict)
        or not isinstance(presigned.get("url"), str)
        or not isinstance(presigned.get("key"), str)
    ):
        raise ToolFailed("Core handed out no upload, so the layer was not created.")
    headers = presigned.get("headers")
    await upload_presigned(
        env.services,
        presigned["url"],
        data,
        headers if isinstance(headers, dict) else None,
    )
    key: str = presigned["key"]
    return key


def _description(locale: Locale, source: str | None) -> str:
    made, labelled = _DESCRIPTION.get(locale, _DESCRIPTION["en"])
    return f"{made}. {labelled}: {source.strip()}" if source else f"{made}."


async def _cancel(env: ToolEnv, job_id: str) -> None:
    try:
        async with asyncio.timeout(10):
            await env.call("processes", "DELETE", f"/jobs/{job_id}")
    except Exception:
        logger.warning("Cancelling layer import %s failed", job_id)


async def _wait(env: ToolEnv, job_id: str) -> dict[str, Any] | None:
    """The import's result once it succeeded; None while it still runs at
    the end of the wait (or its state cannot be read). Raises ``ToolFailed``
    when it failed."""
    if env.clock is not None:
        env.clock.extend()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + IMPORT_WAIT_SECONDS
    try:
        while True:
            try:
                job = await env.call("processes", "GET", f"/jobs/{job_id}")
            except ToolFailed as exc:
                # The job runs whatever this read says: a failing read is not
                # a failed import, and a retry would import a second layer.
                if not service_failed(exc):
                    return None
                job = None
            status = job.get("status") if isinstance(job, dict) else None
            if status == "successful":
                result = job.get("result") if isinstance(job, dict) else None
                if not isinstance(result, dict):
                    # The layer exists by now: a failing read of its details
                    # is no failed import, and saying so would create it twice.
                    try:
                        answer = await env.call(
                            "processes", "GET", f"/jobs/{job_id}/results"
                        )
                    except ToolFailed:
                        answer = None
                    result = answer.get("result") if isinstance(answer, dict) else None
                return result if isinstance(result, dict) else {}
            if status in ("failed", "dismissed"):
                message = str((job or {}).get("message") or "no reason given")[:300]
                raise ToolFailed(f"The import failed ({message}); nothing was created.")
            if loop.time() + POLL_SECONDS > deadline:
                return None
            await asyncio.sleep(POLL_SECONDS)
    except asyncio.CancelledError:
        # A stopped answer stops its import, as it stops a workflow run; a
        # shutdown of the service leaves it running.
        if not env.stopping():
            await asyncio.shield(asyncio.ensure_future(_cancel(env, job_id)))
        raise


async def _import(
    env: ToolEnv, project_id: uuid.UUID, key: str, args: CreateLayerInput
) -> dict[str, Any] | None:
    try:
        started = await env.call(
            "processes",
            "POST",
            "/processes/layer_import/execution",
            json_body={
                "inputs": {
                    "s3_key": key,
                    "name": args.name.strip(),
                    "description": _description(env.locale, args.source),
                    "project_id": str(project_id),
                }
            },
            headers={"Accept-Language": env.locale},
        )
    except ServiceError as exc:
        if sign_in_expired(exc):
            raise ToolFailed(SIGN_IN_EXPIRED) from exc
        if exc.status in (401, 403):
            raise ToolFailed(VIEWER) from exc
        raise
    job_id = started.get("jobID") if isinstance(started, dict) else None
    if not job_id:
        raise ToolFailed("The import did not start; nothing was created.")
    return await _wait(env, str(job_id))


async def _create(env: ToolEnv, args: CreateLayerInput) -> CreatedLayer:
    project_id = open_project(env)
    rows = _checked(args)
    columns = [(item.name, COLUMN_TYPES[item.type]) for item in args.fields]
    queries = {address for address in rows.addresses if address}
    not_found: list[str] = []
    approximate: list[str] = []
    if queries:
        hits = await _found(env, queries)
        columns += [(ADDRESS_FIELD, "VARCHAR"), (MATCH_FIELD, "VARCHAR")]
        kept = _Rows()
        for values, geometry, address in zip(
            rows.values, rows.geometries, rows.addresses, strict=True
        ):
            hit = hits.get(address) if address else None
            if address and hit is None:
                not_found.append(address)
                continue
            if hit is not None:
                geometry = _point(hit.longitude, hit.latitude)
                if _approximate(hit):
                    approximate.append(address or "")
            kept.values.append(
                values + ([hit.label, hit.match or hit.kind] if hit else [None, None])
            )
            kept.geometries.append(geometry)
            kept.addresses.append(address)
        rows = kept
        if not rows.values:
            raise ToolFailed(
                "None of the addresses was found, so no layer was created: "
                + "; ".join(not_found[:MAX_PROBLEMS])
            )
    if args.geometry_type is not None:
        columns.append((GEOMETRY_COLUMN, "VARCHAR"))
        table = [
            values + [geometry]
            for values, geometry in zip(rows.values, rows.geometries, strict=True)
        ]
    else:
        table = rows.values
    data = await anyio.to_thread.run_sync(write_parquet, columns, table)
    key = await _upload(env, data)
    result = await _import(env, project_id, key, args)
    created = CreatedLayer(
        project_id=str(project_id),
        layers=[],
        rows=len(table),
        not_found=not_found or None,
        approximate=approximate or None,
    )
    if result is None:
        created.status = "importing"
        created.note = IMPORTING_NOTE
        return created
    if isinstance(result.get("layer_project_id"), int):
        created.layers = [
            AddedLayer(
                layer_project_id=result["layer_project_id"],
                name=str(result.get("name") or args.name),
                type=result.get("type"),
                geometry_type=result.get("geometry_type"),
            )
        ]
    if isinstance(result.get("feature_count"), int):
        created.rows = result["feature_count"]
    return created


CREATE_LAYER: ToolSpec[CreateLayerInput, CreatedLayer] = ToolSpec(
    name="project.create_layer",
    description=(
        "Create a layer in the open project from rows the user asked for: points "
        "by address (found here, never guess coordinates) or a position a tool "
        "returned, lines or polygons as GeoJSON a tool returned, or a table. At "
        f"most {MAX_ROWS} rows. Answers with the layer and the addresses not "
        "found or found only in part."
    ),
    input_model=CreateLayerInput,
    output_model=CreatedLayer,
    run=_create,
    surfaces=frozenset({"project.map"}),
    risk="write",
    scope="goat:write",
)
