"""The area a fetch reads, shared by the mirror and the street network."""

import hashlib
import json
import math
import threading
from collections import OrderedDict
from typing import Any


def area_geom_column(con: "Any", area_table: str) -> str:
    """The reference layer's geometry column.

    Detected, not assumed: the mirror names it `geom` and a GOAT layer names it
    `geometry`, and this reads a GOAT layer.
    """
    described = con.execute(f"DESCRIBE SELECT * FROM {area_table}").fetchall()
    for row in described:
        if "GEOMETRY" in str(row[1]).upper():
            return str(row[0])
    raise ValueError("The area has no geometry column, so there is no area to read.")


def area_boxes(con: "Any", area_table: str) -> list[tuple]:
    """Each separate part's bounding box: regions far apart are not one big box."""
    geom = area_geom_column(con, area_table)
    return [
        tuple(r)
        for r in con.execute(
            f"SELECT ST_XMin(g), ST_YMin(g), ST_XMax(g), ST_YMax(g) FROM "
            f'(SELECT unnest(ST_Dump("{geom}")).geom AS g FROM {area_table})'
        ).fetchall()
    ]


def area_envelope(con: "Any", area_table: str) -> tuple:
    """The reference area's bounding box."""
    geom = area_geom_column(con, area_table)
    bounds = con.execute(
        f"SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM "
        f'(SELECT ST_Extent(ST_Union_Agg("{geom}")) AS e FROM {area_table})'
    ).fetchone()
    if not bounds or bounds[0] is None:
        raise ValueError("The area holds no geometry, so there is no area to read.")
    return tuple(bounds)


#: Merged areas, as WKB, by the digest of the GeoJSON text they were sent as.
_merged: OrderedDict[bytes, bytes] = OrderedDict()
_merged_lock = threading.Lock()
_MERGED_KEPT = 32


def area_table(con: "Any", area: dict) -> str:
    """The area as a one-row table, so it is read like a layer.

    A client sends pieces side by side (a region and a circle over it). Parts
    that overlap make the area invalid and would be read twice by the per-part
    boxes and counts, so such an area is read as the union of its parts; one
    without overlaps is valid and read as it was sent, which costs no merge. A
    merged area is kept by the digest of its text (`_merged`): the size check
    and the value lists that follow it send the same area."""
    text = json.dumps(area)
    digest = hashlib.sha256(text.encode()).digest()
    with _merged_lock:
        known = _merged.get(digest)
        if known is not None:
            _merged.move_to_end(digest)
    if known is not None:
        con.execute(
            "CREATE OR REPLACE TEMP TABLE fetch_area AS SELECT ST_GeomFromWKB(?) AS geom",
            [known],
        )
    else:
        con.execute(
            "CREATE OR REPLACE TEMP TABLE fetch_area AS SELECT ST_GeomFromGeoJSON(?) AS geom",
            [text],
        )
        valid = con.execute("SELECT ST_IsValid(geom) FROM fetch_area").fetchone()
        if valid and not valid[0]:
            con.execute(
                """
                CREATE OR REPLACE TEMP TABLE fetch_area AS
                SELECT ST_Union_Agg(ST_MakeValid(part.geom)) AS geom
                FROM (SELECT unnest(ST_Dump(geom)).geom AS geom FROM fetch_area) part
                """
            )
            wkb = con.execute("SELECT ST_AsWKB(geom) FROM fetch_area").fetchone()
            if wkb and wkb[0] is not None:
                with _merged_lock:
                    _merged[digest] = bytes(wkb[0])
                    while len(_merged) > _MERGED_KEPT:
                        _merged.popitem(last=False)
    row = con.execute(
        "SELECT ST_GeometryType(geom)::VARCHAR FROM fetch_area"
    ).fetchone()
    if not row or row[0] not in ("POLYGON", "MULTIPOLYGON"):
        raise ValueError("The area has to be a polygon.")
    return "fetch_area"


#: The radius of the sphere the map measures a drawn area on, in metres
#: (@turf/helpers' earthRadius, as @turf/area 7 takes it).
MAP_EARTH_RADIUS_M = 6371008.8


def _ring_m2(coords: "Any") -> float:
    """A closed ring's signed area in m², by @turf/area's formula (7.x)."""
    n = len(coords) - 1
    if n <= 2:
        return 0.0
    total = 0.0
    for i in range(n):
        lower = coords[i]
        middle = coords[0 if i + 1 == n else i + 1]
        upper = coords[(i + 2) % n if i + 2 >= n else i + 2]
        total += math.radians(upper[0] - lower[0]) * math.sin(math.radians(middle[1]))
    return total * MAP_EARTH_RADIUS_M * MAP_EARTH_RADIUS_M / 2


def area_km2(con: "Any", area: dict) -> float:
    """The area's size in km², over all its parts, measured as the map measures
    it (@turf/area): a limit checked on the same measure never refuses an area
    the map shows inside it. On the WGS84 spheroid the same area is up to about
    0.4% larger, more the further from the equator."""
    from shapely import wkb

    table = area_table(con, area)
    (geom,) = con.execute(f"SELECT ST_AsWKB(geom) FROM {table}").fetchone()
    if geom is None:
        return 0.0
    shape = wkb.loads(bytes(geom))
    polygons = getattr(shape, "geoms", [shape])
    m2 = sum(
        abs(_ring_m2(p.exterior.coords))
        - sum(abs(_ring_m2(r.coords)) for r in p.interiors)
        for p in polygons
        if p.geom_type == "Polygon"
    )
    return m2 / 1e6
