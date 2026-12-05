"""When a kept-updated copy refreshes: its schedule, its slot, its time zone.

One implementation for core (validates what the web sends), processes (claims
due copies) and the refresh job (sets the next slot when a run ends), so all
three agree on every instant. Standard library and pydantic only: core imports
it on its slim image.

Each layer gets its own minute inside the window its schedule names, derived
from the layer id, so copies of one server spread over the night instead of
all starting at 00:00. The night window is 00:00 to 05:00 in the schedule's
zone; a fixed daily time spreads over its first ten minutes; hourly uses one
minute of every hour.

Daylight saving: slots are wall-clock times in the zone, resolved with
``fold=0`` (PEP 495). A time inside a gap therefore moves forward by the gap
(Europe/Berlin 2027-03-28 02:28 becomes 03:28 CEST), and a time that occurs
twice takes its first occurrence (2027-10-31 02:28 CEST). Either way the slot
is one real instant. A night slot stays inside 00:00 to 05:00 as long as the
zone's gap ends by 04:00 local (a one hour gap starting at 03:00 or earlier):
a slot inside the gap moves forward by its length, and a later or longer gap
could move one past 05:00. No common zone has such a gap.
"""

import datetime as dt
import functools
import hashlib
import logging
from collections.abc import Mapping
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, available_timezones

from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

logger = logging.getLogger(__name__)

ScheduleFreq = Literal["off", "hourly", "daily", "weekly", "monthly"]
FixedTime = Literal["06:00", "12:00", "18:00"]
Monthday = Literal[1, 5, 10, 15, 20, 28]

#: Length of the night window in minutes: 00:00 to 05:00 local.
NIGHT_MINUTES = 300
FIXED_TIMES: tuple[FixedTime, ...] = ("06:00", "12:00", "18:00")
MONTHDAYS: tuple[Monthday, ...] = (1, 5, 10, 15, 20, 28)
TZ_MAX_CHARS = 64

#: Minutes after a fixed daily time over which the layers of that time spread.
FIXED_SPREAD_MINUTES = 10
_NIGHT_END = dt.time(NIGHT_MINUTES // 60, NIGHT_MINUTES % 60)
_UTC = ZoneInfo("UTC")

#: How many local days to look at, from the local day of ``after`` on, before
#: a slot must have been found (a month has at most 31 days; two months cover
#: a monthday that has just passed).
_SCAN_DAYS: dict[str, int] = {"daily": 3, "weekly": 9, "monthly": 63}


@functools.cache
def _known_zones() -> frozenset[str]:
    """The zones this server's time zone database holds (read once: it walks
    the file system)."""
    return frozenset(available_timezones())


def _zone_problem(name: str) -> str | None:
    """Why ``name`` is no usable zone, or None when it is one."""
    if not name:
        return "The time zone is empty."
    if len(name) > TZ_MAX_CHARS:
        return f"A time zone name has at most {TZ_MAX_CHARS} characters."
    if name not in _known_zones():
        return f"Unknown time zone {name!r}."
    return None


class Schedule(BaseModel, frozen=True):
    """A copy's Keep updated schedule, as stored on ``connection_layer``.

    ``time`` is for daily only (None is at night), ``weekday`` (1 is Monday)
    is required for weekly and ``monthday`` for monthly, and neither is
    allowed anywhere else. ``tz`` is the zone the browser sent; None falls
    back to the deployment's ``TZ``, else UTC.
    """

    freq: ScheduleFreq
    time: FixedTime | None = None
    weekday: int | None = Field(default=None, ge=1, le=7)
    monthday: Monthday | None = None
    tz: str | None = None

    @field_validator("tz")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        problem = _zone_problem(value)
        if problem:
            raise ValueError(problem)
        return value

    @model_validator(mode="after")
    def _shape(self) -> "Schedule":
        if self.time is not None and self.freq != "daily":
            raise ValueError("A time of day is for daily schedules only.")
        if (self.weekday is not None) != (self.freq == "weekly"):
            raise ValueError("A weekly schedule needs a weekday; others take none.")
        if (self.monthday is not None) != (self.freq == "monthly"):
            raise ValueError(
                "A monthly schedule needs a day of the month; others take none."
            )
        return self


def slot_minute(layer_id: UUID, modulo: int) -> int:
    """The layer's minute inside a window of ``modulo`` minutes.

    From a hash of the id, so it is the same in every process (Python's
    ``hash`` is salted per process).
    """
    digest = hashlib.sha256(layer_id.bytes).digest()
    return int.from_bytes(digest[:8], "big") % modulo


@functools.cache
def _default_zone(name: str | None) -> ZoneInfo:
    """The deployment's ``TZ`` as a zone; unset, empty or unknown is UTC.

    Cached, so an unknown name is logged once per process, not once per row.
    """
    if not name:
        return _UTC
    problem = _zone_problem(name)
    if problem:
        logger.warning("TZ %r is not a usable time zone, using UTC: %s", name, problem)
        return _UTC
    return ZoneInfo(name)


def zone_of(schedule: Schedule, default_tz: str | None) -> ZoneInfo:
    """The zone a schedule's slots are in: its own, else the deployment's
    ``TZ`` when that is a known zone, else UTC."""
    if schedule.tz:
        return ZoneInfo(schedule.tz)
    return _default_zone(default_tz)


def _require_aware(value: dt.datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _instant(wall: dt.datetime, zone: ZoneInfo) -> dt.datetime:
    """A naive local wall-clock time as one real UTC instant (fold=0: a gap
    moves it forward by the gap, a repeat takes the first occurrence)."""
    return wall.replace(tzinfo=zone, fold=0).astimezone(dt.timezone.utc)


def _day_offset(schedule: Schedule, layer_id: UUID) -> dt.timedelta:
    """The slot's wall-clock time on its day, as time since local midnight."""
    if schedule.time is not None:
        hours, minutes = (int(part) for part in schedule.time.split(":"))
        spread = slot_minute(layer_id, FIXED_SPREAD_MINUTES)
        return dt.timedelta(hours=hours, minutes=minutes + spread)
    return dt.timedelta(minutes=slot_minute(layer_id, NIGHT_MINUTES))


def _is_slot_day(schedule: Schedule, day: dt.date) -> bool:
    if schedule.freq == "weekly":
        return day.isoweekday() == schedule.weekday
    if schedule.freq == "monthly":
        return day.day == schedule.monthday
    return True


def next_refresh_at(
    schedule: Schedule,
    layer_id: UUID,
    *,
    after: dt.datetime,
    default_tz: str | None = None,
) -> dt.datetime | None:
    """The layer's first slot strictly after ``after``, in UTC; None when Off.

    Hourly is minute ``slot_minute(id, 60)`` of every hour, counted in UTC,
    so every real hour has exactly one slot across daylight saving changes.
    The other frequencies are wall-clock times in the schedule's zone: the
    night slot (local midnight plus ``slot_minute(id, 300)`` minutes) on every
    day, on the chosen weekday or on the chosen day of the month, or a fixed
    daily time plus ``slot_minute(id, 10)`` minutes.
    """
    _require_aware(after, "after")
    if schedule.freq == "off":
        return None
    after_utc = after.astimezone(dt.timezone.utc)

    if schedule.freq == "hourly":
        slot = after_utc.replace(
            minute=slot_minute(layer_id, 60), second=0, microsecond=0
        )
        if slot <= after_utc:
            slot += dt.timedelta(hours=1)
        return slot

    zone = zone_of(schedule, default_tz)
    offset = _day_offset(schedule, layer_id)
    first_day = after_utc.astimezone(zone).date()
    for days in range(_SCAN_DAYS[schedule.freq]):
        day = first_day + dt.timedelta(days=days)
        if not _is_slot_day(schedule, day):
            continue
        slot = _instant(dt.datetime.combine(day, dt.time()) + offset, zone)
        if slot > after_utc:
            return slot
    raise AssertionError(f"no slot found for {schedule!r} after {after!r}")


def failing_horizon(
    schedule: Schedule, *, at: dt.datetime, default_tz: str | None = None
) -> dt.datetime:
    """Until when a connection's failure at ``at`` counts for its other layers.

    The end of the night window ``at`` falls in (05:00 local); within the next
    hour for hourly schedules and for any ``at`` outside a night window.
    """
    _require_aware(at, "at")
    at_utc = at.astimezone(dt.timezone.utc)
    if schedule.freq != "hourly":
        zone = zone_of(schedule, default_tz)
        local = at_utc.astimezone(zone)
        if local.time() < _NIGHT_END:
            return _instant(dt.datetime.combine(local.date(), _NIGHT_END), zone)
    return at_utc + dt.timedelta(hours=1)


def _stored_time(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    return str(value)[:5]


@functools.lru_cache(maxsize=256)
def _stored_zone(name: str | None) -> str | None:
    """A stored zone, or None when the server no longer knows it.

    Cached, so a due row with such a zone logs once per process, not once
    per dispatcher tick.
    """
    if name is not None and _zone_problem(name):
        logger.warning("Stored schedule zone %r is unknown, using the default", name)
        return None
    return name


@functools.lru_cache(maxsize=256)
def _warn_broken_row(freq: str, fields: tuple[str, ...]) -> None:
    """Log a broken row shape once per process, not once per row and tick."""
    logger.warning(
        "Stored schedule %r is broken (%s); the layer reads as off",
        freq,
        ", ".join(fields),
    )


def _broken_fields(
    fields: Mapping[str, Any], error: ValidationError
) -> tuple[str, ...]:
    """The ``schedule_*`` columns that make a stored row no valid schedule."""
    names = {f"schedule_{issue['loc'][0]}" for issue in error.errors() if issue["loc"]}
    if fields["freq"] == "weekly" and fields["weekday"] is None:
        names.add("schedule_weekday")
    if fields["freq"] == "monthly" and fields["monthday"] is None:
        names.add("schedule_monthday")
    return tuple(sorted(names))


def schedule_from_row(row: Mapping[str, Any]) -> Schedule:
    """The schedule of a ``connection_layer`` row (its ``schedule_*`` columns).

    Never raises for what a row holds, since the dispatcher reads every due row
    with this and one row must not break a tick:

    - a field the row's frequency does not use is left out;
    - a zone the server's time zone database does not know counts as unset;
    - a row that is still no valid schedule (weekly without a weekday, monthly
      without a day of the month, an unknown frequency or value) reads as off,
      with its zone kept: no slot is computed and no day is made up. A warning
      naming the broken columns is logged once per frequency and set of broken
      columns.

    Input from people is validated with ``Schedule`` itself, which is strict.
    """
    freq = row.get("schedule_freq")
    fields = {
        "freq": freq,
        "time": _stored_time(row.get("schedule_time")) if freq == "daily" else None,
        "weekday": row.get("schedule_weekday") if freq == "weekly" else None,
        "monthday": row.get("schedule_monthday") if freq == "monthly" else None,
        "tz": _stored_zone(row.get("schedule_tz") or None),
    }
    try:
        return Schedule.model_validate(fields)
    except ValidationError as error:
        _warn_broken_row(str(freq), _broken_fields(fields, error))
        return Schedule(freq="off", tz=fields["tz"])


_DAILY_AT_NIGHT = Schedule(freq="daily")
_OFF = Schedule(freq="off")

#: The schedule new copies of a connector get when the connection names none
#: (spec 6). Live kinds have no schedule.
CONNECTOR_DEFAULTS: dict[str, Schedule] = {
    "wfs": _DAILY_AT_NIGHT,
    "ogc": _DAILY_AT_NIGHT,
    "wms": _OFF,
    "wmts": _OFF,
    "xyz": _OFF,
    "cog": _OFF,
    "ogcapi_tiles": _OFF,
    "vector_tiles": _OFF,
}
