"""Typical days: each line's usual day of each kind (weekday, Saturday, Sunday).

One date is atypical somewhere: a holiday, a timetable change, a week of
works. Counted on one date, a network counts those lines short or not at all.
So a count for a kind of day takes each line on its own typical date of that
kind, as the old ``stop_times_optimized`` counted each line on its usual day.

Everything is read from one window of days, four weeks for every network
(``WINDOW_DAYS``): the default network's 28-day timetable from its first day,
a bundle's four weeks around today inside its feed (``window_around``). Four
weeks hold every kind of day four times, and are short enough not to straddle
a timetable change: a longer one would take a line's next timetable as its
typical one.

The rule, for each line (``route_id``) and kind of day:

1. Its typical number of trips: the count it runs most often on the dates of
   that kind in the window it runs on; between counts as common, the larger.
   Only those dates: a feed ending inside the window does not count its line
   short, and a line running on some weekdays only, a Tuesday-only market bus
   or a school bus off on Fridays, keeps its usual count. A line that runs on
   no date of a kind in the window has no row for it, and is not counted on
   that kind of day.
2. Its date: a date of that kind on which it runs that many trips, which the
   window always has; the one nearest the reference date, else the earliest.

The result is ``route_id``, ``kind``, ``date``: a line's trips on its date are
in the tables (``create_day_trips``).

A network's reference date of each kind (``reference_dates``) is the date of
the window on which the most lines run their typical count. Given one
(``create_typical_days(reference_dates=...)``), a line has a row for a kind
only if it runs on that kind's reference date. That keeps a service with two
ids in the window counted once: a timetable's copy for the next period, a
replacement bus or a train variant runs on some of the window's dates, and on
the reference date only one of them does. The price: a line not running on the
reference date is left out, as a Tuesday-only line is from a Thursday.

One implementation for every network: the default network's build writes the
result as ``typical_days.parquet`` next to its tables and the reference dates
into its ``info.json``, a bundle has both computed when it is counted, and both
take a kind of day's trips with ``create_day_trips``. A second copy of the rule
would give a feed different typical days depending on where it came from.

Tables are named by parquet path; which services run on a date is
``active_services_sql``'s answer, which reads a feed's calendars as stored,
typed or as published text.
"""

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Dict, Iterable, Optional, Tuple

from goatlib.analysis.accessibility.base import active_services_sql

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

#: The kinds of day, in the order a week has them.
KINDS: Tuple[str, ...] = ("weekday", "saturday", "sunday")

#: The default network's typical days, written next to its tables by its build.
TYPICAL_DAYS_FILENAME = "typical_days.parquet"

#: How many days typical days are read from, on every network (see above).
WINDOW_DAYS = 28


def kind_of(day: date) -> str:
    """The kind of day a date is: ``weekday``, ``saturday`` or ``sunday``."""
    return {5: "saturday", 6: "sunday"}.get(day.weekday(), "weekday")


def _kind_sql(column: str) -> str:
    """The kind of day of a DATE column, as ``kind_of`` says it."""
    return f"""CASE dayofweek({column}) WHEN 6 THEN 'saturday'
                                       WHEN 0 THEN 'sunday' ELSE 'weekday' END"""


def _sql_text(path: str) -> str:
    return path.replace("'", "''")


def _active_services(
    day: str, calendar: Optional[str], calendar_dates: Optional[str]
) -> str:
    """``active_services_sql`` for the module's raw paths, which it takes as
    SQL text."""
    return active_services_sql(
        day,
        _sql_text(calendar) if calendar else None,
        _sql_text(calendar_dates) if calendar_dates else None,
    )


def feed_span(
    con: "DuckDBPyConnection", *, calendar: Optional[str], calendar_dates: Optional[str]
) -> Optional[Tuple[date, date]]:
    """The first and last date a feed states service on, or None for none.

    From both calendars, as either may be all a feed has: ``calendar``'s
    ranges and the dates ``calendar_dates`` adds.
    """
    parts = []
    if calendar:
        parts.append(
            f"""SELECT replace(CAST(start_date AS VARCHAR), '-', '') AS first,
                       replace(CAST(end_date AS VARCHAR), '-', '') AS last
                FROM read_parquet('{_sql_text(calendar)}')"""
        )
    if calendar_dates:
        parts.append(
            f"""SELECT replace(CAST(date AS VARCHAR), '-', '') AS first,
                       replace(CAST(date AS VARCHAR), '-', '') AS last
                FROM read_parquet('{_sql_text(calendar_dates)}')
                WHERE CAST(exception_type AS VARCHAR) = '1'"""
        )
    if not parts:
        return None
    first, last = con.execute(
        f"SELECT min(first), max(last) FROM ({' UNION ALL '.join(parts)})"
    ).fetchone()
    if not first or not last:
        return None
    parse = lambda text: datetime.strptime(text, "%Y%m%d").date()  # noqa: E731
    return parse(first), parse(last)


def window_around(
    first: date, last: date, today: date, days: int = WINDOW_DAYS
) -> Tuple[date, int]:
    """``days`` from ``today``, moved inside a feed's span [first, last]: from
    today while it runs, from its first day if it starts later, and up to its
    last day if it has ended. As ``(start, days)``."""
    start = today
    if start + timedelta(days=days - 1) > last:
        start = last - timedelta(days=days - 1)
    return max(start, first), days


def _dates(start: date, days: int) -> Iterable[date]:
    return (start + timedelta(days=offset) for offset in range(days))


def _as_list(days: Iterable[date]) -> str:
    return ", ".join(f"DATE '{d}'" for d in sorted(days))


def _judge_lines(
    con: "DuckDBPyConnection",
    *,
    trips: str,
    calendar: Optional[str],
    calendar_dates: Optional[str],
    start: date,
    days: int,
) -> None:
    """The step both ``reference_dates`` and ``create_typical_days`` take:
    temp tables ``_runs`` (``route_id``, ``kind``, ``date``, ``trips``: each
    line's trips on each date of the window it runs on) and ``_usual``
    (``route_id``, ``kind``, ``date``: those on which it runs its typical
    count of the kind, rule 1). ``_drop_judged`` drops them.

    Made once per feed and window on a connection: ``reference_dates`` leaves
    them for the ``create_typical_days`` that follows it on the same feed,
    which then reads a window's calendars once, not twice.
    """
    key = _sql_text(repr((trips, calendar, calendar_dates, str(start), days)))
    judged = con.execute(
        """SELECT count(*) FROM duckdb_tables()
           WHERE temporary AND table_name = '_judged'"""
    ).fetchone()[0]
    if (
        judged
        and con.execute(f"SELECT count(*) FROM _judged WHERE key = '{key}'").fetchone()[
            0
        ]
    ):
        return
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _route_services AS
        SELECT CAST(route_id AS VARCHAR) AS route_id,
               CAST(service_id AS VARCHAR) AS service_id, count(*) AS trips
        FROM read_parquet('{_sql_text(trips)}') GROUP BY ALL
    """)
    # Each date's services, one date at a time (a set operation over the
    # calendars each), of the services that have trips only.
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _service_days (date DATE, service_id VARCHAR)"
    )
    for day in _dates(start, days):
        active = _active_services(day.isoformat(), calendar, calendar_dates)
        con.execute(f"""
            INSERT INTO _service_days
            SELECT DATE '{day}', CAST(service_id AS VARCHAR) FROM ({active})
            WHERE CAST(service_id AS VARCHAR)
                  IN (SELECT service_id FROM _route_services)
        """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _runs AS
        SELECT route_id, {_kind_sql("date")} AS kind, date, sum(trips) AS trips
        FROM _route_services JOIN _service_days USING (service_id)
        GROUP BY ALL
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _usual AS
        WITH typical AS (
            SELECT route_id, kind, arg_max(trips, (dates, trips)) AS trips
            FROM (SELECT route_id, kind, trips, count(*) AS dates
                  FROM _runs GROUP BY ALL)
            GROUP BY ALL
        )
        SELECT route_id, kind, date
        FROM _runs JOIN typical USING (route_id, kind, trips)
    """)
    con.execute("DROP TABLE _route_services; DROP TABLE _service_days")
    con.execute(f"CREATE OR REPLACE TEMP TABLE _judged AS SELECT '{key}' AS key")


def _drop_judged(con: "DuckDBPyConnection") -> None:
    con.execute("DROP TABLE _runs; DROP TABLE _usual; DROP TABLE _judged")


def reference_dates(
    con: "DuckDBPyConnection",
    *,
    trips: str,
    calendar: Optional[str],
    calendar_dates: Optional[str],
    start: date,
    days: int = WINDOW_DAYS,
    candidates: Optional[Dict[str, Iterable[date]]] = None,
) -> Dict[str, date]:
    """A network's reference date of each kind: the date of the window
    (``days`` from ``start``) on which the most lines run their typical count
    (the module's rule); the earliest between dates as good.

    ``candidates`` (kind: dates) narrows a kind's dates to those it names, as
    the default network's build narrows them to the dates most of its feeds
    run on; a kind it does not name has no date. So has a kind no line runs on.
    """
    _judge_lines(
        con,
        trips=trips,
        calendar=calendar,
        calendar_dates=calendar_dates,
        start=start,
        days=days,
    )
    # Left for a create_typical_days on the same feed and window (_judge_lines).
    rows = con.execute("""
        SELECT kind, date FROM _usual GROUP BY ALL ORDER BY count(*) DESC, date
    """).fetchall()
    allowed = (
        None
        if candidates is None
        else {kind: set(dates) for kind, dates in candidates.items()}
    )
    chosen: Dict[str, date] = {}
    for kind, day in rows:
        if kind not in chosen and (allowed is None or day in allowed.get(kind, ())):
            chosen[kind] = day
    return chosen


def create_typical_days(
    con: "DuckDBPyConnection",
    *,
    trips: str,
    calendar: Optional[str],
    calendar_dates: Optional[str],
    start: date,
    days: int = WINDOW_DAYS,
    reference_dates: Optional[Dict[str, date]] = None,
    table: str = "typical_days",
) -> None:
    """Create ``table`` (``route_id``, ``kind``, ``date``): each line's
    typical date of each kind of day in the window (``days`` from ``start``),
    by the module's rule, as the default network's ``typical_days.parquet``
    holds them. ``reference_dates`` (kind: a date of the window, as
    ``reference_dates`` gives them) keeps a kind's lines to those running on
    its reference date, each on its date nearest to it; a kind it does not
    name has no rows.
    """
    _judge_lines(
        con,
        trips=trips,
        calendar=calendar,
        calendar_dates=calendar_dates,
        start=start,
        days=days,
    )
    references = dict(reference_dates or {})
    reference_rows = ", ".join(
        f"('{kind}', DATE '{day}')" for kind, day in references.items()
    )
    reference = (
        f"SELECT * FROM (VALUES {reference_rows}) r(kind, date)"
        if references
        else "SELECT NULL::VARCHAR AS kind, NULL::DATE AS date WHERE false"
    )
    # With reference dates, a line of a kind runs on that kind's date.
    guard = (
        """WHERE EXISTS (SELECT 1 FROM _runs g JOIN reference r USING (kind, date)
                         WHERE g.route_id = u.route_id AND g.kind = u.kind)"""
        if reference_dates is not None
        else ""
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        WITH reference AS ({reference})
        SELECT u.route_id, u.kind,
               arg_min(u.date, (coalesce(abs(u.date - r.date), 0), u.date)) AS date
        FROM _usual u
        LEFT JOIN reference r ON r.kind = u.kind
        {guard}
        GROUP BY u.route_id, u.kind
    """)
    _drop_judged(con)


def create_day_trips(
    con: "DuckDBPyConnection",
    *,
    typical_days: str,
    trips: str,
    calendar: Optional[str],
    calendar_dates: Optional[str],
    kind: str,
    routes: Optional[str] = None,
    table: str = "day_trips",
) -> None:
    """Create ``table`` (``trip_id``, ``route_id``, ``service_id``): a kind of
    day's trips, each line's own on its typical date of that kind.

    ``typical_days`` is a relation in ``create_typical_days``' shape (a table
    or a ``read_parquet``), ``routes`` an optional query of the lines wanted
    (an area's). A line without a typical date of the kind keeps no trips.
    """
    wanted = f"AND CAST(route_id AS VARCHAR) IN ({routes})" if routes else ""
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _line_days AS
        SELECT CAST(route_id AS VARCHAR) AS route_id, CAST(date AS DATE) AS date
        FROM {typical_days} WHERE kind = ? {wanted}
        """,
        [kind],
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _line_trips AS
        SELECT trip_id, route_id, service_id FROM read_parquet('{_sql_text(trips)}')
        WHERE CAST(route_id AS VARCHAR) IN (SELECT route_id FROM _line_days)
    """)
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _date_services (date DATE, service_id VARCHAR)"
    )
    for (day,) in con.execute(
        "SELECT DISTINCT CAST(date AS VARCHAR) FROM _line_days"
    ).fetchall():
        active = _active_services(day, calendar, calendar_dates)
        con.execute(f"""
            INSERT INTO _date_services
            SELECT DATE '{day}', CAST(service_id AS VARCHAR) FROM ({active})
            WHERE CAST(service_id AS VARCHAR) IN (
                SELECT CAST(service_id AS VARCHAR) FROM _line_trips)
        """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT t.trip_id, t.route_id, t.service_id
        FROM _line_trips t
        JOIN _line_days d ON d.route_id = CAST(t.route_id AS VARCHAR)
        JOIN _date_services a
          ON a.date = d.date AND a.service_id = CAST(t.service_id AS VARCHAR)
    """)
    con.execute(
        "DROP TABLE _line_days; DROP TABLE _line_trips; DROP TABLE _date_services"
    )
