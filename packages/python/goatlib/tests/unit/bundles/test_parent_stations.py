"""Stops a feed leaves without a station get one (``parent_stations``):
by their place id, from a named station nearby, or with the stops of their
name chained within ``LINK_M``; never across feeds or by name alone."""

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import duckdb
from goatlib.bundles.importers.pt_network import parent_stations
from goatlib.bundles.importers.pt_network.parent_stations import add_parent_stations

#: About 155 m of latitude.
STEP = 0.0014

Row = Tuple[str, str, str, float, float, int, Optional[str]]


def _stops(tmp_path: Path, rows: List[Row]) -> str:
    """A stops table: feed_id, stop_id, stop_name, lat, lon, type, parent."""
    path = str(tmp_path / "stops.parquet")
    values = ", ".join(
        f"('{f}', '{i}', '{n}', {lat}::DOUBLE, {lon}::DOUBLE, {t}, "
        f"{'NULL' if p is None else repr(p)})"
        for f, i, n, lat, lon, t, p in rows
    )
    duckdb.connect().execute(
        f"""COPY (SELECT * FROM (VALUES {values})
                  v(feed_id, stop_id, stop_name, stop_lat, stop_lon,
                    location_type, parent_station))
            TO '{path}' (FORMAT PARQUET)"""
    )
    return path


def _parents(path: str) -> Dict[str, Optional[str]]:
    return dict(
        duckdb.connect()
        .execute(f"SELECT stop_id, parent_station FROM read_parquet('{path}')")
        .fetchall()
    )


def _stations(path: str) -> Dict[str, Tuple[str, float]]:
    return {
        i: (n, round(lat, 4))
        for i, n, lat in duckdb.connect()
        .execute(
            f"SELECT stop_id, stop_name, stop_lat FROM read_parquet('{path}') "
            "WHERE location_type = 1"
        )
        .fetchall()
    }


def test_stops_of_a_place_id_share_its_station(tmp_path: Path) -> None:
    path = _stops(
        tmp_path,
        [
            ("de_X", "de_X:de:08118:3456:0:3", "Hirschbergstr.", 48.0, 9.1, 0, None),
            ("de_X", "de_X:de:08118:3456:0:4", "Hirschbergstr.", 48.0002, 9.1, 0, None),
            ("at_Y", "at_Y:at:43:16730:0:1", "Kapelle", 48.2, 16.3, 0, None),
            ("at_Y", "at_Y:at:43:16730:0:2", "Kapelle", 48.2002, 16.3, 0, None),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 4, "nearby": 0, "name": 0, "stations": 2}
    parents = _parents(path)
    assert parents["de_X:de:08118:3456:0:3"] == "de_X:de:08118:3456"
    assert parents["de_X:de:08118:3456:0:4"] == "de_X:de:08118:3456"
    assert parents["at_Y:at:43:16730:0:2"] == "at_Y:at:43:16730"
    assert _stations(path) == {
        "de_X:de:08118:3456": ("Hirschbergstr.", 48.0001),
        "at_Y:at:43:16730": ("Kapelle", 48.2001),
    }


def test_one_place_id_for_two_places_makes_two_stations(tmp_path: Path) -> None:
    # The feed gives two places 160 km apart one id: each pair is a place of
    # its own, by its name.
    path = _stops(
        tmp_path,
        [
            ("f", "f:de:05154:35265:0:1", "Kleve Feuerwehr", 51.806, 6.2026, 0, None),
            ("f", "f:de:05154:35265:0:2", "Kleve Feuerwehr", 51.806, 6.2027, 0, None),
            ("f", "f:de:05154:35265:0:1_G", "Kleve Feuerwehr", 53.958, 9.415, 0, None),
            ("f", "f:de:05154:35265:0:2_G", "Kleve Feuerwehr", 53.958, 9.415, 0, None),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 0, "nearby": 0, "name": 4, "stations": 2}
    parents = _parents(path)
    assert parents["f:de:05154:35265:0:1"] == parents["f:de:05154:35265:0:2"]
    assert parents["f:de:05154:35265:0:1_G"] == parents["f:de:05154:35265:0:2_G"]
    assert parents["f:de:05154:35265:0:1"] != parents["f:de:05154:35265:0:1_G"]


def test_a_stop_joins_the_station_its_feed_has(tmp_path: Path) -> None:
    # The feed has the place's station; one bay was left without it.
    path = _stops(
        tmp_path,
        [
            ("f", "f:de:05374:48101", "Gummersbach Bf", 51.03, 7.56, 1, None),
            ("f", "f:de:05374:48101:2:24", "Gummersbach Bf", 51.03, 7.56, 0, None),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 1, "nearby": 0, "name": 0, "stations": 0}
    assert _parents(path)["f:de:05374:48101:2:24"] == "f:de:05374:48101"


def test_a_stop_joins_the_station_with_its_place_id_first(tmp_path: Path) -> None:
    # A station with the place's own id and DELFI's <place>_G, the one
    # platform with a station in the latter: the bay without one takes the
    # station named by its place.
    path = _stops(
        tmp_path,
        [
            ("f", "f:de:08127:20016", "Hessental Ost", 49.0967, 9.7668, 1, None),
            ("f", "f:de:08127:20016_G", "Hessental Ost", 49.0967, 9.7669, 1, None),
            (
                "f",
                "f:de:08127:20016:3:2",
                "Hessental Ost",
                49.0968,
                9.7675,
                0,
                "f:de:08127:20016_G",
            ),
            ("f", "f:de:08127:20016:1:1", "Hessental Ost", 49.0961, 9.7655, 0, None),
        ],
    )
    add_parent_stations(duckdb.connect(), stops=path)
    assert _parents(path)["f:de:08127:20016:1:1"] == "f:de:08127:20016"


def test_a_stop_joins_the_station_the_rest_of_its_place_has(tmp_path: Path) -> None:
    # DELFI's station is <place>_G, an id naming no place; the platforms have
    # it, the place's own stop and a bay do not: they join it, no second
    # station is made.
    path = _stops(
        tmp_path,
        [
            ("f", "f:de:08127:20015_G", "Hessental Bahnhof", 49.0967, 9.7668, 1, None),
            (
                "f",
                "f:de:08127:20015:3:2",
                "Hessental Bahnhof",
                49.0968,
                9.7675,
                0,
                "f:de:08127:20015_G",
            ),
            ("f", "f:de:08127:20015", "Hessental Bahnhof", 49.0967, 9.7674, 0, None),
            (
                "f",
                "f:de:08127:20015:1:1",
                "Hessental Bahnhof",
                49.0961,
                9.7655,
                0,
                None,
            ),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 2, "nearby": 0, "name": 0, "stations": 0}
    parents = _parents(path)
    assert parents["f:de:08127:20015"] == "f:de:08127:20015_G"
    assert parents["f:de:08127:20015:1:1"] == "f:de:08127:20015_G"
    assert list(_stations(path)) == ["f:de:08127:20015_G"]


def test_stops_of_a_name_chained_nearby_share_a_station(tmp_path: Path) -> None:
    # A, B and C each within reach of the next (C 310 m from A); D, of the
    # same name 5 km away, is another place and alone.
    path = _stops(
        tmp_path,
        [
            ("f", "f:A", "Church Lane", 48.0, 11.5, 0, None),
            ("f", "f:B", "Church Lane", 48.0 + STEP, 11.5, 0, None),
            ("f", "f:C", "church lane ", 48.0 + 2 * STEP, 11.5, 0, None),
            ("f", "f:D", "Church Lane", 48.05, 11.5, 0, None),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 0, "nearby": 0, "name": 3, "stations": 1}
    parents = _parents(path)
    assert parents["f:A"] == parents["f:B"] == parents["f:C"] == "f:A:station"
    assert parents["f:D"] is None
    assert _stations(path) == {"f:A:station": ("Church Lane", 48.0014)}


def test_stops_of_two_feeds_are_not_joined(tmp_path: Path) -> None:
    path = _stops(
        tmp_path,
        [
            ("f", "f:A", "Bahnhof", 48.0, 11.5, 0, None),
            ("g", "g:A", "Bahnhof", 48.0003, 11.5, 0, None),
        ],
    )
    assert add_parent_stations(duckdb.connect(), stops=path) == {
        "place": 0,
        "nearby": 0,
        "name": 0,
        "stations": 0,
    }
    assert set(_parents(path).values()) == {None}


def test_a_stop_takes_the_station_of_a_named_stop_nearby(tmp_path: Path) -> None:
    # The feed groups the station's platforms; the bus bay outside it has none.
    path = _stops(
        tmp_path,
        [
            ("f", "f:S", "Kvissel St.", 57.0, 10.0, 1, None),
            ("f", "f:P1", "Kvissel St.", 57.0, 10.0, 0, "f:S"),
            ("f", "f:BUS", "Kvissel St.", 57.0009, 10.0, 0, None),
            ("f", "f:E", "Kvissel St.", 57.0, 10.0, 2, None),
        ],
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 0, "nearby": 1, "name": 0, "stations": 0}
    parents = _parents(path)
    assert parents["f:BUS"] == "f:S"
    # The feed's own grouping, and other location types, as published.
    assert parents["f:P1"] == "f:S"
    assert parents["f:E"] is None


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    path = _stops(
        tmp_path,
        [
            ("f", "f:A", "Church Lane", 48.0, 11.5, 0, None),
            ("f", "f:B", "Church Lane", 48.0 + STEP, 11.5, 0, None),
            ("f", "f:de:08118:3456:0:3", "X", 48.1, 11.5, 0, None),
            ("f", "f:de:08118:3456:0:4", "X", 48.1, 11.5, 0, None),
        ],
    )
    add_parent_stations(duckdb.connect(), stops=path)
    before = _parents(path)
    assert add_parent_stations(duckdb.connect(), stops=path) == {
        "place": 0,
        "nearby": 0,
        "name": 0,
        "stations": 0,
    }
    assert _parents(path) == before


def test_stations_get_a_geometry_where_stops_have_one(tmp_path: Path) -> None:
    from goatlib.io.geoparquet import write_optimized_parquet

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    path = str(tmp_path / "stops.parquet")
    write_optimized_parquet(
        con,
        f"""SELECT *, ST_Point(stop_lon, stop_lat) AS geometry FROM (VALUES
              ('f', 'f:A', 'Church Lane', 48.0, 11.5, 0, CAST(NULL AS VARCHAR)),
              ('f', 'f:B', 'Church Lane', {48.0 + STEP}, 11.5, 0, NULL))
            v(feed_id, stop_id, stop_name, stop_lat, stop_lon, location_type,
              parent_station)""",
        path,
    )
    add_parent_stations(con, stops=path)
    [(x, y, bbox)] = con.execute(
        f"SELECT ST_X(geometry), ST_Y(geometry), bbox FROM read_parquet('{path}') "
        "WHERE location_type = 1"
    ).fetchall()
    assert (round(x, 4), round(y, 4)) == (11.5, 48.0007)
    assert bbox is not None


def test_the_link_distance_is_the_modules(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Within 100 m only: A and B, 155 m apart, stay apart.
    monkeypatch.setattr(parent_stations, "LINK_M", 100)
    path = _stops(
        tmp_path,
        [
            ("f", "f:A", "Church Lane", 48.0, 11.5, 0, None),
            ("f", "f:B", "Church Lane", 48.0 + STEP, 11.5, 0, None),
        ],
    )
    assert add_parent_stations(duckdb.connect(), stops=path)["stations"] == 0


def test_a_long_chain_of_one_name_is_no_place(tmp_path: Path) -> None:
    # Eight stops along a street named like them, 155 m apart: 1 km of
    # street, not one place.
    path = _stops(
        tmp_path,
        [
            ("f", f"f:{k}", "High Street", 48.0 + k * STEP, 11.5, 0, None)
            for k in range(8)
        ],
    )
    assert add_parent_stations(duckdb.connect(), stops=path) == {
        "place": 0,
        "nearby": 0,
        "name": 0,
        "stations": 0,
    }


def test_a_table_of_one_feed_without_feed_ids(tmp_path: Path) -> None:
    # An uploaded feed's table: no feed_id column, location_type as text.
    path = str(tmp_path / "stops.parquet")
    duckdb.connect().execute(
        f"""COPY (SELECT * FROM (VALUES
                ('A', 'Church Lane', 48.0::DOUBLE, 11.5::DOUBLE, '0'),
                ('B', 'Church Lane', {48.0 + STEP}::DOUBLE, 11.5::DOUBLE, '0'))
              v(stop_id, stop_name, stop_lat, stop_lon, location_type))
            TO '{path}' (FORMAT PARQUET)"""
    )
    counts = add_parent_stations(duckdb.connect(), stops=path)
    assert counts == {"place": 0, "nearby": 0, "name": 2, "stations": 1}
    assert _parents(path) == {"A": "A:station", "B": "A:station", "A:station": None}
    [(kind,)] = (
        duckdb.connect()
        .execute(
            f"SELECT location_type FROM read_parquet('{path}') WHERE stop_id = 'A:station'"
        )
        .fetchall()
    )
    assert kind == "1"


def test_a_station_id_a_stop_has_is_not_used(tmp_path: Path) -> None:
    # A and B would share "f:A:station", but a stop already has that id:
    # they keep no station rather than two rows sharing one id.
    path = _stops(
        tmp_path,
        [
            ("f", "f:A", "Church Lane", 48.0, 11.5, 0, None),
            ("f", "f:B", "Church Lane", 48.0 + STEP, 11.5, 0, None),
            ("f", "f:A:station", "Elsewhere", 49.0, 11.5, 0, None),
        ],
    )
    assert add_parent_stations(duckdb.connect(), stops=path)["stations"] == 0
    assert set(_parents(path).values()) == {None}
