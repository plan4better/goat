"""Distances along a shape are imported in metres.

GTFS ``shape_dist_traveled`` has no unit, and a feed can mix units. The
importer tells each shape's from the shape (or, without its own distances,
from its trips' stops) and converts its points and the stop times on it
alike (``shape_dist``); distances in no unit are left as published.
"""

import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import duckdb
import pytest
from goatlib.bundles.importers.pt_network import shape_dist
from goatlib.bundles.importers.pt_network.gtfs import GtfsImporter

# Stops 0.01° of latitude apart on one meridian: 1,111.95 m.
HOP_M = 1111.95

STOPS = (
    "stop_id,stop_name,stop_lat,stop_lon\n"
    "S1,First,48.00,11.5\nS2,Second,48.01,11.5\nS3,Third,48.02,11.5\n"
)


def _shape(shape_id: str, dists: Optional[List[float]]) -> str:
    rows = []
    for k, lat in enumerate((48.00, 48.01, 48.02)):
        dist = "" if dists is None else str(dists[k])
        rows.append(f"{shape_id},{lat},11.5,{k + 1},{dist}")
    return "\n".join(rows) + "\n"


def _times(trip_id: str, dists: Optional[List[float]]) -> str:
    rows = []
    for k, stop in enumerate(("S1", "S2", "S3")):
        dist = "" if dists is None else str(dists[k])
        rows.append(f"{trip_id},08:0{k}:00,08:0{k}:00,{stop},{k + 1},{dist}")
    return "\n".join(rows) + "\n"


def _feed(
    tmp_path: Path,
    trips: str,
    times: str,
    shapes: Optional[str] = None,
) -> str:
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
        "A,Agency,https://a.example,Europe/Berlin\n",
        "stops.txt": STOPS,
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nR1,A,1,3\n",
        "trips.txt": trips,
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,"
        "stop_sequence,shape_dist_traveled\n" + times,
        "calendar_dates.txt": "service_id,date,exception_type\nWK,20260105,1\n",
    }
    if shapes is not None:
        files["shapes.txt"] = (
            "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,"
            "shape_dist_traveled\n" + shapes
        )
    path = tmp_path / "gtfs.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return str(path)


def _import(feed: str, tmp_path: Path) -> Dict[str, str]:
    work = tmp_path / "work"
    work.mkdir()
    return {
        layer.role: layer.file_path
        for layer in GtfsImporter().extract_layers(feed, str(work))
    }


def _dists(path: str, key: str) -> Dict[str, List[Optional[float]]]:
    seq = "stop_sequence" if key == "trip_id" else "shape_pt_sequence"
    rows: List[Tuple[str, List[Optional[float]]]] = (
        duckdb.connect()
        .execute(
            f"SELECT {key}, list(shape_dist_traveled ORDER BY {seq}) "
            f"FROM read_parquet('{path}') GROUP BY 1"
        )
        .fetchall()
    )
    return {k: [None if d is None else round(d) for d in v] for k, v in rows}


@pytest.mark.parametrize("batch_rows", [shape_dist.BATCH_ROWS, 2])
def test_a_feed_mixing_units_is_imported_in_metres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch_rows: int
) -> None:
    # Measured at once, and in batches as a network's tables are.
    monkeypatch.setattr(shape_dist, "BATCH_ROWS", batch_rows)
    # Two agencies' lines in one feed: one in kilometres, one in metres.
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,KM,SK\nR1,WK,M,SM\n",
        _times("KM", [0, 1.11195, 2.2239]) + _times("M", [0, 1111.95, 2223.9]),
        _shape("SK", [0, 1.11195, 2.2239]) + _shape("SM", [0, 1111.95, 2223.9]),
    )
    tables = _import(feed, tmp_path)
    metres = [0, 1112, 2224]
    assert _dists(tables["shapes"], "shape_id") == {"SK": metres, "SM": metres}
    assert _dists(tables["stop_times"], "trip_id") == {"KM": metres, "M": metres}


def test_a_trip_listed_twice_keeps_its_stop_times_once(tmp_path: Path) -> None:
    # GTFS forbids it, but feeds list a trip twice; converted, its stop times
    # are still the feed's three.
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\nR1,WK,T1,SH\n",
        _times("T1", [0, 1.11195, 2.2239]),
        _shape("SH", [0, 1.11195, 2.2239]),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}


def test_a_shape_without_distances_is_told_by_its_stop_times(tmp_path: Path) -> None:
    # The shape gives none; its trip's stop times are in kilometres.
    km = [0, HOP_M / 1000, 2 * HOP_M / 1000]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\n",
        _times("T1", km),
        _shape("SH", None),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}
    assert _dists(tables["shapes"], "shape_id") == {"SH": [None, None, None]}


def test_a_trip_without_a_shape_is_told_by_its_stops(tmp_path: Path) -> None:
    # No shape_id column at all; distances in kilometres.
    km = [0, HOP_M / 1000, 2 * HOP_M / 1000]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id\nR1,WK,T1\n",
        _times("T1", km),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}


@pytest.mark.parametrize("metres_per_unit", [0.3048, 1609.344])
def test_a_shape_in_feet_or_miles_is_converted(
    tmp_path: Path, metres_per_unit: float
) -> None:
    given = [0, HOP_M / metres_per_unit, 2 * HOP_M / metres_per_unit]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\n",
        _times("T1", given),
        _shape("SH", given),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["shapes"], "shape_id") == {"SH": [0, 1112, 2224]}
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}


def test_feet_are_not_told_by_the_stops(tmp_path: Path) -> None:
    # The shape gives no distances; its stop times are in feet. The straight
    # line between stops runs short and would take metres for feet, so only
    # metres and kilometres are told this way: kept as published.
    ft = [0, HOP_M / 0.3048, 2 * HOP_M / 0.3048]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\n",
        _times("T1", ft),
        _shape("SH", None),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [round(d) for d in ft]}


def test_distances_in_no_unit_are_kept_as_published(tmp_path: Path) -> None:
    # Ten units to the metre: more than a factor of three from feet.
    given = [0, HOP_M * 10, 2 * HOP_M * 10]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\n",
        _times("T1", given),
        _shape("SH", given),
    )
    tables = _import(feed, tmp_path)
    published = [round(d) for d in given]
    assert _dists(tables["shapes"], "shape_id") == {"SH": published}
    assert _dists(tables["stop_times"], "trip_id") == {"T1": published}


KM = [0, 1.11195, 2.2239]


def test_a_shape_in_kilometres_measured_short_is_still_converted(
    tmp_path: Path,
) -> None:
    # SX's distances run three times its drawn length: still kilometres.
    long = [3 * d for d in KM]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,X,SX\n",
        _times("X", long),
        _shape("SX", long),
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["shapes"], "shape_id")["SX"] == [0, 3336, 6672]
    assert _dists(tables["stop_times"], "trip_id")["X"] == [0, 3336, 6672]


@pytest.mark.parametrize("with_shapes", [True, False])
def test_a_feed_in_metres_is_left_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_shapes: bool
) -> None:
    # Not rewritten at all: nothing changes, so nothing is written again.
    def rewrite(*_: object) -> str:
        raise AssertionError("a feed in metres was rewritten")

    monkeypatch.setattr(shape_dist, "_rewrite", rewrite)
    metres = [0, 1111.95, 2223.9]
    feed = _feed(
        tmp_path,
        "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH\n",
        _times("T1", metres),
        _shape("SH", metres) if with_shapes else None,
    )
    tables = _import(feed, tmp_path)
    assert _dists(tables["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}


def test_a_narrow_number_type_is_widened(tmp_path: Path) -> None:
    # Tables written outside the import may type distances narrowly: a
    # DECIMAL(4,3) holds kilometres but not the same in metres.
    con = duckdb.connect()
    paths = {
        r: str(tmp_path / f"{r}.parquet")
        for r in ("trips", "stop_times", "stops", "shapes")
    }
    con.execute(
        f"COPY (SELECT 'T1' AS trip_id, 'SH' AS shape_id) TO '{paths['trips']}'"
    )
    con.execute(
        f"""COPY (SELECT * FROM (VALUES ('S1', 48.00, 11.5), ('S2', 48.01, 11.5),
                ('S3', 48.02, 11.5)) v(stop_id, stop_lat, stop_lon)) TO '{paths['stops']}'"""
    )
    con.execute(
        f"""COPY (SELECT 'T1' AS trip_id, s AS stop_sequence, 'S' || s AS stop_id,
                CAST(d AS DECIMAL(4,3)) AS shape_dist_traveled
            FROM (VALUES (1, 0), (2, 1.112), (3, 2.224)) v(s, d)) TO '{paths['stop_times']}'"""
    )
    con.execute(
        f"""COPY (SELECT 'SH' AS shape_id, lat AS shape_pt_lat, 11.5 AS shape_pt_lon,
                s AS shape_pt_sequence, CAST(d AS DECIMAL(4,3)) AS shape_dist_traveled
            FROM (VALUES (1, 48.00, 0), (2, 48.01, 1.112), (3, 48.02, 2.224)) v(s, lat, d))
            TO '{paths['shapes']}'"""
    )
    assert shape_dist.shape_dist_to_metres(con, **paths) == 1
    assert _dists(paths["stop_times"], "trip_id") == {"T1": [0, 1112, 2224]}
