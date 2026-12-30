"""Trip count and ÖV-Güteklassen read GTFS tables for one date: a bundle's, or
the default network's cut to the area (``tools/pt_network.py``).

A small feed in the tables' own layout: two stops in the area, one outside,
and a station outside the area whose platform is in it. A weekday service, a
Saturday one, one added for a single date, and a holiday removing the
weekday service.
"""

import json
import shutil
import zipfile
from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.accessibility import (
    OevGueteklasseParams,
    OevGueteklasseStationConfig,
    OevGueteklasseTool,
)
from goatlib.analysis.accessibility.trip_count import TripCountStationTool
from goatlib.analysis.schemas.base import PTTimeWindow
from goatlib.analysis.schemas.trip_count import TripCountStationParams
from goatlib.bundles.importers import base as importers_base
from goatlib.bundles.importers.pt_network import store
from goatlib.io.config import parquet_copy_options
from goatlib.tools import pt_network
from goatlib.tools.pt_network import cut_network_tables, gtfs_tables_for_count

TUESDAY, HOLIDAY, SATURDAY = "2026-11-24", "2026-11-25", "2026-11-28"

TABLES = {
    "stops": """SELECT * FROM (VALUES
        ('S1', 'Platform 1', 48.10, 11.10, 0, 'P1'),
        ('S2', 'Corner', 48.10, 11.12, 0, NULL),
        ('S3', 'Far away', 50.00, 13.00, 0, NULL),
        ('P1', 'Station', 48.30, 11.20, 1, NULL)
    ) t(stop_id, stop_name, stop_lat, stop_lon, location_type, parent_station)""",
    "routes": """SELECT * FROM (VALUES ('R1', 3), ('R2', 2)) t(route_id, route_type)""",
    "trips": """SELECT * FROM (VALUES
        ('T1', 'R1', 'WK'), ('T2', 'R1', 'SA'), ('T3', 'R2', 'WK'), ('T4', 'R2', 'ONCE')
    ) t(trip_id, route_id, service_id)""",
    "stop_times": """SELECT trip_id, stop_id, CAST(arrival_time AS INTERVAL) AS arrival_time,
            stop_sequence
        FROM (VALUES
        ('T1', 'S1', '07:10:00', 1), ('T1', 'S2', '07:20:00', 2),
        ('T2', 'S1', '07:30:00', 1), ('T3', 'S3', '07:00:00', 1),
        ('T3', 'S1', '07:40:00', 2), ('T4', 'S2', '08:00:00', 1)
    ) t(trip_id, stop_id, arrival_time, stop_sequence)""",
    "calendar": """SELECT * FROM (VALUES
        ('WK', 1, 1, 1, 1, 1, 0, 0, DATE '2026-01-01', DATE '2026-12-31'),
        ('SA', 0, 0, 0, 0, 0, 1, 0, DATE '2026-01-01', DATE '2026-12-31')
    ) t(service_id, monday, tuesday, wednesday, thursday, friday, saturday, sunday,
        start_date, end_date)""",
    "calendar_dates": """SELECT * FROM (VALUES
        ('ONCE', DATE '2026-11-24', 1), ('WK', DATE '2026-11-25', 2)
    ) t(service_id, date, exception_type)""",
}


@pytest.fixture(scope="module")
def tables(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The feed as a network's tables: a parquet per table and info.json."""
    out = tmp_path_factory.mktemp("gtfs_tables")
    con = duckdb.connect()
    for role, query in TABLES.items():
        con.execute(f"COPY ({query}) TO '{out / role}.parquet' (FORMAT PARQUET)")
    (out / "info.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tables": [
                    {
                        "role": r,
                        "name": r,
                        "layer_type": "table",
                        "geometry_type": None,
                        "file": f"{r}.parquet",
                        "rows": 0,
                    }
                    for r in TABLES
                ],
            }
        )
    )
    return out


@pytest.fixture(scope="module")
def area(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("area") / "area.parquet"
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(
        "COPY (SELECT ST_GeomFromText('POLYGON((11 48, 11.2 48, 11.2 48.2, 11 48.2, "
        f"11 48))') AS geometry) TO '{path}' (FORMAT PARQUET)"
    )
    return path


def _ids(path: str, column: str) -> set:
    return {
        r[0]
        for r in duckdb.connect().execute(f"SELECT {column} FROM '{path}'").fetchall()
    }


def _columns(path: str) -> list:
    return [
        r[0]
        for r in duckdb.connect().execute(f"DESCRIBE SELECT * FROM '{path}'").fetchall()
    ]


def _count(paths: dict, area: Path, day: str, kind: str, out: Path) -> dict:
    """Departures 07:00-09:00 per stop, from tables named by role."""
    TripCountStationTool().run(
        TripCountStationParams(
            reference_area_path=str(area),
            stops_path=paths["stops"],
            stop_times_path=paths["stop_times"],
            trips_path=paths["trips"],
            routes_path=paths["routes"],
            calendar_path=paths.get("calendar"),
            calendar_dates_path=paths.get("calendar_dates"),
            service_date=day,
            time_window=PTTimeWindow(weekday=kind, from_time=25200, to_time=32400),
            output_path=str(out),
        )
    )
    if not out.exists():
        return {}
    rows = duckdb.connect().execute(f"SELECT stop_id, total FROM '{out}'").fetchall()
    return dict(rows)


def test_the_cut_keeps_what_a_count_in_the_area_on_the_date_reads(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    cut = cut_network_tables(tables, area, TUESDAY, tmp_path)
    # The area's stops, the station of one of them though it lies outside, and
    # the stop T3 calls at just before the area.
    assert _ids(cut["stops"], "stop_id") == {"S1", "S2", "P1", "S3"}
    # Tuesday's trips: the weekday ones and the one added for the date.
    assert _ids(cut["trips"], "trip_id") == {"T1", "T3", "T4"}
    # Their stop times in the area, and the calls either side of one: T3's
    # call far away is the stop before its call in the area.
    assert _ids(cut["stop_times"], "stop_id") == {"S1", "S2", "S3"}
    assert "stop_sequence" in _columns(cut["stop_times"])
    assert _ids(cut["routes"], "route_id") == {"R1", "R2"}
    assert _ids(cut["calendar_dates"], "service_id") == {"WK", "ONCE"}


def test_tables_without_stop_sequence_are_told_to_update(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    """Stop times without stop_sequence: refused with what to do, not a failure
    inside SQL."""
    old = tmp_path / "old_tables"
    shutil.copytree(tables, old)
    path = old / "stop_times.parquet"
    duckdb.connect().execute(
        f"COPY (SELECT * EXCLUDE (stop_sequence) FROM read_parquet('{path}')) "
        f"TO '{old / 'tmp.parquet'}' (FORMAT PARQUET)"
    )
    (old / "tmp.parquet").replace(path)
    with pytest.raises(ValueError, match=r"stop_sequence.*sync_base_data"):
        cut_network_tables(old, area, TUESDAY, tmp_path / "cut")


def test_a_detailed_outline_is_cut_within_the_memory_limit(
    tables: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A country's outline over a continent's stops: joined to the stops, its
    geometry is copied onto every candidate and passes the limit."""
    network, area = tmp_path / "network", tmp_path / "area.parquet"
    shutil.copytree(tables, network)
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(f"""
        COPY (SELECT ST_Buffer(ST_Point(11.1, 48.1), 0.1, 5000) AS geometry)
        TO '{area}' (FORMAT PARQUET)
    """)
    con.execute(f"""
        COPY ({TABLES["stops"]} UNION ALL
              SELECT 'X' || i, 'Stop', 48.0 + (i % 200) / 1000, 11.0 + (i // 200) / 1000,
                     0, NULL
              FROM range(40000) t(i))
        TO '{network / "stops.parquet"}' (FORMAT PARQUET)
    """)
    inside = con.execute(f"""
        SELECT count(*) FROM '{network / "stops.parquet"}'
        WHERE (stop_lon - 11.1) ** 2 + (stop_lat - 48.1) ** 2 < 0.0999 ** 2
    """).fetchone()[0]

    monkeypatch.setattr(importers_base, "DUCKDB_MEMORY_LIMIT", "250MB")
    cut = cut_network_tables(network, area, TUESDAY, tmp_path / "cut")

    stops = _ids(cut["stops"], "stop_id")
    assert {"S1", "S2", "P1"} <= stops
    assert inside <= len(stops) <= inside * 1.01


def test_a_date_the_feed_removes_keeps_no_trip(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    cut = cut_network_tables(tables, area, HOLIDAY, tmp_path)
    assert _ids(cut["trips"], "trip_id") == set()


def test_a_count_from_the_cut_is_the_count_from_the_whole_tables(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    whole = {role: str(tables / f"{role}.parquet") for role in TABLES}
    cut = cut_network_tables(tables, area, TUESDAY, tmp_path / "cut")
    expected = _count(whole, area, TUESDAY, "weekday", tmp_path / "whole.parquet")
    assert expected == {"S1": 2, "S2": 2}
    assert _count(cut, area, TUESDAY, "weekday", tmp_path / "cut.parquet") == expected


def test_the_date_decides_whatever_kind_of_day_the_window_names(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    whole = {role: str(tables / f"{role}.parquet") for role in TABLES}
    # The tools send the window's kind of day from a field a picked date
    # hides: a Saturday is counted as Saturday whatever it says.
    for kind in ("weekday", "saturday", "sunday"):
        assert _count(whole, area, SATURDAY, kind, tmp_path / f"{kind}.parquet") == {
            "S1": 1
        }


def _network_stating(tables: Path, tmp_path: Path, **stated) -> str:
    """The tables as a network whose info.json also states ``stated``; the
    path of its timetable."""
    out = tmp_path / "pt_network" / "gtfs_tables"
    shutil.copytree(tables, out)
    info = json.loads((out / "info.json").read_text())
    (out / "info.json").write_text(json.dumps({**info, **stated}))
    return str(out.parent / "gtfs.bin")


def _default_network_count(network: str, kind: str, area: Path, out: Path) -> tuple:
    return gtfs_tables_for_count(
        None,
        bundle_id=None,
        user_id="u",
        weekday=kind,
        reference_area_path=area,
        pt_network_base_path=network,
        workdir=out / "work",
    )


def test_a_network_without_typical_days_is_counted_on_its_windows_day(
    tables: Path, area: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first Saturday of the window its timetable covers, all lines on it."""
    monkeypatch.setattr(
        pt_network, "fetch_gtfs_tables", lambda *a: pytest.fail("not a bundle")
    )
    network = _network_stating(
        tables, tmp_path, service_window={"start": TUESDAY, "days": 7}
    )
    paths, day = _default_network_count(network, "saturday", area, tmp_path)
    assert day == SATURDAY
    assert _ids(paths["trips"], "trip_id") == {"T2"}


def test_a_network_naming_no_day_is_not_counted(
    tables: Path, area: Path, tmp_path: Path
) -> None:
    """Neither typical days nor a window: no date is made up for it."""
    network = _network_stating(tables, tmp_path)
    with pytest.raises(ValueError, match="names no date"):
        _default_network_count(network, "saturday", area, tmp_path)


#: Each line's typical day per kind, as a network build writes them: R1 on the
#: Tuesday and the Saturday; R2 on the Tuesday, and no Saturday or Sunday (it
#: does not run then). The network's weekday is the holiday, on which the
#: feed removes the weekday service (WK): a line keeps its own day.
TYPICAL_DAYS = """SELECT route_id, kind, CAST(date AS DATE) AS date FROM (VALUES
    ('R1', 'weekday', '2026-11-24'), ('R1', 'saturday', '2026-11-28'),
    ('R2', 'weekday', '2026-11-24')
) t(route_id, kind, date)"""


@pytest.fixture
def typical_network(tables: Path, tmp_path: Path) -> str:
    """The tables, with typical days; the timetable path next to them."""
    out = tmp_path / "pt_network" / "gtfs_tables"
    out.mkdir(parents=True)
    for role in TABLES:
        (out / f"{role}.parquet").symlink_to(tables / f"{role}.parquet")
    duckdb.connect().execute(
        f"COPY ({TYPICAL_DAYS}) TO '{out / 'typical_days.parquet'}' (FORMAT PARQUET)"
    )
    info = json.loads((tables / "info.json").read_text())
    info["typical_days"] = {
        "file": "typical_days.parquet",
        "weekday": HOLIDAY,
        "saturday": SATURDAY,
        "sunday": "2026-11-29",
    }
    (out / "info.json").write_text(json.dumps(info))
    return str(out.parent / "gtfs.bin")


def _default_count(network: str, kind: str, area: Path, out: Path) -> tuple:
    paths, day = gtfs_tables_for_count(
        None,
        bundle_id=None,
        user_id="u",
        weekday=kind,
        reference_area_path=area,
        pt_network_base_path=network,
        workdir=out / "work",
    )
    return paths, day, _count(paths, area, day, kind, out / "count.parquet")


def test_each_line_is_counted_on_its_own_typical_day(
    typical_network: str, area: Path, tmp_path: Path
) -> None:
    """The network's weekday is a holiday that removes the weekday service;
    each line still counts the trips of its own typical day (T4 runs only on
    R2's), stated as running on the network's weekday."""
    paths, day, counts = _default_count(typical_network, "weekday", area, tmp_path)
    assert day == HOLIDAY
    assert _ids(paths["trips"], "trip_id") == {"T1", "T3", "T4"}
    assert counts == {"S1": 2, "S2": 2}


def test_a_line_without_a_day_of_the_kind_counts_nothing(
    typical_network: str, area: Path, tmp_path: Path
) -> None:
    """R2 has no Saturday: only R1's Saturday trip is counted. No line has a
    Sunday: the count is empty, not an error."""
    paths, day, counts = _default_count(typical_network, "saturday", area, tmp_path)
    assert (day, _ids(paths["trips"], "trip_id"), counts) == (
        SATURDAY,
        {"T2"},
        {"S1": 1},
    )
    paths, day, counts = _default_count(
        typical_network, "sunday", area, tmp_path / "sun"
    )
    assert (day, _ids(paths["trips"], "trip_id"), counts) == ("2026-11-29", set(), {})


def _bundle_tables(tables: Path) -> dict:
    return {role: str(tables / f"{role}.parquet") for role in TABLES}


def test_a_day_type_counts_each_line_of_a_bundle_on_its_typical_day(
    tables: Path, area: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four weeks from Monday 23 Nov: R1 runs one weekday trip, R2 one, plus a
    second on Tuesday 24 Nov only, so neither line's typical weekday is that
    Tuesday's and its one-off trip is not counted. Wednesday's holiday leaves
    both lines out on that date, not on their typical one."""
    monkeypatch.setattr(
        pt_network,
        "fetch_gtfs_tables",
        lambda source, bundle, user: _bundle_tables(tables),
    )
    from datetime import date

    def count(kind: str) -> tuple[dict, str]:
        return gtfs_tables_for_count(
            None,
            bundle_id="b1",
            user_id="u",
            weekday=kind,
            reference_area_path="unused",
            pt_network_base_path="unused",
            workdir=tmp_path / kind,
            today=date(2026, 11, 23),
        )

    con = duckdb.connect()
    paths, day = count("weekday")
    assert day == "2026-11-23"
    trips = con.execute(
        f"SELECT trip_id FROM read_parquet('{paths['trips']}') ORDER BY 1"
    ).fetchall()
    assert trips == [("T1",), ("T3",)]
    # The trips are stated as running on that date, so a count reads them so.
    assert con.execute(
        f"SELECT DISTINCT service_id, date FROM read_parquet('{paths['calendar_dates']}')"
    ).fetchall() == [("WK", "20261123")]
    assert "calendar" not in paths and paths["stops"].endswith("stops.parquet")
    # And counted so, end to end: T1 at S1 and S2, T3 at S1 (its first stop
    # is outside the area).
    assert _count(paths, area, day, "weekday", tmp_path / "weekday.parquet") == {
        "S1": 2,
        "S2": 1,
    }

    paths, day = count("saturday")
    assert day == "2026-11-28"
    assert con.execute(
        f"SELECT trip_id FROM read_parquet('{paths['trips']}')"
    ).fetchall() == [("T2",)]
    # No line runs on a Sunday: no trips, as on the default network, on the
    # window's first Sunday.
    paths, day = count("sunday")
    assert day == "2026-11-29"
    assert _ids(paths["trips"], "trip_id") == set()


def test_a_bundle_with_calendar_dates_only_is_counted(
    tables: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GTFS asks for one of the two calendars: a feed stating its service
    days in calendar_dates alone (as DB's and SNCF's do) has a span and
    typical days too."""
    con = duckdb.connect()
    dates = tmp_path / "calendar_dates.parquet"
    con.execute(f"""COPY (
        SELECT 'WK' AS service_id, strftime(d, '%Y%m%d') AS date, 1 AS exception_type
        FROM range(DATE '2026-11-23', DATE '2026-12-21', INTERVAL 1 DAY) r(d)
        WHERE dayofweek(d) BETWEEN 1 AND 5
    ) TO '{dates}' (FORMAT PARQUET)""")
    bundle = {
        role: path
        for role, path in _bundle_tables(tables).items()
        if role not in ("calendar", "calendar_dates")
    }
    bundle["calendar_dates"] = str(dates)
    monkeypatch.setattr(pt_network, "fetch_gtfs_tables", lambda source, b, user: bundle)
    from datetime import date

    paths, day = gtfs_tables_for_count(
        None,
        bundle_id="b1",
        user_id="u",
        weekday="weekday",
        reference_area_path="unused",
        pt_network_base_path="unused",
        workdir=tmp_path / "work",
        today=date(2026, 11, 23),
    )
    assert day == "2026-11-23"
    assert _ids(paths["trips"], "trip_id") == {"T1", "T3"}


# The area's edge. Lines in the area (lon 11.0-11.2, lat 48.0-48.2) whose
# trips come from or go on to stops outside it, each running every 10 minutes
# each way it runs: ÖV-Güteklassen reads a line's directions at a stop from
# the stops just before and just after each call (whether they cross, head
# against each other, or mirror another line's), so every stop of each line
# reads 10 minutes unless stated otherwise, from the whole feed and from the cut alike.
EDGE_STOPS = {
    # name: (lon, lat); "+" marks a stop in the area, "#" a station
    # Line E1, both ways through M, whose stops either side are outside.
    "A": (10.95, 48.10),
    "M+": (11.10, 48.10),
    "B": (11.25, 48.10),
    # Line E2, both ways, E's next stop east outside.
    "C+": (11.05, 48.15),
    "E+": (11.19, 48.15),
    "F": (11.25, 48.15),
    # Line E3, one way only, H's next stop outside.
    "G+": (11.05, 48.05),
    "H+": (11.19, 48.05),
    "I": (11.25, 48.05),
    # Line E4 ends at K coming from outside, and starts there going back.
    "J": (10.95, 48.12),
    "K+": (11.02, 48.12),
    # Line E5 only ends at L, coming from outside.
    "LO": (10.95, 48.18),
    "L+": (11.02, 48.18),
    # Line E6, both ways through N, turning there from the west to the
    # north, the stops either side of it outside and untimed (no arrival
    # time), the timed ones beyond: read from one side only, the two ways
    # would neither cross nor head against each other.
    "W2": (10.90, 48.08),
    "W1": (10.95, 48.08),
    "N+": (11.10, 48.08),
    "U": (11.10, 48.21),
    "V": (11.10, 48.25),
    # Line E7, both ways through Q, turning there from the west to the
    # south, the stops either side of it outside and stations ("#"), which
    # no vehicle stops at, the stops beyond them.
    "Y2": (10.90, 48.03),
    "Y1#": (10.95, 48.03),
    "Q+": (11.10, 48.03),
    "Z1#": (11.10, 47.98),
    "Z2": (11.10, 47.95),
    # Line E8, one way through S, three stops before it and two after, and
    # as often short trips from O2 to O4: trips the whole tables tell apart
    # but whose calls in the cut are alike. One direction, 24 trips.
    "O3": (10.80, 48.165),
    "O2": (10.88, 48.165),
    "O1": (10.95, 48.165),
    "S+": (11.10, 48.165),
    "O4": (11.25, 48.165),
    "O5": (11.32, 48.165),
    # Line E9, through TM north-westwards on two branches, all its other
    # stops outside. One comes from T1B, after two stops sharing a
    # stop_sequence (T1A and T1B), the rule putting T1A first as the nearer
    # to T0, the stop before them; the other comes from T3, and its stop
    # after TM, XB, is across the street from T1A. The branches neither
    # cross nor head against each other: one direction, 24 trips, 5 minutes.
    # With T1A read as the stop before TM (the pair ordered without T0, by
    # distance from TM) XB would be across the street from it: two.
    "T0": (10.96, 48.01),
    "T1A": (10.984, 48.02),
    "T1B": (11.02, 47.98),
    "TM+": (11.02, 48.02),
    "T2": (10.96, 48.04),
    "T3": (11.065, 47.98),
    "XB": (10.9841, 48.0201),
    # Line E10, both ways through station D, whose two platforms are on
    # different streets about 450 m apart, as are the stops either side, outside:
    # no stop is across the street from another, but the two ways head
    # against each other.
    "DWN": (10.95, 48.115),
    "DN+": (11.10, 48.115),
    "DEN": (11.25, 48.115),
    "DES": (11.25, 48.111),
    "DS+": (11.10, 48.111),
    "DWS": (10.95, 48.111),
    "D#": (11.10, 48.113),
    # Lines E11 and E12, one number per direction: each runs one way, as
    # often, over the same stops, so at R1 and R they are one line both
    # ways. E11 leaves the area after R, E12 enters it there.
    "R0": (10.95, 48.135),
    "R1+": (11.10, 48.135),
    "R+": (11.18, 48.135),
    "R2": (11.25, 48.135),
    # Bus line E13 both ways and tram line E14 one way through BT, a stop
    # without a station, its stops either side outside: each call counted
    # once, 36 trips, 24 per direction, 5 minutes.
    "BW": (10.95, 48.065),
    "BT+": (11.10, 48.065),
    "BE": (11.25, 48.065),
}
#: A stop's station, where it has one.
EDGE_PARENTS = {"DN": "D", "DS": "D"}
#: Each line's kind (GTFS route_type) where it is not a bus.
EDGE_ROUTE_TYPES = {"E14": 0}
#: Each line's ways, each as the stops its trips call at in order; "~" marks
#: an untimed call, "@n" a call's stop_sequence where it is not its place.
EDGE_LINES = {
    "E1": [["A", "M", "B"], ["B", "M", "A"]],
    "E2": [["C", "E", "F"], ["F", "E", "C"]],
    "E3": [["G", "H", "I"]],
    "E4": [["J", "K"], ["K", "J"]],
    "E5": [["LO", "L"]],
    "E6": [["W2", "~W1", "N", "~U", "V"], ["V", "~U", "N", "~W1", "W2"]],
    "E7": [["Y2", "Y1", "Q", "Z1", "Z2"], ["Z2", "Z1", "Q", "Y1", "Y2"]],
    "E8": [["O3", "O2", "O1", "S", "O4", "O5"], ["O2", "O1", "S", "O4"]],
    "E9": [["T0", "T1A", "T1B@2", "TM", "T2"], ["T3", "TM", "XB"]],
    "E10": [["DWN", "DN", "DEN"], ["DES", "DS", "DWS"]],
    "E11": [["R0", "R1", "R", "R2"]],
    "E12": [["R2", "R", "R1", "R0"]],
    "E13": [["BW", "BT", "BE"], ["BE", "BT", "BW"]],
    "E14": [["BW", "BT", "BE"]],
}
EDGE_CONFIG = {
    "groups": {"0": "B", "3": "C"},
    "time_frequency": [5, 10, 20],
    "categories": [{"B": 1, "C": 1}, {"B": 2, "C": 2}, {"B": 3, "C": 3}],
    "classification": {"1": {300: "1"}, "2": {300: "2"}, "3": {300: "3"}},
}


def _edge_feed() -> dict:
    """The edge lines as GTFS files: 12 trips each way, calling at the first
    stop in the area at 07:05, 07:15, ... and every 3 minutes on."""
    stops = "\n".join(
        f"{name.rstrip('+#')},{name.rstrip('+#')},{lat},{lon},{int(name[-1] == '#')},"
        f"{EDGE_PARENTS.get(name.rstrip('+#'), '')}"
        for name, (lon, lat) in EDGE_STOPS.items()
    )
    trips, stop_times = [], []
    for line, ways in EDGE_LINES.items():
        for w, calls in enumerate(ways):
            first = next(
                i
                for i, c in enumerate(calls)
                if c.lstrip("~").split("@")[0] + "+" in EDGE_STOPS
            )
            for k in range(12):
                trip = f"{line}_{w}_{k}"
                trips.append(f"{line},WK,{trip}")
                for i, call in enumerate(calls):
                    call, _, seq = call.partition("@")
                    t = 7 * 3600 + 300 + k * 600 + (i - first) * 180
                    clock = (
                        ""
                        if call.startswith("~")
                        else f"{t // 3600:02d}:{t // 60 % 60:02d}:00"
                    )
                    stop_times.append(
                        f"{trip},{clock},{clock},{call.lstrip('~')},{seq or i + 1}"
                    )
    return {
        "agency.txt": "agency_name,agency_url,agency_timezone\n"
        "Edge,https://edge.example,Europe/Berlin\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
        + stops
        + "\n",
        "routes.txt": "route_id,route_short_name,route_type\n"
        + "".join(
            f"{line},{line},{EDGE_ROUTE_TYPES.get(line, 3)}\n" for line in EDGE_LINES
        ),
        "trips.txt": "route_id,service_id,trip_id\n" + "\n".join(trips) + "\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        + "\n".join(stop_times)
        + "\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,"
        "saturday,sunday,start_date,end_date\nWK,1,1,1,1,1,0,0,20260101,20261231\n",
    }


@pytest.fixture(scope="module")
def edge_tables(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """The edge feed as the network's tables, indexed (``store.build_store``)
    and as schema 1 wrote them (no index): two ways the cut reads them."""
    work = tmp_path_factory.mktemp("edge")
    feed = work / "edge_gtfs.zip"
    with zipfile.ZipFile(feed, "w") as zf:
        for name, text in _edge_feed().items():
            zf.writestr(name, text)
    indexed = work / "indexed"
    store.build_store(str(feed), str(indexed))
    old = work / "schema1"
    shutil.copytree(indexed, old)
    info = json.loads((old / store.INFO_FILENAME).read_text())
    path = old / "stop_times.parquet"
    duckdb.connect().execute(
        f"COPY (SELECT * EXCLUDE ({store.LINE_NO}) FROM read_parquet('{path}')) "
        f"TO '{old / 'tmp.parquet'}' (FORMAT PARQUET)"
    )
    (old / "tmp.parquet").replace(path)
    # No shapes in the feed, so no shape numbers.
    for name in store.INDEX_FILES.values():
        (old / name).unlink(missing_ok=True)
    info.pop("index")
    (old / store.INFO_FILENAME).write_text(json.dumps({**info, "schema": 1}))
    return {"indexed": indexed, "schema1": old}


def _classes(paths: dict, area: Path, out: Path) -> dict:
    """Each station's minutes between services and its trips, ÖV-Güteklassen
    07:00-09:00."""
    OevGueteklasseTool().run(
        OevGueteklasseParams(
            reference_area_path=str(area),
            stops_path=paths["stops"],
            stop_times_path=paths["stop_times"],
            trips_path=paths["trips"],
            routes_path=paths["routes"],
            calendar_path=paths.get("calendar"),
            calendar_dates_path=paths.get("calendar_dates"),
            service_date=TUESDAY,
            time_window=PTTimeWindow(weekday="weekday", from_time=25200, to_time=32400),
            output_path=str(out / "classes.parquet"),
            stations_output_path=str(out / "stations.parquet"),
            station_config=OevGueteklasseStationConfig(**EDGE_CONFIG),
        )
    )
    rows = duckdb.connect().execute(
        f"SELECT stop_id, frequency_minutes, total_trips "
        f"FROM '{out / 'stations.parquet'}'"
    )
    return {stop: (minutes, trips) for stop, minutes, trips in rows.fetchall()}


@pytest.mark.parametrize("layout", ["indexed", "schema1"])
def test_the_cut_counts_directions_at_the_areas_edge_as_the_whole_feed(
    edge_tables: dict, area: Path, tmp_path: Path, layout: str
) -> None:
    # The whole tables, as a bundle's are counted.
    whole = {
        role: str(edge_tables["schema1"] / f"{role}.parquet")
        for role in ("stops", "stop_times", "trips", "routes", "calendar")
    }
    (tmp_path / "whole").mkdir()
    expected = _classes(whole, area, tmp_path / "whole")
    # Every stop of every line reads 10 minutes, its two directions or one,
    # but where trips add up in one direction: 5.
    assert expected == {
        "M": (10.0, 24),
        "C": (10.0, 24),
        "E": (10.0, 24),
        "G": (10.0, 12),
        "H": (10.0, 12),
        "K": (10.0, 24),
        "L": (10.0, 12),
        "N": (10.0, 24),
        "Q": (10.0, 24),
        # Long and short trips one way at S, and two branches one way at TM.
        "S": (5.0, 24),
        "TM": (5.0, 24),
        "D": (10.0, 24),
        "R1": (10.0, 24),
        "R": (10.0, 24),
        # A bus line both ways and a tram line one way at BT.
        "BT": (5.0, 36),
    }
    cut = cut_network_tables(edge_tables[layout], area, TUESDAY, tmp_path / "cut")
    # Not whole trips: the calls in the area and those the rule reads around
    # them, two stop_sequences before and one after (E8: O2, O1, S, O4).
    kept = _ids(cut["stop_times"], "stop_id")
    assert {"O2", "O1", "S", "O4"} <= kept
    assert not {"O3", "O5"} & kept
    (tmp_path / "from_cut").mkdir()
    assert _classes(cut, area, tmp_path / "from_cut") == expected
    # And trip count, which reads the same tables, counts only the area's calls.
    assert _count(cut, area, TUESDAY, "weekday", tmp_path / "tc_cut.parquet") == (
        _count(whole, area, TUESDAY, "weekday", tmp_path / "tc_whole.parquet")
    )


@pytest.fixture(scope="module")
def shapeless_areas(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Reference areas whose geometries are all empty or missing."""
    folder = tmp_path_factory.mktemp("shapeless_areas")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        areas = {}
        for name, query in {
            "empty": "SELECT ST_GeomFromText('POLYGON EMPTY') AS geometry",
            "missing": "SELECT NULL::GEOMETRY AS geometry",
            "empty and missing": "SELECT * FROM (VALUES "
            "(ST_GeomFromText('MULTIPOLYGON EMPTY')), (NULL::GEOMETRY)) t(geometry)",
        }.items():
            path = folder / f"{name.replace(' ', '_')}.parquet"
            con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
            areas[name] = path
        return areas
    finally:
        con.close()


@pytest.mark.parametrize("shapeless", ["empty", "missing", "empty and missing"])
def test_an_area_without_a_shape_holds_no_station(
    tables: Path, shapeless_areas: dict[str, Path], tmp_path: Path, shapeless: str
) -> None:
    """As an area without stops: trip count and ÖV-Güteklassen find no
    station in it. A run that crashes here ends the whole test session."""
    whole = {role: str(tables / f"{role}.parquet") for role in TABLES}
    area = shapeless_areas[shapeless]
    assert _count(whole, area, TUESDAY, "weekday", tmp_path / "count.parquet") == {}
    (tmp_path / "classes").mkdir()
    assert _classes(whole, area, tmp_path / "classes") == {}


@pytest.fixture(scope="module")
def platform_outside(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The feed, P1's second platform S4 outside the area (its edge runs
    between the two), T5 calling there and farther out only."""
    out = tmp_path_factory.mktemp("gtfs_tables_platform_outside")
    tables = dict(TABLES)
    tables["stops"] = TABLES["stops"].replace(
        "('P1', 'Station', 48.30, 11.20, 1, NULL)",
        "('P1', 'Station', 48.30, 11.20, 1, NULL),\n"
        "        ('S4', 'Platform 2', 48.25, 11.25, 0, 'P1')",
    )
    tables["trips"] = TABLES["trips"].replace(
        "('T4', 'R2', 'ONCE')", "('T4', 'R2', 'ONCE'), ('T5', 'R1', 'WK')"
    )
    tables["stop_times"] = TABLES["stop_times"].replace(
        "('T4', 'S2', '08:00:00', 1)",
        "('T4', 'S2', '08:00:00', 1),\n"
        "        ('T5', 'S4', '07:50:00', 1), ('T5', 'S3', '08:30:00', 2)",
    )
    con = duckdb.connect()
    for role, query in tables.items():
        con.execute(f"COPY ({query}) TO '{out / role}.parquet' (FORMAT PARQUET)")
    (out / "info.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tables": [
                    {
                        "role": r,
                        "name": r,
                        "layer_type": "table",
                        "geometry_type": None,
                        "file": f"{r}.parquet",
                        "rows": 0,
                    }
                    for r in tables
                ],
            }
        )
    )
    return out


def test_the_cut_keeps_a_stations_platforms_outside_the_area(
    platform_outside: Path, area: Path, tmp_path: Path
) -> None:
    cut = cut_network_tables(platform_outside, area, TUESDAY, tmp_path / "cut")
    assert "S4" in _ids(cut["stops"], "stop_id")
    assert "T5" in _ids(cut["trips"], "trip_id")


def test_both_counts_take_a_station_whole_where_the_areas_edge_runs_through_it(
    platform_outside: Path, area: Path, tmp_path: Path
) -> None:
    cut = cut_network_tables(platform_outside, area, TUESDAY, tmp_path / "cut")
    (tmp_path / "oev").mkdir()
    # P1 rated on S1's trips and S4's T5: the area's edge runs between its
    # platforms, and it is rated whole.
    assert _classes(cut, area, tmp_path / "oev")["P1"] == (60.0, 2)
    # The trip count, per platform, has S4 too.
    counts = _count(cut, area, TUESDAY, "weekday", tmp_path / "count.parquet")
    assert counts["S4"] == 1
    assert counts["S1"] == 2
