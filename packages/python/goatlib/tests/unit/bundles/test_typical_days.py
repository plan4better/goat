"""Each line's typical day of each kind, by one rule for every network."""

from datetime import date
from pathlib import Path

import duckdb
import pytest
from goatlib.bundles.importers.pt_network.typical_days import (
    create_day_trips,
    create_typical_days,
    feed_span,
    kind_of,
    reference_dates,
    window_around,
)

# Two weeks from Monday 2 Nov 2026. Wednesday 4 Nov is a holiday on which the
# bus runs its Sunday service, and the school bus runs Monday to Thursday only.
START = date(2026, 11, 2)


@pytest.fixture
def feed(tmp_path: Path) -> dict:
    con = duckdb.connect()
    trips = [("bus", "WK", f"bus-wk-{i}") for i in range(10)]
    trips += [("bus", "SU", f"bus-su-{i}") for i in range(4)]
    trips += [("school", "SCHOOL", f"school-{i}") for i in range(2)]
    con.execute(
        "CREATE TABLE trips (route_id VARCHAR, service_id VARCHAR, trip_id VARCHAR)"
    )
    con.executemany("INSERT INTO trips VALUES (?, ?, ?)", trips)
    con.execute("""CREATE TABLE calendar AS SELECT * FROM (VALUES
        ('WK', 1, 1, 1, 1, 1, 0, 0, DATE '2026-11-02', DATE '2026-11-15'),
        ('SU', 0, 0, 0, 0, 0, 0, 1, DATE '2026-11-02', DATE '2026-11-15'),
        ('SCHOOL', 1, 1, 1, 1, 0, 0, 0, DATE '2026-11-02', DATE '2026-11-15'))
        t(service_id, monday, tuesday, wednesday, thursday, friday, saturday, sunday,
          start_date, end_date)""")
    con.execute("""CREATE TABLE calendar_dates AS SELECT * FROM (VALUES
        ('WK', DATE '2026-11-04', 2), ('SU', DATE '2026-11-04', 1))
        t(service_id, date, exception_type)""")
    paths = {}
    for name in ("trips", "calendar", "calendar_dates"):
        paths[name] = str(tmp_path / f"{name}.parquet")
        con.execute(f"COPY {name} TO '{paths[name]}' (FORMAT parquet)")
    return paths


def _typical(feed: dict, **window) -> dict:
    con = duckdb.connect()
    create_typical_days(
        con,
        trips=feed["trips"],
        calendar=feed["calendar"],
        calendar_dates=feed["calendar_dates"],
        **window,
    )
    assert [c[0] for c in con.execute("DESCRIBE typical_days").fetchall()] == [
        "route_id",
        "kind",
        "date",
    ]
    rows = con.execute("SELECT * FROM typical_days").fetchall()
    return {(route, kind): day for route, kind, day in rows}


def test_a_line_is_counted_on_a_date_it_runs_its_usual_trips(feed) -> None:
    typical = _typical(feed, start=START, days=14)
    # The bus's weekday is ten trips, so not the holiday, which runs four.
    assert typical[("bus", "weekday")] == date(2026, 11, 2)
    assert typical[("bus", "sunday")] == date(2026, 11, 8)
    # Runs four school days a week; never on a Saturday or a Sunday.
    assert typical[("school", "weekday")] == date(2026, 11, 2)
    assert ("school", "saturday") not in typical and ("bus", "saturday") not in typical


def test_an_unusual_reference_date_gives_the_nearest_usual_date(feed) -> None:
    """The holiday as the reference date: the bus runs on it, but its Sunday
    service, so it is kept, on the nearest date with its usual ten trips (the
    day before and the day after are as near: the earlier)."""
    typical = _typical(
        feed,
        start=START,
        days=14,
        reference_dates={"weekday": date(2026, 11, 4)},
    )
    assert typical[("bus", "weekday")] == date(2026, 11, 3)


def test_a_kinds_trips_are_each_lines_own_on_its_date(feed) -> None:
    con = duckdb.connect()
    create_typical_days(
        con,
        trips=feed["trips"],
        calendar=feed["calendar"],
        calendar_dates=feed["calendar_dates"],
        start=START,
        days=14,
    )
    create_day_trips(
        con,
        typical_days="typical_days",
        trips=feed["trips"],
        calendar=feed["calendar"],
        calendar_dates=feed["calendar_dates"],
        kind="weekday",
    )
    per_line = dict(
        con.execute("SELECT route_id, count(*) FROM day_trips GROUP BY ALL").fetchall()
    )
    assert per_line == {"bus": 10, "school": 2}
    # Only the lines asked for.
    create_day_trips(
        con,
        typical_days="typical_days",
        trips=feed["trips"],
        calendar=feed["calendar"],
        calendar_dates=feed["calendar_dates"],
        kind="weekday",
        routes="SELECT 'school'",
    )
    assert con.execute("SELECT DISTINCT route_id FROM day_trips").fetchall() == [
        ("school",)
    ]


def test_the_window_follows_today_inside_the_feed(feed) -> None:
    span = feed_span(
        duckdb.connect(),
        calendar=feed["calendar"],
        calendar_dates=feed["calendar_dates"],
    )
    assert span == (date(2026, 11, 2), date(2026, 11, 15))
    first, last = date(2026, 1, 1), date(2026, 12, 31)
    assert window_around(first, last, date(2026, 6, 1)) == (date(2026, 6, 1), 28)
    assert window_around(first, last, date(2025, 6, 1)) == (first, 28)  # starts later
    assert window_around(first, last, date(2027, 6, 1)) == (
        date(2026, 12, 4),
        28,
    )  # ended
    assert [kind_of(date(2026, 11, d)) for d in (6, 7, 8)] == [
        "weekday",
        "saturday",
        "sunday",
    ]


def _with_lines(feed: dict, tmp_path: Path, *lines: tuple) -> dict:
    """The feed plus lines of their own service, each ``(route_id, trips,
    monday..sunday flags, first, last)``."""
    con = duckdb.connect()
    paths = {**feed}
    trips = " UNION ALL ".join(
        f"SELECT '{route}', '{route}', '{route}-' || i FROM range({n}) r(i)"
        for route, n, *_ in lines
    )
    calendar = " UNION ALL ".join(
        f"SELECT '{route}', {', '.join(map(str, days))}, DATE '{first}', DATE '{last}'"
        for route, _, days, first, last in lines
    )
    for name, extra in (("trips", trips), ("calendar", calendar)):
        paths[name] = str(tmp_path / f"{name}-more.parquet")
        con.execute(f"""COPY (SELECT * FROM read_parquet('{feed[name]}')
                             UNION ALL {extra}) TO '{paths[name]}' (FORMAT parquet)""")
    return paths


WEEKDAYS = (1, 1, 1, 1, 1, 0, 0)


def test_a_line_is_judged_over_its_own_days(feed, tmp_path: Path) -> None:
    """A feed ending three days into the window does not count its line
    short or drop it: it is judged over the days it ran, and runs on the
    reference date."""
    paths = _with_lines(
        feed, tmp_path, ("ending", 6, WEEKDAYS, "2026-11-02", "2026-11-04")
    )
    typical = _typical(
        paths,
        start=START,
        days=14,
        reference_dates={"weekday": date(2026, 11, 3)},
    )
    assert typical[("ending", "weekday")] == date(2026, 11, 3)


def test_a_line_running_some_weekdays_keeps_its_count(feed, tmp_path: Path) -> None:
    """A Tuesday-only line is judged over its Tuesdays: two trips, not the
    none it runs on the other weekdays."""
    paths = _with_lines(
        feed,
        tmp_path,
        ("tuesday", 2, (0, 1, 0, 0, 0, 0, 0), "2026-11-02", "2026-11-15"),
    )
    typical = _typical(paths, start=START, days=14)
    assert typical[("tuesday", "weekday")] == date(2026, 11, 3)


def test_the_guard_keeps_one_of_a_services_ids(feed, tmp_path: Path) -> None:
    """Running on the reference Tuesday is what keeps a line: the bus's next
    timetable under another id (from the second week) and a replacement bus
    (the second week's works) are left out, and so, the price, is a
    Tuesday-only line on a Thursday. A line's date is the nearest to the
    reference date; a kind without one has no rows."""
    paths = _with_lines(
        feed,
        tmp_path,
        ("bus-next", 10, WEEKDAYS, "2026-11-09", "2026-11-15"),
        ("replacement", 8, WEEKDAYS, "2026-11-09", "2026-11-13"),
        ("tuesday", 2, (0, 1, 0, 0, 0, 0, 0), "2026-11-02", "2026-11-15"),
    )
    unguarded = _typical(paths, start=START, days=14)
    assert {"bus-next", "replacement", "tuesday"} <= {r for r, _ in unguarded}

    typical = _typical(
        paths,
        start=START,
        days=14,
        reference_dates={"weekday": date(2026, 11, 3)},
    )
    assert {r for r, _ in typical} == {"bus", "school", "tuesday"}
    assert typical[("bus", "weekday")] == date(2026, 11, 3)
    assert ("bus", "sunday") not in typical

    thursday = _typical(
        paths,
        start=START,
        days=14,
        reference_dates={"weekday": date(2026, 11, 5)},
    )
    assert ("tuesday", "weekday") not in thursday


def test_reference_dates_are_where_most_lines_run_as_usual(feed) -> None:
    window = {
        "trips": feed["trips"],
        "calendar": feed["calendar"],
        "calendar_dates": feed["calendar_dates"],
        "start": START,
        "days": 14,
    }
    # Bus and school bus both run as usual Monday to Thursday, but for the
    # holiday; the bus alone on Sundays; no line on Saturdays.
    assert reference_dates(duckdb.connect(), **window) == {
        "weekday": date(2026, 11, 2),
        "sunday": date(2026, 11, 8),
    }
    # Narrowed to a Friday and a Thursday: the Thursday has both lines.
    assert reference_dates(
        duckdb.connect(),
        **window,
        candidates={"weekday": [date(2026, 11, 6), date(2026, 11, 12)]},
    ) == {"weekday": date(2026, 11, 12)}


def test_ties_go_to_the_larger_count(feed, tmp_path: Path) -> None:
    """Two trips on one weekday of two, four on the other: as common, so the
    larger, and its date."""
    paths = _with_lines(
        feed,
        tmp_path,
        ("two", 2, WEEKDAYS, "2026-11-02", "2026-11-02"),
        ("four", 4, WEEKDAYS, "2026-11-03", "2026-11-03"),
    )
    con = duckdb.connect()
    one_line = str(tmp_path / "trips-one.parquet")
    con.execute(f"""COPY (
        SELECT 'tie' AS route_id, service_id, trip_id
        FROM read_parquet('{paths["trips"]}') WHERE route_id IN ('two', 'four')
    ) TO '{one_line}' (FORMAT parquet)""")
    typical = _typical({**paths, "trips": one_line}, start=START, days=14)
    assert typical == {("tie", "weekday"): date(2026, 11, 3)}


def test_candidates_outside_the_window_are_not_taken(feed) -> None:
    assert (
        reference_dates(
            duckdb.connect(),
            trips=feed["trips"],
            calendar=feed["calendar"],
            calendar_dates=feed["calendar_dates"],
            start=START,
            days=14,
            candidates={"weekday": [date(2026, 12, 1)]},
        )
        == {}
    )


def test_a_feed_with_calendar_dates_only_has_a_span(tmp_path: Path) -> None:
    dates = str(tmp_path / "calendar_dates.parquet")
    duckdb.connect().execute(f"""COPY (SELECT * FROM (VALUES
        ('X', '20261103', 1), ('X', '20261110', 1), ('X', '20261105', 2))
        t(service_id, date, exception_type)) TO '{dates}' (FORMAT parquet)""")
    span = feed_span(duckdb.connect(), calendar=None, calendar_dates=dates)
    assert span == (date(2026, 11, 3), date(2026, 11, 10))
