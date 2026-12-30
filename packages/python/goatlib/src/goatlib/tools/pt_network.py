"""What every transit tool shares about the public transport network it reads.

The field that asks which bundle, the field that asks which date to route on,
and the step that hands the bundle's timetable and linkage to the analysis
params. Each tool used to carry its own copy of all three.

For the tools that count departures (trip count, ÖV-Güteklassen), the GTFS
tables they count from: a bundle's own, or the default network's cut to the
area and the date (``gtfs_tables_for_count``).
"""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
from pydantic import Field

from goatlib.analysis.accessibility.base import active_services_sql
from goatlib.analysis.pt_time import default_network_day, parse_pt_date
from goatlib.analysis.schemas.pt_network import PTNetworkOverride
from goatlib.analysis.schemas.ui import ui_field
from goatlib.bundles.artifacts.base import ArtifactSource
from goatlib.bundles.artifacts.gtfs import fetch_pt_linkage, fetch_pt_timetable
from goatlib.bundles.importers.base import bound_duckdb
from goatlib.bundles.importers.pt_network.store import read_store, tables_dir
from goatlib.bundles.importers.pt_network.typical_days import (
    KINDS,
    WINDOW_DAYS,
    create_day_trips,
    create_typical_days,
    feed_span,
    kind_of,
    reference_dates,
    window_around,
)
from goatlib.io.config import parquet_copy_options
from goatlib.io.fetch.pt_network import on_lines


def pt_date_field(field_order: int) -> Any:
    """The date to route on, for a bundle whose timetable the default network's
    days do not fall inside.

    Replaces the weekday choice, which only means anything for the default
    network, so it is shown exactly when a bundle is chosen. Bounded by the
    window the chosen bundle's timetable was built for: outside it every
    journey comes back "no service".
    """
    return Field(
        default=None,
        description=(
            "Date to route on (YYYY-MM-DD). For an uploaded public-transport "
            "bundle, whose timetable covers the window its feed declares."
        ),
        json_schema_extra=ui_field(
            section="configuration",
            field_order=field_order,
            label_key="pt_date",
            widget="date-picker",
            visible_when={
                "$and": [
                    {"routing_mode": "pt"},
                    {"_pt_network_bundle_id_is_custom": True},
                ]
            },
            widget_options={
                "bounds_from": "pt_network_bundle_id",
                "bounds_artifact": "pt_network_graph",
            },
        ),
    )


def pt_network_bundle_field(field_order: int) -> Any:
    """The PT bundle to route on, for a tool that reads access and egress legs
    out of the bundle's stop-to-street linkage.

    Restricted to bundles whose linkage is built: the timetable alone is not
    enough for such a tool.
    """
    return Field(
        default=None,
        description=(
            "The public transport network used for routing: the default "
            "network, or a public transport bundle added to this project."
        ),
        json_schema_extra=ui_field(
            section="pt_network",
            field_order=field_order,
            label_key="pt_network_bundle_id",
            widget="bundle-selector",
            visible_when={
                "$and": [
                    {"routing_mode": {"$eq": "pt"}},
                    {"_project_has_pt_network_bundle": True},
                ]
            },
            widget_options={
                "bundle_type": "pt_network_gtfs",
                "artifact_kind": "pt_network_linkage",
            },
        ),
    )


#: The feed tables a departure count is computed from. `calendar` and
#: `calendar_dates` are conditionally required by GTFS — a feed states its
#: service in one, the other, or both — so each is fetched only if the bundle
#: holds it, and the date logic copes with either being absent.
GTFS_COUNT_ROLES = ("stops", "stop_times", "trips", "routes")
GTFS_SERVICE_ROLES = ("calendar", "calendar_dates")


def fetch_gtfs_tables(
    source: Any,
    bundle_id: str,
    user_id: str,
) -> "dict[str, str]":
    """A bundle's GTFS tables as parquet, by role.

    The tables as the feed published them — this is not an artifact, so nothing
    has to have been built for it to work. Roles the bundle does not hold are
    simply absent from the result; the caller decides which of those it can do
    without.

    Raises ``ValueError`` naming what is missing when a table the count cannot
    be computed without is not there, rather than returning a set of paths that
    fails later inside SQL.
    """
    layers = source.resolve_bundle_layers(bundle_id)
    missing = [role for role in GTFS_COUNT_ROLES if role not in layers]
    if missing:
        raise ValueError(
            "This public transport bundle is missing the GTFS table(s) "
            + ", ".join(missing)
            + ". Re-import the feed to use it here."
        )
    if not any(role in layers for role in GTFS_SERVICE_ROLES):
        raise ValueError(
            "This public transport bundle states no service days: it holds "
            "neither calendar nor calendar_dates. Re-import the feed to use it "
            "here."
        )

    paths: dict[str, str] = {}
    for role in (*GTFS_COUNT_ROLES, *GTFS_SERVICE_ROLES):
        layer_id = layers.get(role)
        if layer_id:
            paths[role] = str(
                source.export_layer_to_parquet(layer_id=layer_id, user_id=user_id)
            )
    return paths


def cut_network_tables(
    tables: "str | Path",
    reference_area_path: "str | Path",
    service_date: str,
    workdir: "str | Path",
    kind: "str | None" = None,
) -> "dict[str, str]":
    """The default network's GTFS tables (``pt_network/gtfs_tables``), cut to
    what a count in ``reference_area_path`` on ``service_date`` reads, as
    parquet by role: the shape ``fetch_gtfs_tables`` gives a bundle's.

    A station with a platform in the area keeps all its platforms, those
    outside it too: an area's edge can run between a station's platforms,
    and both counts take a station whole (14 Dec 2026).

    With ``kind`` (weekday, saturday, sunday) and tables that name typical
    days, each line's trips are those of its own typical date of that kind
    (``typical_days.parquet``), as the old shipped ``stop_times_optimized``
    counted each line on its usual day: one date is atypical somewhere (a
    holiday, a timetable change). A line without a date of that kind does
    not run on it and keeps no trips. The trips kept are then stated as
    running on ``service_date``.

    The network is a continent's: read whole, the count joins hundreds of
    millions of stop times to every trip and route. So the cut goes first,
    smallest table first: the area's stops (and their stations) and the date's
    services, then only their stop times, each with the calls around it on its
    trip that ÖV-Güteklassen reads (and those calls' stops), and only the
    trips and routes those name. Services are resolved to the date here, so
    what is returned states them as added on it (``calendar_dates``),
    whichever calendar file the network used. Indexed tables
    (``store.index_store``) are read only in the row groups of the area's
    lines.
    """
    info = read_store(tables)
    raw = {t["role"]: t["path"] for t in info["tables"]}
    src = {role: path.replace("'", "''") for role, path in raw.items()}
    missing = [r for r in ("stops", "stop_times", "trips", "routes") if r not in src]
    if missing:
        raise ValueError(
            "This server's public transport network lacks the GTFS table(s) "
            + ", ".join(missing)
            + ". Its base data needs updating (sync_base_data)."
        )
    out = Path(workdir) / "network_tables"
    out.mkdir(parents=True, exist_ok=True)
    area = str(reference_area_path).replace("'", "''")
    day = datetime.strptime(service_date, "%Y-%m-%d").date().strftime("%Y%m%d")
    active = active_services_sql(
        service_date, src.get("calendar"), src.get("calendar_dates")
    )
    con = bound_duckdb(duckdb.connect(), str(out))
    try:
        stop_time_columns = {
            r[0]
            for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{src['stop_times']}')"
            ).fetchall()
        }
        if "stop_sequence" not in stop_time_columns:
            raise ValueError(
                "This server's public transport network lacks stop_sequence in "
                "its stop times. Its base data needs updating (sync_base_data)."
            )
        con.execute("INSTALL spatial; LOAD spatial;")
        # The area's geometry column, by type: GeoParquet reads as GEOMETRY,
        # a plain parquet holds it as WKB.
        columns = con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{area}')"
        ).fetchall()
        geometry = next(
            (f'"{n}"' for n, t, *_ in columns if str(t).upper().startswith("GEOMETRY")),
            None,
        ) or next(
            (
                f'ST_GeomFromWKB("{n}")'
                for n, *_ in columns
                if n in ("geometry", "geom")
            ),
            None,
        )
        if geometry is None:
            raise ValueError("The reference area has no geometry.")
        area_wkb, west, south, east, north = con.execute(f"""
            SELECT CAST(ST_AsWKB(geom) AS BLOB),
                   ST_XMin(box), ST_YMin(box), ST_XMax(box), ST_YMax(box)
            FROM (SELECT ST_Union_Agg({geometry}) AS geom,
                         ST_Extent_Agg({geometry}) AS box
                  FROM read_parquet('{area}'))
        """).fetchone()
        # The area's stops: by their coordinates' box first, which the stops'
        # row groups skip on, then by the area itself. The area goes in as a
        # parameter, not as a joined table: a join copies its geometry onto
        # every candidate stop, which a state's detailed outline can take
        # over the connection's memory limit.
        con.execute(
            f"""
            CREATE TEMP TABLE area_stops AS
            SELECT s.* FROM read_parquet('{src["stops"]}') s
            WHERE CAST(s.stop_lon AS DOUBLE) BETWEEN $west AND $east
              AND CAST(s.stop_lat AS DOUBLE) BETWEEN $south AND $north
              AND ST_Intersects(
                  ST_Point(CAST(s.stop_lon AS DOUBLE), CAST(s.stop_lat AS DOUBLE)),
                  ST_GeomFromWKB($area))
        """,
            {
                "west": west,
                "south": south,
                "east": east,
                "north": north,
                "area": area_wkb,
            },
        )

        # The network's stops matching `cond`, which reads only their ids: the
        # stops lie in no order a lookup by id skips on, so the matching
        # rows are found reading the two id columns, and only they are read
        # whole (reading every stop whole costs most of a lookup).
        def stops_where(cond: str) -> str:
            return f"""
                SELECT * EXCLUDE (file_row_number)
                FROM read_parquet('{src["stops"]}', file_row_number = true)
                WHERE file_row_number IN (
                    SELECT file_row_number
                    FROM read_parquet('{src["stops"]}', file_row_number = true) s
                    WHERE {cond}
                      AND NOT EXISTS (
                          SELECT 1 FROM area_stops a WHERE a.stop_id = s.stop_id))
            """

        stations = """SELECT parent_station FROM area_stops
                      WHERE coalesce(CAST(parent_station AS VARCHAR), '') <> ''"""
        # And their stations, which name a stop's results and place them (a
        # station can lie just outside the area its platforms are in).
        con.execute(
            f"INSERT INTO area_stops {stops_where(f's.stop_id IN ({stations})')}"
        )
        # Those stations' other platforms, wherever they lie.
        con.execute(
            f"INSERT INTO area_stops {stops_where(f's.parent_station IN ({stations})')}"
        )
        typical = (info.get("typical_days") or {}).get("file")
        index = info["index"]
        if kind and typical:
            # Each line's trips on its own typical date of the kind
            # (`typical_days`), of the lines at the area's stops where the
            # index says which those are.
            create_day_trips(
                con,
                typical_days="read_parquet('{}')".format(
                    str(Path(tables) / typical).replace("'", "''")
                ),
                trips=raw["trips"],
                calendar=raw.get("calendar"),
                calendar_dates=raw.get("calendar_dates"),
                kind=kind,
                routes=(
                    f"""SELECT route_id FROM read_parquet('{index["stop_lines"]}')
                        WHERE stop_id IN (SELECT stop_id FROM area_stops)"""
                    if index
                    else None
                ),
            )
        else:
            con.execute(f"""
                CREATE TEMP TABLE day_trips AS
                SELECT trip_id, route_id, service_id FROM read_parquet('{src["trips"]}')
                WHERE service_id IN ({active})
            """)
        stop_times = f"read_parquet('{src['stop_times']}')"
        if index:
            # Indexed tables: only the row groups of the lines at the area's
            # stops are read, instead of every stop time of the network.
            stop_times = on_lines(
                con,
                stop_times,
                "line_numbers",
                f"""SELECT route_id FROM read_parquet('{index["stop_lines"]}')
                    WHERE stop_id IN (SELECT stop_id FROM area_stops)""",
                index,
            )
        con.execute(f"""
            CREATE TEMP TABLE kept_trips AS SELECT * FROM day_trips
            WHERE trip_id IN (
                SELECT trip_id FROM {stop_times}
                WHERE stop_id IN (SELECT stop_id FROM area_stops))
        """)
        # Their calls in the area, and the calls around each on its trip,
        # inside the area or not: ÖV-Güteklassen reads the way a line serves
        # a stop from the calls just before and just after it. Calls as the
        # count's `gtfs_stop_times` has them: with an arrival time, at a stop
        # a vehicle stops at, in stop_sequence order. A feed can give calls
        # the same stop_sequence, which the rule puts in order by distance
        # from the calls at the sequence before; so the calls kept are whole
        # sequences (r, their rank), from two before a call in the area to
        # one after it.
        con.execute(f"""
            CREATE TEMP TABLE trip_calls AS
            SELECT trip_id, stop_id, arrival_time, stop_sequence FROM {stop_times}
            WHERE trip_id IN (SELECT trip_id FROM kept_trips)
              AND arrival_time IS NOT NULL
        """)
        con.execute(f"""
            CREATE TEMP TABLE call_stops AS
            SELECT * FROM read_parquet('{src["stops"]}')
            WHERE stop_id IN (SELECT stop_id FROM trip_calls)
              AND stop_lat IS NOT NULL AND stop_lon IS NOT NULL
              AND (location_type IS NULL
                   OR CAST(location_type AS VARCHAR) IN ('0', ''))
        """)
        con.execute("""
            CREATE TEMP TABLE area_stop_times AS
            SELECT trip_id, stop_id, arrival_time, stop_sequence FROM (
                SELECT *, bool_or(here) OVER (
                    PARTITION BY trip_id ORDER BY r
                    RANGE BETWEEN 1 PRECEDING AND 2 FOLLOWING) AS kept
                FROM (SELECT c.*,
                             c.stop_id IN (SELECT stop_id FROM area_stops) AS here,
                             dense_rank() OVER (
                                 PARTITION BY trip_id ORDER BY stop_sequence) AS r
                      FROM trip_calls c SEMI JOIN call_stops s USING (stop_id))
            )
            WHERE kept
        """)
        written = {
            "stops": """SELECT * FROM area_stops UNION ALL
                        SELECT * FROM call_stops
                        WHERE stop_id IN (SELECT stop_id FROM area_stop_times)
                          AND stop_id NOT IN (SELECT stop_id FROM area_stops)""",
            "stop_times": "SELECT * FROM area_stop_times",
            "trips": "SELECT * FROM kept_trips",
            "routes": f"""SELECT route_id, route_type FROM read_parquet('{src["routes"]}')
                          WHERE route_id IN (SELECT route_id FROM kept_trips)""",
            "calendar_dates": f"""SELECT DISTINCT service_id, '{day}' AS date,
                                         1 AS exception_type FROM kept_trips""",
        }
        paths: dict[str, str] = {}
        for role, query in written.items():
            path = out / f"{role}.parquet"
            con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
            paths[role] = str(path)
        return paths
    finally:
        con.close()


def gtfs_tables_for_count(
    source: Any,
    *,
    bundle_id: "str | None",
    user_id: str,
    weekday: Any,
    reference_area_path: "str | Path",
    pt_network_base_path: str,
    workdir: "str | Path",
    today: "date | None" = None,
) -> "tuple[dict[str, str], str]":
    """The GTFS tables a count reads, by role, and the date it counts on.

    Any network is counted on a kind of day: each line on its own typical date
    of that kind (``typical_days``), stated as one date. The default network's
    typical days come with its build, cut to the area
    (``cut_network_tables``); a bundle's are worked out here.
    """
    kind = str(getattr(weekday, "value", weekday))
    if kind not in KINDS:
        kind = "weekday"
    if bundle_id:
        tables = fetch_gtfs_tables(source, bundle_id, user_id)
        return bundle_typical_day_tables(tables, kind, workdir, today=today)
    date_of_kind = default_network_day(kind, pt_network_base_path).isoformat()
    tables = cut_network_tables(
        tables_dir(pt_network_base_path).resolve(),
        reference_area_path,
        date_of_kind,
        workdir,
        kind=kind,
    )
    return tables, date_of_kind


def bundle_typical_day_tables(
    tables: "dict[str, str]",
    kind: str,
    workdir: "str | Path",
    today: "date | None" = None,
) -> "tuple[dict[str, str], str]":
    """A bundle's tables for a kind of day: each line's trips on its own
    typical date of the kind, stated as running on one date.

    The typical days are read from four weeks around today inside the feed's
    span (``typical_days.window_around``), by the rule the default network's
    build uses (``typical_days``), guarded by the bundle's reference date of
    the kind as the network's by its own (``typical_days.reference_dates``).
    That date is the one stated: the trips are stated as running on it as the
    default network's cut states them, through ``calendar_dates``, so the count
    reads them as that date's service.
    """
    out = Path(workdir) / "typical_day_tables"
    out.mkdir(parents=True, exist_ok=True)
    con = bound_duckdb(duckdb.connect(), str(out))
    try:
        calendar, calendar_dates = tables.get("calendar"), tables.get("calendar_dates")
        span = feed_span(con, calendar=calendar, calendar_dates=calendar_dates)
        if span is None:
            raise ValueError(
                "This public transport bundle states no service days, so it has "
                "no typical days to count on."
            )
        start, days = window_around(*span, today or date.today(), WINDOW_DAYS)
        feed = {
            "trips": tables["trips"],
            "calendar": calendar,
            "calendar_dates": calendar_dates,
            "start": start,
            "days": days,
        }
        # A kind no line runs on keeps no trips, and counts none, as on the
        # default network: stated as the window's first day of the kind.
        stated = reference_dates(con, **feed).get(kind) or next(
            day
            for day in (start + timedelta(days=offset) for offset in range(days))
            if kind_of(day) == kind
        )
        create_typical_days(con, **feed, reference_dates={kind: stated})
        create_day_trips(
            con,
            typical_days="typical_days",
            trips=tables["trips"],
            calendar=calendar,
            calendar_dates=calendar_dates,
            kind=kind,
        )
        trips_path = str(tables["trips"]).replace("'", "''")
        written = {
            "trips": f"""SELECT * FROM read_parquet('{trips_path}')
                         WHERE trip_id IN (SELECT trip_id FROM day_trips)""",
            "calendar_dates": f"""SELECT DISTINCT service_id,
                                         '{stated.strftime("%Y%m%d")}' AS date,
                                         1 AS exception_type FROM day_trips""",
        }
        result = {
            role: path
            for role, path in tables.items()
            if role not in ("trips", "calendar", "calendar_dates")
        }
        for role, query in written.items():
            path = out / f"{role}.parquet"
            con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
            result[role] = str(path)
        return result, stated.isoformat()
    finally:
        con.close()


def ensure_pt_date(bundle_id: "str | None", pt_date: Any) -> None:
    """Refuse a bundle run that carries no usable date.

    The date is what picks a day inside the window the feed declares. Without
    one the default network's days stand in, and those fall outside an
    uploaded feed's window — so every journey comes back "no service" and the
    run returns empty with nothing saying why.

    The form already requires the date whenever a bundle is chosen. This is the
    same rule for a caller that is not the form, stated where the run would
    otherwise go quietly wrong.
    """
    if bundle_id and parse_pt_date(pt_date) is None:
        raise ValueError(
            "A date is required when routing on an uploaded public transport "
            "bundle: its timetable covers only the window its feed declares, "
            "which the default network's days fall outside of."
        )


def apply_pt_bundle_override(
    source: ArtifactSource,
    analysis_params: PTNetworkOverride,
    bundle_id: str,
    dest_dir: str | Path,
    *,
    access_mode: str,
    egress_mode: str,
) -> None:
    """Point ``analysis_params`` at the bundle's timetable and linkage tables.

    Both legs read from the bundle's own linkage: mixing one network's
    timetable with another's tables would resolve stop indices to unrelated
    stops. The modes are the analysis layer's spelling ("walking"), which is
    what the tables are named for.
    """
    analysis_params.timetable_path = fetch_pt_timetable(source, bundle_id)
    analysis_params.access_table_path = fetch_pt_linkage(
        source, bundle_id, access_mode, dest_dir
    )
    analysis_params.egress_table_path = (
        analysis_params.access_table_path
        if egress_mode == access_mode
        else fetch_pt_linkage(source, bundle_id, egress_mode, dest_dir)
    )
