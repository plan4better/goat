"""Parent stations for stops a feed leaves without one.

A place's stops (platforms, bays, the two sides of a street) belong to one
station (``parent_station``), and tools that count per place, ÖV-Güteklassen
first, group by it. Many feeds leave it out: DELFI for almost every German
stop, and most feeds in the Netherlands, Austria, Denmark and Hungary. So
``add_parent_stations`` gives them one, in three steps, each for the stops
(location type 0) still without a station:

1. **Place ids.** Stop ids in the scheme of Germany (DHID) and Austria name
   their place: ``de:08118:3456:0:3`` is a bay of ``de:08118:3456``. A feed's
   stops of one place share a station, the feed's own where it has one: the
   station with the place's id, else the one the place's other stops have
   (DELFI's ``de:08127:20015_G``, which names no place), within ``STATION_M``.
   A stop far from the rest of its place (``PLACE_M``) is left to the steps
   after.
2. **A named station nearby.** A stop takes the station of the nearest stop of
   its feed with the same name within ``LINK_M`` that has one: a bus bay
   outside a station the feed defines.
3. **Same name, chained.** A feed's stops with the same name, each within
   ``LINK_M`` of the next, share a new station: the two sides of a street,
   a row of bays. Not a chain reaching further than ``SPAN_M`` from its
   centre: that is a street's stops named after it, not one place.

Never across feeds, and never by name alone: one name is many places (a
"Post Office" in every village). A stop alone at its place needs no
station and gets none. A new station stands at its stops' centre and bears
their name. Its id is the place's (with ``STATION_SUFFIX`` where one of its
stops already has the place's id), or its first stop's with
``STATION_SUFFIX``; an id some stop already has is not used, and its stops
keep no station.

For the default network only: its build calls it on the merged tables,
before they are indexed (``store.index_store``). The GTFS import does not:
an uploaded feed keeps its stops and stations as published. A continent's
stops (about 4 million) need about 3 GB of DuckDB memory to be rewritten.
"""

import os
from typing import TYPE_CHECKING, Dict, Set

from goatlib.bundles.importers.pt_network.shape_dist import create_haversine_macro
from goatlib.io.config import parquet_copy_options

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

#: How near, in metres, two stops of one name are to be one place.
LINK_M = 200

#: How far, in metres, a chain of same-named stops may reach from its centre
#: and be one place.
SPAN_M = 500

#: How far, in metres, a stop may lie from its place's median position and
#: be of the place: one id given to two places (DELFI's ``de:05154:35265``,
#: Kleve and Kleve near Itzehoe, 162 km apart) is two places.
PLACE_M = 1000

#: How far, in metres, a stop may lie from the station the rest of its place
#: has, and join it: a station's platforms and bays lie within a few hundred
#: metres of it.
STATION_M = 500

#: The place part of a stop id in the DHID scheme (Germany, Austria), after
#: an optional prefix (a merged network's ``<feed>:``): country, region, place.
PLACE_ID_PATTERN = r"^(.*?(?:^|:)(?:de|at):[^:]+:[^:]+)"

#: Ends the id of a station made for stops whose place names no id.
STATION_SUFFIX = ":station"

_TEMP_TABLES = ("_ps_stops", "_ps_links", "_ps_labels", "_ps_new")


def _sql_text(path: str) -> str:
    return path.replace("'", "''")


def _no_stations() -> Dict[str, int]:
    return {"place": 0, "nearby": 0, "name": 0, "stations": 0}


def _types(con: "DuckDBPyConnection", path: str) -> Dict[str, str]:
    """The table's columns and their types, from its schema."""
    return {
        row[0]: row[1]
        for row in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{_sql_text(path)}')"
        ).fetchall()
    }


def add_parent_stations(con: "DuckDBPyConnection", *, stops: str) -> Dict[str, int]:
    """Rewrite ``stops`` (a parquet path) with a parent station for the stops
    the module's rule groups, in place: their ``parent_station`` set, and a
    row for each new station.

    Returns how many stops each step gave a station (``place``, ``nearby``,
    ``name``) and how many stations it made (``stations``).
    """
    types = _types(con, stops)
    cols = set(types)
    if not {"stop_id", "stop_lat", "stop_lon"} <= cols:
        return _no_stations()
    create_haversine_macro(con)
    try:
        counts = _group(con, stops, cols)
        if counts["place"] + counts["nearby"] + counts["name"]:
            _rewrite(con, stops, types)
    finally:
        for table in _TEMP_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
    return counts


def _group(con: "DuckDBPyConnection", stops: str, cols: Set[str]) -> Dict[str, int]:
    """``_ps_stops``: every stop with the station the rule gives it
    (``station``, NULL where none); ``_ps_new``: the stations to add."""

    def text(column: str) -> str:
        return f"nullif(trim(CAST(\"{column}\" AS VARCHAR)), '')"

    feed = text("feed_id") if "feed_id" in cols else "''"
    name = text("stop_name") if "stop_name" in cols else "CAST(NULL AS VARCHAR)"
    kind = (
        'coalesce(TRY_CAST("location_type" AS INTEGER), 0)'
        if "location_type" in cols
        else "0"
    )
    parent = (
        text("parent_station") if "parent_station" in cols else "CAST(NULL AS VARCHAR)"
    )
    con.execute(
        f"""
        CREATE TEMP TABLE _ps_stops AS
        SELECT file_row_number AS sid, CAST(stop_id AS VARCHAR) AS stop_id,
               coalesce({feed}, '') AS feed, lower({name}) AS name_key, {name} AS name,
               TRY_CAST(stop_lat AS DOUBLE) AS lat, TRY_CAST(stop_lon AS DOUBLE) AS lon,
               {kind} AS kind, {parent} AS parent,
               CAST(NULL AS VARCHAR) AS station, CAST(NULL AS VARCHAR) AS step
        FROM read_parquet('{_sql_text(stops)}', file_row_number = true)
        """
    )

    def open_stop(alias: str) -> str:
        """The stops a step may group: real stops (location type 0) without
        a station yet, placed."""
        return (
            f"{alias}.kind = 0 AND {alias}.parent IS NULL AND {alias}.station IS NULL "
            f"AND {alias}.lat IS NOT NULL AND {alias}.lon IS NOT NULL"
        )

    con.execute(
        "CREATE TEMP TABLE _ps_new (station VARCHAR, feed VARCHAR, name VARCHAR, "
        "lat DOUBLE, lon DOUBLE)"
    )

    # 1. Place ids: a feed's stops of one place, two or more, or one where the
    # feed has the place's station; each within PLACE_M of the place's median
    # position, as a feed may give two places one id.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _ps_labels AS
        WITH ided AS (
            SELECT sid, feed, lat, lon,
                   regexp_extract(stop_id, '{PLACE_ID_PATTERN}', 1) AS place
            FROM _ps_stops s WHERE {open_stop("s")}
        ),
        centres AS (
            SELECT feed, place, median(lat) AS clat, median(lon) AS clon
            FROM ided WHERE place <> '' GROUP BY ALL
        ),
        placed AS (
            SELECT i.sid, i.feed, i.place
            FROM ided i JOIN centres c USING (feed, place)
            WHERE _hav_m(i.lat, i.lon, c.clat, c.clon) <= {PLACE_M}
        ),
        places AS (
            SELECT p.feed, p.place, count(*) AS n,
                   any_value(s.kind) AS existing_kind
            FROM placed p LEFT JOIN _ps_stops s ON s.stop_id = p.place
            GROUP BY ALL
        ),
        -- The station the place's other stops have in the feed, where they
        -- agree on one: a stop of the place left without it joins it.
        owned AS (
            SELECT o.feed, regexp_extract(o.stop_id, '{PLACE_ID_PATTERN}', 1) AS place,
                   min(o.parent) AS station
            FROM _ps_stops o
            WHERE o.kind = 0 AND o.parent IS NOT NULL
            GROUP BY ALL
            HAVING place <> '' AND count(DISTINCT o.parent) = 1
        ),
        theirs AS (
            SELECT p.sid, w.station
            FROM placed p
            JOIN owned w USING (feed, place)
            JOIN _ps_stops i ON i.sid = p.sid
            JOIN _ps_stops st ON st.stop_id = w.station AND st.feed = p.feed AND st.kind = 1
            WHERE _hav_m(i.lat, i.lon, st.lat, st.lon) <= {STATION_M}
        )
        SELECT p.sid,
               -- The station with the place's id, else the one the rest of
               -- the place has, else a new one.
               CASE WHEN g.existing_kind = 1 THEN p.place
                    WHEN t.station IS NOT NULL THEN t.station
                    WHEN g.existing_kind IS NULL THEN p.place
                    ELSE p.place || '{STATION_SUFFIX}' END AS station,
               t.station IS NOT NULL OR coalesce(g.existing_kind = 1, false) AS known
        FROM placed p JOIN places g USING (feed, place)
        LEFT JOIN theirs t USING (sid)
        WHERE g.n >= 2 OR g.existing_kind = 1 OR t.station IS NOT NULL
        """
    )
    con.execute(
        """
        INSERT INTO _ps_new
        SELECT l.station, any_value(s.feed), mode(s.name), avg(s.lat), avg(s.lon)
        FROM _ps_labels l JOIN _ps_stops s USING (sid)
        WHERE NOT l.known GROUP BY l.station
        """
    )
    con.execute(
        """
        UPDATE _ps_stops s SET station = l.station, step = 'place'
        FROM _ps_labels l WHERE s.sid = l.sid
        """
    )

    # The links between a feed's stops of one name within LINK_M.
    deg = LINK_M / 111_000 * 1.5  # a box around each stop, then the distance
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _ps_links AS
        SELECT a.sid AS a, b.sid AS b,
               _hav_m(a.lat, a.lon, b.lat, b.lon) AS m
        FROM _ps_stops a JOIN _ps_stops b
          ON a.feed = b.feed AND a.name_key = b.name_key AND a.sid <> b.sid
         AND abs(a.lat - b.lat) < {deg} AND abs(a.lon - b.lon) < {deg} * 2
        WHERE a.kind = 0 AND b.kind = 0 AND a.name_key IS NOT NULL
          AND _hav_m(a.lat, a.lon, b.lat, b.lon) <= {LINK_M}
        """
    )

    # 2. A named station nearby: the nearest linked stop's that has one.
    con.execute(
        """
        UPDATE _ps_stops s SET station = n.station, step = 'nearby'
        FROM (
            SELECT k.a AS sid, arg_min(coalesce(o.parent, o.station), k.m) AS station
            FROM _ps_links k
            JOIN _ps_stops a ON a.sid = k.a
            JOIN _ps_stops o ON o.sid = k.b
            WHERE a.kind = 0 AND a.parent IS NULL AND a.station IS NULL
              AND coalesce(o.parent, o.station) IS NOT NULL
            GROUP BY k.a
        ) n
        WHERE s.sid = n.sid
        """
    )

    # 3. Same name, chained: the links among stops still without a station,
    # followed to their lowest stop (label propagation) until none changes.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _ps_labels AS
        SELECT DISTINCT k.a AS sid, k.a AS label
        FROM _ps_links k JOIN _ps_stops a ON a.sid = k.a JOIN _ps_stops b ON b.sid = k.b
        WHERE {open_stop("a")} AND {open_stop("b")}
        """
    )
    while True:
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _ps_next AS
            SELECT l.sid, least(l.label, min(m.label)) AS label
            FROM _ps_labels l
            JOIN _ps_links k ON k.a = l.sid
            JOIN _ps_labels m ON m.sid = k.b
            GROUP BY l.sid, l.label
            """
        )
        (changed,) = con.execute(
            "SELECT count(*) FROM _ps_next n JOIN _ps_labels l USING (sid) "
            "WHERE n.label <> l.label"
        ).fetchone()
        con.execute("CREATE OR REPLACE TEMP TABLE _ps_labels AS SELECT * FROM _ps_next")
        con.execute("DROP TABLE _ps_next")
        if not changed:
            break
    # A chain is a station unless it reaches further than SPAN_M from its
    # centre.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _ps_labels AS
        WITH centres AS (
            SELECT l.label, avg(s.lat) AS clat, avg(s.lon) AS clon
            FROM _ps_labels l JOIN _ps_stops s USING (sid) GROUP BY l.label
        ),
        compact AS (
            SELECT l.label
            FROM _ps_labels l JOIN _ps_stops s USING (sid) JOIN centres c USING (label)
            GROUP BY l.label
            HAVING max(_hav_m(s.lat, s.lon, c.clat, c.clon)) <= {SPAN_M}
        )
        SELECT l.sid, f.stop_id || '{STATION_SUFFIX}' AS station
        FROM _ps_labels l JOIN compact USING (label) JOIN _ps_stops f ON f.sid = l.label
        """
    )
    con.execute(
        """
        INSERT INTO _ps_new
        SELECT l.station, any_value(s.feed), mode(s.name), avg(s.lat), avg(s.lon)
        FROM _ps_labels l JOIN _ps_stops s USING (sid) GROUP BY l.station
        """
    )
    con.execute(
        """
        UPDATE _ps_stops s SET station = l.station, step = 'name'
        FROM _ps_labels l WHERE s.sid = l.sid
        """
    )
    # A new station's id must be no stop's: one that is keeps its stops
    # without a station rather than mix two rows under one id.
    con.execute(
        """
        DELETE FROM _ps_new WHERE station IN (SELECT stop_id FROM _ps_stops);
        UPDATE _ps_stops SET station = NULL, step = NULL
        WHERE step IN ('place', 'name')
          AND station NOT IN (SELECT station FROM _ps_new)
          AND station NOT IN (SELECT stop_id FROM _ps_stops WHERE kind = 1);
        """
    )
    steps = dict(
        con.execute(
            "SELECT step, count(*) FROM _ps_stops WHERE step IS NOT NULL GROUP BY 1"
        ).fetchall()
    )
    (stations,) = con.execute("SELECT count(*) FROM _ps_new").fetchone()
    return {
        "place": int(steps.get("place", 0)),
        "nearby": int(steps.get("nearby", 0)),
        "name": int(steps.get("name", 0)),
        "stations": int(stations),
    }


def _rewrite(con: "DuckDBPyConnection", stops: str, types: Dict[str, str]) -> None:
    """``stops`` again with the stations of ``_ps_stops`` and the rows of
    ``_ps_new``, a geometry and its bbox written as the importer writes them
    (``write_optimized_parquet``)."""
    cols = set(types)
    tmp = f"{stops}.stations.parquet"
    spatial = "geometry" in cols
    if spatial:
        con.execute("INSTALL spatial; LOAD spatial")
    new_cols = {
        "stop_id": "station",
        "stop_name": "name",
        "stop_lat": "lat",
        "stop_lon": "lon",
        "location_type": "1",
        "feed_id": "feed",
        "geometry": "ST_Point(lon, lat)",
    }
    added = ", ".join(
        f'CAST({expr} AS {types[col]}) AS "{col}"'
        if col != "geometry"
        else f'{expr} AS "{col}"'
        for col, expr in new_cols.items()
        if col in cols
    )
    exclude = "EXCLUDE (bbox)" if "bbox" in cols else ""
    if "parent_station" in cols:
        # Text, whatever the column was: a station id is an id.
        parent = (
            'REPLACE (coalesce(s.station, CAST(x."parent_station" AS VARCHAR)) '
            'AS "parent_station")'
        )
    else:
        parent = ', s.station AS "parent_station"'
    query = f"""
        SELECT * EXCLUDE (file_row_number) FROM (
            SELECT x.* {exclude} {parent}
            FROM read_parquet('{_sql_text(stops)}', file_row_number = true) x
            JOIN _ps_stops s ON s.sid = x.file_row_number
            UNION ALL BY NAME
            SELECT {added} FROM _ps_new
        )
    """
    try:
        if spatial:
            from goatlib.io.geoparquet import write_optimized_parquet

            write_optimized_parquet(con, query, tmp)
        else:
            con.execute(
                f"COPY ({query}) TO '{_sql_text(tmp)}' {parquet_copy_options()}"
            )
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    os.replace(tmp, stops)
