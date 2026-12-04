"""Distances along a shape in metres.

GTFS ``shape_dist_traveled`` has no unit; GOAT's tools and the Explorer read
it as metres. Feeds give metres, kilometres, feet (TriMet) or miles (the
default of Esri's shapes tool), and a feed can mix units, even within one
agency (Carris Metropolitana). So the import converts them to metres, best
effort, shape by shape (``shape_dist_to_metres``):

- **Measured:** metres per unit given, a shape's length as drawn against the
  distances it gives. A shape without distances: its trips' stops, the
  straight line between them against their stop times' distances, the median
  over its trips. A trip without a shape: its own stops, the same way.
- **Converted:** the unit (``METRES_PER_UNIT``) the measure lies nearest to,
  within a factor of ``WITHIN``; else the distances stay as published. Feet
  and miles only from a shape's own distances, which measure true: the
  straight line between stops runs short, and would take metres for feet.
  The distances of a shape's points and of the stop times on it are
  converted alike.

Called by the GTFS import on an uploaded feed. Tables written outside the
import, as the default network's build writes them, are converted by calling
it before they are indexed (``store.index_store``).
"""

import os
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from goatlib.io.config import parquet_copy_options

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

#: Metres per unit of the units distances are converted from.
METRES_PER_UNIT: Dict[str, float] = {
    "ft": 0.3048,
    "m": 1.0,
    "km": 1000.0,
    "mi": 1609.344,
}

#: How far a measure may lie from its unit, as a factor either way. Wide, as
#: the straight line between stops runs well short of the path.
WITHIN = 3

#: Rows a batch of the measuring sorts at most. Measuring orders a shape's
#: points, and the default network's 500 million are too many to order at
#: once; in batches, by a hash of the id, each sorts a share of them.
BATCH_ROWS = 20_000_000

#: Decimals a converted distance keeps: centimetres.
_DECIMALS = 2

#: The key of a trip without a shape: a character no shape id holds keeps it
#: apart from every shape's.
_OWN_KEY = 'chr(31) || CAST(t."trip_id" AS VARCHAR)'

_TEMP_TABLES = (
    "_sd_shapes",
    "_sd_placed",
    "_sd_need",
    "_sd_chains",
    "_sd_units",
    "_sd_trips",
)


def create_haversine_macro(con: "DuckDBPyConnection") -> None:
    """``_hav_m(lat1, lon1, lat2, lon2)``: metres between two points, on the
    sphere. The one definition the import and the Explorer's snapshot use."""
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO _hav_m(lat1, lon1, lat2, lon2) AS
            2 * 6371008.8 * asin(sqrt(
                pow(sin(radians(lat2 - lat1) / 2), 2)
                + cos(radians(lat1)) * cos(radians(lat2))
                  * pow(sin(radians(lon2 - lon1) / 2), 2)))
        """
    )


def _sql_text(path: str) -> str:
    return path.replace("'", "''")


def _columns(con: "DuckDBPyConnection", path: str) -> Set[str]:
    return {
        row[0]
        for row in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{_sql_text(path)}')"
        ).fetchall()
    }


def _batches(con: "DuckDBPyConnection", path: str) -> int:
    """How many batches of at most ``BATCH_ROWS`` the table's rows make."""
    (rows,) = con.execute(
        f"SELECT count(*) FROM read_parquet('{_sql_text(path)}')"
    ).fetchone()
    return max(1, -(-int(rows) // BATCH_ROWS))


def shape_dist_to_metres(
    con: "DuckDBPyConnection",
    *,
    trips: str,
    stop_times: str,
    stops: str,
    shapes: Optional[str] = None,
) -> int:
    """Rewrite ``stop_times`` and ``shapes`` (parquet paths, typed or as
    published text) with their distances in metres, by the module's rule, in
    place. A file is rewritten only where a distance changes, its rows and
    columns otherwise as they were, though not in their order.

    Returns how many were converted: shapes, and trips without one.
    """
    st_cols = _columns(con, stop_times)
    sh_cols = _columns(con, shapes) if shapes else set()
    if "shape_dist_traveled" not in st_cols | sh_cols:
        return 0
    create_haversine_macro(con)
    written: List[Tuple[str, str]] = []
    try:
        _measure(con, trips, stop_times, stops, shapes, st_cols, sh_cols)
        (converted,) = con.execute("SELECT count(*) FROM _sd_units").fetchone()
        if not converted:
            return 0
        # Both written before either is moved in: a shape and the stop times
        # on it are never left in two units.
        if "shape_dist_traveled" in st_cols:
            written.append(
                (_rewrite(con, stop_times, "trip_id", "_sd_trips"), stop_times)
            )
        if "shape_dist_traveled" in sh_cols:
            written.append((_rewrite(con, shapes, "shape_id", "_sd_units"), shapes))
        while written:
            tmp, path = written.pop()
            os.replace(tmp, path)
    finally:
        for tmp, _ in written:
            if os.path.exists(tmp):
                os.remove(tmp)
        for table in _TEMP_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
    return int(converted)


def _measure(
    con: "DuckDBPyConnection",
    trips: str,
    stop_times: str,
    stops: str,
    shapes: Optional[str],
    st_cols: Set[str],
    sh_cols: Set[str],
) -> None:
    """``_sd_units`` (``key``, ``factor``): the shapes, and the trips without
    one keyed as ``_OWN_KEY``, whose distances convert, by metres per unit;
    ``_sd_trips`` (``key``, ``factor``): the same by trip, for the stop
    times."""
    trips_rel = f"read_parquet('{_sql_text(trips)}')"
    # A trip's shape; GTFS leaves the column out of a feed without shapes.
    shape_id = (
        "NULLIF(CAST(t.\"shape_id\" AS VARCHAR), '')"
        if "shape_id" in _columns(con, trips)
        else "CAST(NULL AS VARCHAR)"
    )

    # Each shape's length as drawn, and the span its own distances give.
    con.execute(
        "CREATE TEMP TABLE _sd_shapes (shape_id VARCHAR, length_m DOUBLE, span DOUBLE)"
    )
    if (
        shapes
        and "shape_dist_traveled" in sh_cols
        and {"shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"} <= sh_cols
    ):
        n = _batches(con, shapes)
        for k in range(n):
            con.execute(
                f"""
                INSERT INTO _sd_shapes
                SELECT shape_id, sum(hop), max(d) - min(d)
                FROM (
                    SELECT *, _hav_m(lag(lat) OVER w, lag(lon) OVER w, lat, lon) AS hop
                    FROM (
                        SELECT CAST("shape_id" AS VARCHAR) AS shape_id,
                               TRY_CAST("shape_pt_lat" AS DOUBLE) AS lat,
                               TRY_CAST("shape_pt_lon" AS DOUBLE) AS lon,
                               TRY_CAST("shape_pt_sequence" AS BIGINT) AS seq,
                               TRY_CAST("shape_dist_traveled" AS DOUBLE) AS d
                        FROM read_parquet('{_sql_text(shapes)}')
                        WHERE hash(CAST("shape_id" AS VARCHAR)) % {n} = {k}
                    )
                    WHERE lat IS NOT NULL AND lon IS NOT NULL AND seq IS NOT NULL
                    WINDOW w AS (PARTITION BY shape_id ORDER BY seq)
                )
                GROUP BY shape_id
                """
            )

    # The straight line through the stops of each trip whose shape gives no
    # distances, or which has none, and the span its stop times give.
    con.execute(
        "CREATE TEMP TABLE _sd_chains (trip_id VARCHAR, chain_m DOUBLE, span DOUBLE)"
    )
    if "shape_dist_traveled" in st_cols:
        parent = (
            'CAST(s."parent_station" AS VARCHAR)'
            if "parent_station" in _columns(con, stops)
            else "CAST(NULL AS VARCHAR)"
        )
        con.execute(
            f"""
            CREATE TEMP TABLE _sd_placed AS
            WITH own AS (
                SELECT CAST(s."stop_id" AS VARCHAR) AS stop_id, {parent} AS parent,
                       TRY_CAST(s."stop_lat" AS DOUBLE) AS lat,
                       TRY_CAST(s."stop_lon" AS DOUBLE) AS lon
                FROM read_parquet('{_sql_text(stops)}') s
            )
            -- A stop without a position takes its station's, as the lines
            -- through the stops place it (stop_chains).
            SELECT o.stop_id, coalesce(o.lat, p.lat) AS lat,
                   coalesce(o.lon, p.lon) AS lon
            FROM own o LEFT JOIN own p ON p.stop_id = o.parent
            WHERE coalesce(o.lat, p.lat) IS NOT NULL
              AND coalesce(o.lon, p.lon) IS NOT NULL
            """
        )
        con.execute(
            f"""
            CREATE TEMP TABLE _sd_need AS
            SELECT CAST(t."trip_id" AS VARCHAR) AS trip_id
            FROM {trips_rel} t
            LEFT JOIN _sd_shapes sh ON sh.shape_id = {shape_id}
            WHERE NOT coalesce(sh.span > 0 AND sh.length_m > 0, false)
            """
        )
        n = _batches(con, stop_times)
        for k in range(n):
            con.execute(
                f"""
                INSERT INTO _sd_chains
                WITH calls AS (
                    SELECT st.trip_id, st.seq, st.d, p.lat, p.lon
                    FROM (
                        SELECT CAST("trip_id" AS VARCHAR) AS trip_id,
                               CAST("stop_id" AS VARCHAR) AS stop_id,
                               TRY_CAST("stop_sequence" AS BIGINT) AS seq,
                               TRY_CAST("shape_dist_traveled" AS DOUBLE) AS d
                        FROM read_parquet('{_sql_text(stop_times)}')
                        WHERE hash(CAST("trip_id" AS VARCHAR)) % {n} = {k}
                    ) st
                    SEMI JOIN _sd_need USING (trip_id)
                    JOIN _sd_placed p USING (stop_id)
                    WHERE st.seq IS NOT NULL
                )
                SELECT trip_id, sum(hop), max(d) - min(d)
                FROM (
                    SELECT *, _hav_m(lag(lat) OVER w, lag(lon) OVER w, lat, lon) AS hop
                    FROM calls
                    WINDOW w AS (PARTITION BY trip_id ORDER BY seq)
                )
                GROUP BY trip_id
                """
            )

    # Metres measured per distance given: the shape's own, else the median of
    # its trips'; a trip without a shape its own. Then the unit nearest it.
    units = ", ".join(f"('{u}', {m})" for u, m in METRES_PER_UNIT.items())
    con.execute(
        f"""
        CREATE TEMP TABLE _sd_units AS
        WITH units AS (
            SELECT unit, CAST(m AS DOUBLE) AS m FROM (VALUES {units}) v(unit, m)
        ),
        by_chain AS (
            SELECT coalesce({shape_id}, {_OWN_KEY}) AS key,
                   median(c.chain_m / c.span) AS ratio
            FROM {trips_rel} t JOIN _sd_chains c
                 ON c.trip_id = CAST(t."trip_id" AS VARCHAR)
            WHERE c.span > 0 AND c.chain_m > 0
            GROUP BY ALL
        ),
        by_shape AS (
            SELECT shape_id AS key, length_m / span AS ratio
            FROM _sd_shapes WHERE span > 0 AND length_m > 0
        ),
        measured AS (
            SELECT key, coalesce(s.ratio, c.ratio) AS ratio, s.ratio IS NOT NULL AS own
            FROM by_shape s FULL JOIN by_chain c USING (key)
        ),
        nearest AS (
            SELECT key, arg_min(u.m, abs(ln(ratio / u.m))) AS factor,
                   min(abs(ln(ratio / u.m))) AS off
            FROM measured JOIN units u ON own OR u.unit IN ('m', 'km')
            GROUP BY key
        )
        SELECT key, factor FROM nearest
        WHERE off <= ln({WITHIN}) AND factor <> 1
        """
    )
    # One row per trip, however often the feed lists it: the stop times are
    # joined to it, and a second row would write them twice.
    con.execute(
        f"""
        CREATE TEMP TABLE _sd_trips AS
        SELECT CAST(t."trip_id" AS VARCHAR) AS key, any_value(u.factor) AS factor
        FROM {trips_rel} t
        JOIN _sd_units u ON u.key = coalesce({shape_id}, {_OWN_KEY})
        GROUP BY 1
        """
    )


def _rewrite(con: "DuckDBPyConnection", path: str, key: str, factors: str) -> str:
    """``path`` again next to it, its ``shape_dist_traveled`` times its key's
    factor in ``factors`` (``key``, ``factor``) where it has one; returns where."""
    tmp = f"{path}.metres.parquet"
    src = f"read_parquet('{_sql_text(path)}')"
    # A table stored as text stays text; any number becomes DOUBLE, as a
    # narrower type (a DECIMAL(4,3)) need not hold the value in metres.
    (dtype,) = con.execute(
        f'SELECT any_value(typeof("shape_dist_traveled")) FROM {src}'
    ).fetchone()
    dtype = "VARCHAR" if dtype == "VARCHAR" else "DOUBLE"
    copy = f"""
        COPY (
            SELECT x.* REPLACE (
                CASE WHEN f.factor IS NULL THEN x."shape_dist_traveled"
                     ELSE CAST(round(TRY_CAST(x."shape_dist_traveled" AS DOUBLE) * f.factor,
                                     {_DECIMALS}) AS {dtype})
                END AS "shape_dist_traveled")
            FROM {src} x LEFT JOIN {factors} f ON f.key = CAST(x."{key}" AS VARCHAR)
        ) TO '{_sql_text(tmp)}' {parquet_copy_options()}
    """
    try:
        con.execute(copy)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return tmp
