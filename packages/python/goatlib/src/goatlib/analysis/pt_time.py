"""When a public-transport journey happens.

The engine wants one number: unix minutes UTC. What a user picks is a time of
day plus *which day* — and there are two ways of saying that, because there are
two kinds of timetable.

The default network's timetable spans a long, known period, so a user picks a
kind of day ("a weekday", "a Saturday") and it resolves to a date inside that
span: the network's typical day of that kind, which its build chose as the
date on which the most lines run their usual number of trips (a holiday or a
timetable change in the window would make another date atypical somewhere).
The build writes the dates into the network's tables (``info.json``); a
network built without them takes the first day of each kind in the window its
timetable covers. A network stating neither has no date to route on, and says
so rather than having one made up for it.

An uploaded bundle's timetable spans whatever its feed declares, which is
usually a few months and almost never the default network's days, so a bundle
is routed on a real date the user picks, bounded by the window the build
recorded. Outside the window the timetable answers every journey with "no
service", which is why the date is asked for rather than assumed.

One conversion, imported by both the tools and the analysis layer: it used to
be four copies of the same table, and a fifth was about to be added for the
date.
"""

import json
import logging
from datetime import date as date_type
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)


def default_network_day(kind: Any, network_path: "str | None" = None) -> date_type:
    """The default network's date for a kind of day (``weekday`` for one it
    does not know).

    Its typical day of the kind, as its tables' ``info.json`` names it
    (``typical_days``, next to the timetable at ``network_path``, by default
    the one routing reads, ``settings.routing.pt_network_base_path``), else
    the first day of the kind in the window its
    timetable covers (``service_window``): a network built before typical days
    were written. Raises ``ValueError`` for a network stating neither, or none
    on this server: any date made up would be outside its timetable, and every
    journey would come back "no service" with nothing saying why.
    """
    from goatlib.bundles.importers.pt_network.store import INFO_FILENAME, tables_dir
    from goatlib.bundles.importers.pt_network.typical_days import KINDS
    from goatlib.config.settings import settings

    kind = str(getattr(kind, "value", kind))
    if kind not in KINDS:
        kind = "weekday"
    info = (
        tables_dir(network_path or settings.routing.pt_network_base_path)
        / INFO_FILENAME
    )
    try:
        stamp = info.stat().st_mtime_ns
    except OSError:
        raise ValueError(
            "This server has no default public transport network tables "
            f"({info.parent}) to take a {kind} from."
        ) from None
    days = _network_days(str(info), stamp)
    if kind not in days:
        raise ValueError(
            "The default public transport network names no date to use for a "
            f"{kind}: its tables state neither typical days nor the dates its "
            "timetable covers. It needs to be rebuilt with a current build."
        )
    return days[kind]


@lru_cache(maxsize=8)
def _network_days(info_path: str, _stamp: int) -> Dict[str, date_type]:
    """The days ``info.json`` gives each kind (its typical days, else the
    first of the kind in its window), read once per version of the file."""
    from goatlib.bundles.importers.pt_network.typical_days import KINDS

    try:
        info = json.loads(Path(info_path).read_text())
    except (OSError, ValueError):
        logger.warning("Could not read the typical days in %s", info_path)
        return {}
    days = _first_days(info.get("service_window"))
    named = info.get("typical_days") or {}
    for kind in KINDS:
        day = parse_pt_date(named.get(kind))
        if day is not None:
            days[kind] = day
    return days


def _first_days(window: Any) -> Dict[str, date_type]:
    """The first day of each kind in a ``service_window`` (``{start, days}``),
    or none for a window that is not one."""
    try:
        start = parse_pt_date(window["start"])
        span = int(window["days"])
    except (KeyError, TypeError, ValueError):
        return {}
    if start is None:
        return {}
    kinds = {5: "saturday", 6: "sunday"}
    days: Dict[str, date_type] = {}
    for offset in range(min(span, 7)):
        day = start + timedelta(days=offset)
        days.setdefault(kinds.get(day.weekday(), "weekday"), day)
    return days


#: 07:00, when neither a window nor a time was given.
DEFAULT_SECONDS_OF_DAY = 25200


def pt_anchor_unix_minutes(
    weekday: Any = "weekday",
    seconds_of_day: int = DEFAULT_SECONDS_OF_DAY,
    on_date: Any = None,
    network_path: "str | None" = None,
) -> int:
    """Unix minutes (UTC) for a PT departure or arrival.

    ``on_date`` — an ISO ``YYYY-MM-DD`` string or a ``date`` — is the day the
    user picked, and wins: it is asked for precisely because the default
    network's days do not apply to the timetable in question. Without one,
    or with one that does not parse, the default network's day of that kind
    (``default_network_day``, of the timetable at ``network_path`` if the
    run routes on another than the server's), which raises for a network
    naming none.

    ``weekday`` takes the enum member or its value; the callers hold both.
    """
    day = parse_pt_date(on_date) or default_network_day(weekday, network_path)
    moment = datetime.combine(day, time.min, tzinfo=timezone.utc) + timedelta(
        seconds=seconds_of_day
    )
    return int(moment.timestamp() // 60)


def parse_pt_date(value: Any) -> "date_type | None":
    """A `date` from what a request carried, or None if it carried nothing
    usable — the field is a free-text date in transit."""
    if isinstance(value, date_type) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str) and value.strip():
        try:
            return date_type.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None
