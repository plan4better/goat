"""GOAT's public transport network, cut to an area as a GTFS bundle's layers.

Lines are kept whole: every line serving a stop in the area keeps all its
trips, with every stop they call at, inside the area or not, so a trip still
runs from its first stop to its last. A stop counts with its station: a
platform just outside the area is in it when its station is, and the other
way round. An operator's other lines are not kept.

What the kept trips need comes with them: their services, shapes and stops,
each stop's parent station and a kept station's entrances, nodes and boarding
areas. Every other table keeps a row only where each id it names — by the
column's GTFS name — is kept, so no reference is left dangling: a transfer
between a kept and a dropped stop goes, a feed-wide row (feed_info, a fare
product) stays. The lines drawn for the map are drawn again from the cut, as
the import draws them.

Lines can be kept by mode (``modes``, the routing tools' modes): only those
whose ``route_type`` is one of them, as the routing groups route types into
modes (``packages/cpp/routing/src/pt/nigiri_routing.cpp``). No modes, or all
of them, keeps every line: coaches and any other type too.

The tables cut from are the GTFS importer's own output
(``goatlib.bundles.importers.pt_network.store``), and so is what this writes.
Indexed tables (schema 2) are read through their index: the lines from
``stop_lines``, and ``stop_times`` and ``shapes`` only in the row groups of
the kept lines' numbers, which are left out of what is written.
"""

import logging
import os
from typing import Any, Dict, List, Optional, Sequence

from goatlib.bundles.importers.base import ExtractedLayer
from goatlib.bundles.importers.pt_network.gtfs import GtfsImporter
from goatlib.bundles.importers.pt_network.store import (
    LINE_NO,
    read_store,
    store_layers,
)
from goatlib.io.config import parquet_copy_options
from goatlib.io.fetch import street_network
from goatlib.io.fetch.area import area_table
from goatlib.io.fetch.street_network import MAX_CELLS, area_cells

logger = logging.getLogger(__name__)

TOO_LARGE = (
    "This area is too large for a public transport network (max. about 1,000 km²)."
)

#: Trips a cut may keep. Lines are kept whole, so the area limit alone does not
#: bound a cut: a few small parts on major stations keep every line through
#: them, nationwide. About twice what the busiest city keeps.
MAX_TRIPS = 200_000
TOO_MANY_TRIPS = (
    "This area is served by too many lines to cut out. Draw a smaller area, or "
    "fewer parts on major stations."
)

#: Each mode's GTFS route types, basic and extended (``rt`` an integer), as the
#: routing groups them: rail is regional, long-distance and suburban rail; a
#: cable car is an aerial lift, as a gondola is.
MODE_ROUTE_TYPES: Dict[str, str] = {
    "bus": "rt IN (3, 11) OR rt BETWEEN 700 AND 899",
    "tram": "rt IN (0, 5) OR rt BETWEEN 900 AND 999",
    "rail": "rt = 2 OR rt BETWEEN 100 AND 199 OR rt BETWEEN 300 AND 399",
    "subway": "rt IN (1, 12) OR rt BETWEEN 400 AND 699",
    "ferry": "rt = 4 OR rt BETWEEN 1000 AND 1099 OR rt BETWEEN 1200 AND 1299",
    "cable_car": "rt = 6 OR rt BETWEEN 1300 AND 1399",
    "gondola": "rt = 6 OR rt BETWEEN 1300 AND 1399",
    "funicular": "rt = 7 OR rt BETWEEN 1400 AND 1499",
}
NO_SERVICE_OF_MODES = (
    "The GOAT public transport network has no service of the chosen modes in this area."
)

#: A line is long-distance, and left out of a cut that asks for local lines,
#: by how its trips travel rather than its mode: when their median stop spacing
#: exceeds LONG_DISTANCE_SPACING_KM, or their median span exceeds
#: LONG_DISTANCE_SPAN_KM while they stop less often than every
#: LONG_DISTANCE_SPAN_SPACING_KM. A trip's span is the diagonal of the box
#: around its stops, its spacing that span over its hops. Set from Europe's
#: network: local and regional service stops every 0.3 to 7 km, high-speed,
#: InterCity, night trains, coaches and international ferries every 15 to 60 km.
#: Fast regional trains (Swiss InterRegio) and coaches that stop often in town
#: stay; longer fjord express boats go.
LONG_DISTANCE_SPACING_KM = 20.0
LONG_DISTANCE_SPAN_KM = 150.0
LONG_DISTANCE_SPAN_SPACING_KM = 12.0
ONLY_LONG_DISTANCE = (
    "The GOAT public transport network has only long-distance lines in this area."
)


def _modes_filter(modes: Optional[Sequence[str]]) -> Optional[str]:
    """The route types of ``modes`` as a condition on ``rt``; None to keep every
    line (no modes, or all of them)."""
    chosen = set(modes or ())
    if not chosen or set(MODE_ROUTE_TYPES) <= chosen:
        return None
    unknown = chosen - set(MODE_ROUTE_TYPES)
    if unknown:
        raise ValueError(f"Unknown mode(s): {', '.join(sorted(unknown))}")
    return " OR ".join(f"({MODE_ROUTE_TYPES[m]})" for m in sorted(chosen))


#: Columns naming an id a cut can drop, by their GTFS name, and the kept set
#: they must be in. A reference column not listed here names something every
#: cut keeps whole (a level, a network, a fare product).
_REFERENCES: Dict[str, str] = {
    "agency_id": "agency",
    "route_id": "routes",
    "from_route_id": "routes",
    "to_route_id": "routes",
    "trip_id": "trips",
    "from_trip_id": "trips",
    "to_trip_id": "trips",
    "stop_id": "stops",
    "from_stop_id": "stops",
    "to_stop_id": "stops",
    "parent_station": "stops",
    "service_id": "services",
    "shape_id": "shapes",
    # fare_rules name fare zones, which stops carry.
    "origin_id": "zones",
    "destination_id": "zones",
    "contains_id": "zones",
    "fare_id": "fares",
}

#: A table whose own key is a kept set it fills itself (see _cut_table).
_OWN_KEY: Dict[str, str] = {"fare_attributes": "fare_id"}

#: translations name a row by ``table_name`` and ``record_id``.
_TRANSLATED: Dict[str, str] = {
    "agency": "agency",
    "stops": "stops",
    "routes": "routes",
    "trips": "trips",
    "stop_times": "trips",
}

#: Kept stations' own parts, kept with them though no trip calls at them.
_STATION_PARTS = (2, 3, 4)


def size(con: Any, area: dict) -> dict:
    """The area's size as the fetch form asks it, in the mirror-values shape.

    The street network's answer: a cut is limited to the same areas, and the
    network itself is on the workers' disks, not readable from here.
    """
    return street_network.size(con, area)


def _q(value: str) -> str:
    return value.replace("'", "''")


def _columns(con: Any, relation: str) -> List[str]:
    return [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()]


def _kept(column: str, keep: str) -> str:
    """A row's reference is empty or kept."""
    return (
        f"(coalesce(CAST(\"{column}\" AS VARCHAR), '') = '' "
        f'OR CAST("{column}" AS VARCHAR) IN (SELECT id FROM keep_{keep}))'
    )


def on_lines(
    con: Any, relation: str, numbers_of: str, ids: str, index: Dict[str, str]
) -> str:
    """``relation`` (an indexed table) read only where its line number is one
    of those ``numbers_of`` (an index role) gives ``ids`` (a query of ids),
    without the number. The numbers are written out, not a subquery: DuckDB
    skips a row group by a constant list, not by a join."""
    numbers = [
        str(n)
        for (n,) in con.execute(f"""
            SELECT DISTINCT {LINE_NO} FROM read_parquet('{_q(index[numbers_of])}')
            WHERE {"route_id" if numbers_of == "line_numbers" else "shape_id"} IN ({ids})
        """).fetchall()
    ]
    return (
        f"(SELECT * EXCLUDE ({LINE_NO}) FROM {relation} "
        f"WHERE {LINE_NO} IN ({', '.join(numbers) or 'NULL'}))"
    )


def _drop_long_distance(con: Any, src: Dict[str, str]) -> None:
    """Remove the long-distance lines from keep_routes (see
    LONG_DISTANCE_SPACING_KM), judged on all of their trips."""
    con.execute(f"""
        DELETE FROM keep_routes WHERE id IN (
            SELECT route_id FROM (
                SELECT route_id,
                       median(span_km) AS span_km,
                       median(span_km / greatest(n - 1, 1)) AS spacing_km
                FROM (
                    SELECT t.route_id, st.trip_id, count(*) AS n,
                           111.2 * sqrt(
                               power(max(s.stop_lat) - min(s.stop_lat), 2)
                               + power((max(s.stop_lon) - min(s.stop_lon))
                                       * cos(radians(avg(s.stop_lat))), 2)
                           ) AS span_km
                    FROM {src["stop_times"]} st
                    JOIN {src["trips"]} t USING (trip_id)
                    JOIN {src["stops"]} s USING (stop_id)
                    WHERE t.route_id IN (SELECT id FROM keep_routes)
                    GROUP BY 1, 2
                ) GROUP BY 1
            )
            WHERE spacing_km > {LONG_DISTANCE_SPACING_KM}
               OR (span_km > {LONG_DISTANCE_SPAN_KM}
                   AND spacing_km > {LONG_DISTANCE_SPAN_SPACING_KM}))
    """)


def _select_lines(
    con: Any,
    src: Dict[str, str],
    modes: Optional[Sequence[str]] = None,
    exclude_long_distance: bool = False,
    index: Optional[Dict[str, str]] = None,
) -> int:
    """keep_routes: the lines serving a stop in the area or its station, of
    ``modes`` where given, without the long-distance ones if asked; through
    ``index`` where the tables have one."""
    by_mode = _modes_filter(modes)
    stops = src["stops"]
    # An area without a shape holds no stop. It is left out before the spatial
    # join, which crashes the process when one of its inputs holds rows but
    # no shape.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE area_stations AS
        SELECT DISTINCT coalesce(nullif(s.parent_station, ''), s.stop_id) AS id
        FROM {stops} s, (SELECT geom FROM fetch_area WHERE NOT ST_IsEmpty(geom)) a
        WHERE s.geometry IS NOT NULL AND ST_Intersects(s.geometry, a.geom)
    """)
    (hits,) = con.execute("SELECT count(*) FROM area_stations").fetchone()
    if not hits:
        raise ValueError("The GOAT public transport network has no stops in this area.")
    area_stops = f"""
        SELECT stop_id FROM {stops}
        WHERE stop_id IN (SELECT id FROM area_stations)
           OR parent_station IN (SELECT id FROM area_stations)"""
    if index:
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE keep_routes AS
            SELECT DISTINCT route_id AS id
            FROM read_parquet('{_q(index["stop_lines"])}')
            WHERE stop_id IN ({area_stops})
        """)
    else:
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE keep_routes AS
            SELECT DISTINCT t.route_id AS id
            FROM {src["stop_times"]} st
            JOIN {src["trips"]} t USING (trip_id)
            WHERE st.stop_id IN ({area_stops})
        """)
    if by_mode is not None:
        con.execute(f"""
            DELETE FROM keep_routes WHERE id NOT IN (
                SELECT route_id FROM (
                    SELECT route_id, TRY_CAST(route_type AS INTEGER) AS rt FROM {src["routes"]}
                ) WHERE {by_mode})
        """)
    (lines,) = con.execute("SELECT count(*) FROM keep_routes").fetchone()
    if not lines:
        raise ValueError(
            NO_SERVICE_OF_MODES
            if by_mode is not None
            else "The GOAT public transport network has no service in this area."
        )
    if exclude_long_distance:
        if index:
            src = {
                **src,
                "stop_times": on_lines(
                    con,
                    src["stop_times"],
                    "line_numbers",
                    "SELECT id FROM keep_routes",
                    index,
                ),
            }
        _drop_long_distance(con, src)
        (local,) = con.execute("SELECT count(*) FROM keep_routes").fetchone()
        if not local:
            raise ValueError(ONLY_LONG_DISTANCE)
        logger.info("left out %d long-distance line(s)", lines - local)
        lines = local
    return int(lines)


def _close(con: Any, src: Dict[str, str]) -> None:
    """The kept sets the kept lines need: trips, services, shapes, stops,
    agencies, fare zones."""
    trips = src["trips"]
    trip_cols = _columns(con, trips)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE keep_trips AS
        SELECT trip_id AS id, service_id,
               {"shape_id" if "shape_id" in trip_cols else "CAST(NULL AS VARCHAR)"} AS shape_id
        FROM {trips} WHERE route_id IN (SELECT id FROM keep_routes)
    """)
    con.execute(
        "CREATE OR REPLACE TEMP TABLE keep_services AS "
        "SELECT DISTINCT service_id AS id FROM keep_trips"
    )
    con.execute(
        "CREATE OR REPLACE TEMP TABLE keep_shapes AS "
        "SELECT DISTINCT shape_id AS id FROM keep_trips WHERE shape_id IS NOT NULL"
    )

    # The stops the trips call at, then up to their stations (a boarding area's
    # platform's station is two up), then down to the stations' own parts.
    stops = src["stops"]
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE keep_stops AS
        SELECT DISTINCT stop_id AS id FROM {src["stop_times"]}
        WHERE trip_id IN (SELECT id FROM keep_trips)
    """)
    for _ in range(2):
        con.execute(f"""
            INSERT INTO keep_stops
            SELECT DISTINCT parent_station FROM {stops}
            WHERE stop_id IN (SELECT id FROM keep_stops)
              AND coalesce(parent_station, '') <> ''
              AND parent_station NOT IN (SELECT id FROM keep_stops)
        """)
    stop_cols = _columns(con, stops)
    if "location_type" in stop_cols:
        parts = ", ".join(str(t) for t in _STATION_PARTS)
        con.execute(f"""
            INSERT INTO keep_stops
            SELECT stop_id FROM {stops}
            WHERE coalesce(location_type, 0) IN ({parts})
              AND parent_station IN (SELECT id FROM keep_stops)
              AND stop_id NOT IN (SELECT id FROM keep_stops)
        """)
    zone = "zone_id" if "zone_id" in stop_cols else "CAST(NULL AS VARCHAR)"
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE keep_zones AS
        SELECT DISTINCT {zone} AS id FROM {stops}
        WHERE stop_id IN (SELECT id FROM keep_stops) AND {zone} IS NOT NULL
    """)

    # An operator's other lines are not kept, and so neither is an operator
    # none of the kept lines names. A kept line naming none runs for the
    # feed's only operator, which is then kept whatever it is called.
    routes = src["routes"]
    named = "agency_id" in _columns(con, routes)
    unnamed = (
        con.execute(
            f"SELECT count(*) FROM {routes} WHERE route_id IN "
            f"(SELECT id FROM keep_routes) AND coalesce(agency_id, '') = ''"
        ).fetchone()[0]
        if named
        else 1
    )
    if named and not unnamed:
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE keep_agency AS
            SELECT DISTINCT agency_id AS id FROM {routes}
            WHERE route_id IN (SELECT id FROM keep_routes)
        """)
    elif "agency" in src and "agency_id" in _columns(con, src["agency"]):
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE keep_agency AS "
            f"SELECT agency_id AS id FROM {src['agency']}"
        )
    else:
        con.execute("CREATE OR REPLACE TEMP TABLE keep_agency (id VARCHAR)")
    # Filled once fare_attributes is cut (see _cut_table).
    con.execute("CREATE OR REPLACE TEMP TABLE keep_fares (id VARCHAR)")


def _row_filter(con: Any, role: str, relation: str) -> str:
    columns = _columns(con, relation)
    conditions = [
        _kept(c, _REFERENCES[c])
        for c in columns
        if c in _REFERENCES and _OWN_KEY.get(role) != c
    ]
    if role == "translations" and {"table_name", "record_id"} <= set(columns):
        named = " ".join(
            f"WHEN table_name = '{t}' THEN record_id IN (SELECT id FROM keep_{k})"
            for t, k in _TRANSLATED.items()
        )
        conditions.append(
            f"(coalesce(record_id, '') = '' OR CASE {named} ELSE TRUE END)"
        )
    return " AND ".join(conditions) or "TRUE"


def _cut_table(con: Any, table: Dict[str, Any], relation: str, workdir: str) -> str:
    """Write ``table``'s kept rows to ``workdir``; return the file."""
    role = table["role"]
    out_path = os.path.join(workdir, f"{role}.parquet")
    select = f"SELECT * FROM {relation} WHERE {_row_filter(con, role, relation)}"
    if table["geometry_type"]:
        from goatlib.io.geoparquet import write_optimized_parquet

        # The writer the import writes a feature table with.
        write_optimized_parquet(con, select, out_path)
    else:
        con.execute(f"COPY ({select}) TO '{_q(out_path)}' {parquet_copy_options()}")
    if role == "fare_attributes":
        con.execute(
            f"INSERT INTO keep_fares SELECT fare_id FROM read_parquet('{_q(out_path)}')"
        )
    return out_path


def export_pt_network(
    con: Any,
    *,
    area: dict,
    store_dir: str,
    workdir: str,
    modes: Optional[Sequence[str]] = None,
    exclude_long_distance: bool = False,
) -> List[ExtractedLayer]:
    """Cut the network in ``store_dir`` to ``area``, its lines of ``modes``
    (none: all), without long-distance lines if ``exclude_long_distance``;
    return the bundle's layers, written to ``workdir``."""
    con.execute("INSTALL spatial; LOAD spatial;")
    if area_cells(con, area) > MAX_CELLS:
        raise ValueError(TOO_LARGE)
    area_table(con, area)
    info = read_store(store_dir)
    src = {t["role"]: f"read_parquet('{_q(t['path'])}')" for t in info["tables"]}
    missing = {"stops", "routes", "trips", "stop_times"} - src.keys()
    if missing:
        raise ValueError(f"The network's tables lack {', '.join(sorted(missing))}.")

    index = info["index"]
    lines = _select_lines(con, src, modes, exclude_long_distance, index)
    if index:
        # Read from here on only where the kept lines' rows lie.
        src["stop_times"] = on_lines(
            con, src["stop_times"], "line_numbers", "SELECT id FROM keep_routes", index
        )
    _close(con, src)
    if index and "shapes" in src and "shape_numbers" in index:
        src["shapes"] = on_lines(
            con, src["shapes"], "shape_numbers", "SELECT id FROM keep_shapes", index
        )
    (trips,) = con.execute("SELECT count(*) FROM keep_trips").fetchone()
    if trips > MAX_TRIPS:
        raise ValueError(TOO_MANY_TRIPS)

    # fare_rules name fares: cut after fare_attributes, which says which stay.
    tables = sorted(
        (t for t in info["tables"] if t["role"] != "shape_lines"),
        key=lambda t: t["role"] == "fare_rules",
    )
    paths = {t["role"]: _cut_table(con, t, src[t["role"]], workdir) for t in tables}
    layers = store_layers(info, paths)
    # Drawn again from the cut, as the import draws them.
    drawn = GtfsImporter().lines_layer(paths, workdir)
    if drawn is not None:
        layers.append(drawn)

    (stops,) = con.execute("SELECT count(*) FROM keep_stops").fetchone()
    logger.info(
        "cut %d line(s), %d trip(s) and %d stop(s) from the public transport network",
        lines,
        trips,
        stops,
    )
    return layers
