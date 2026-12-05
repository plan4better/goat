"""Refresh slots of kept-updated copies: per layer, per schedule, per time zone."""

import logging
from collections.abc import Iterator
from datetime import datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from goatlib.connections import schedule as schedule_module
from goatlib.connections.schedule import (
    CONNECTOR_DEFAULTS,
    FIXED_TIMES,
    MONTHDAYS,
    Schedule,
    failing_horizon,
    next_refresh_at,
    schedule_from_row,
    slot_minute,
    zone_of,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit

BER = "Europe/Berlin"
NYC = "America/New_York"


@pytest.fixture(autouse=True)
def fresh_caches() -> Iterator[None]:
    """The zone and broken-row caches log once per process; clear them so a
    test that counts warnings does not depend on which test ran first."""
    caches = (
        schedule_module._default_zone,
        schedule_module._stored_zone,
        schedule_module._warn_broken_row,
    )
    for cache in caches:
        cache.cache_clear()
    yield
    for cache in caches:
        cache.cache_clear()


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_slot_minutes_are_stable() -> None:
    assert slot_minute(UUID(int=1), 300) == 211
    assert slot_minute(UUID(int=1), 60) == 31
    assert slot_minute(UUID(int=1), 10) == 1
    assert slot_minute(UUID(int=4), 300) == 148


def test_daily_night() -> None:
    # 03:31 CET
    assert next_refresh_at(
        Schedule(freq="daily", tz=BER), UUID(int=1), after=utc(2026, 12, 1, 12, 0)
    ) == utc(2026, 12, 2, 2, 31)


def test_hourly() -> None:
    assert next_refresh_at(
        Schedule(freq="hourly"), UUID(int=1), after=utc(2026, 12, 1, 12, 40)
    ) == utc(2026, 12, 1, 13, 31)


def test_hourly_same_hour_before_slot() -> None:
    assert next_refresh_at(
        Schedule(freq="hourly"), UUID(int=1), after=utc(2026, 12, 1, 12, 10)
    ) == utc(2026, 12, 1, 12, 31)


def test_slot_is_strictly_after() -> None:
    assert next_refresh_at(
        Schedule(freq="hourly"), UUID(int=1), after=utc(2026, 12, 1, 12, 31)
    ) == utc(2026, 12, 1, 13, 31)
    assert next_refresh_at(
        Schedule(freq="daily", tz=BER), UUID(int=1), after=utc(2026, 12, 2, 2, 31)
    ) == utc(2026, 12, 3, 2, 31)


def test_fixed_time() -> None:
    assert next_refresh_at(
        Schedule(freq="daily", time="06:00", tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 1, 12, 0),
    ) == utc(2026, 12, 2, 5, 1)


def test_fixed_time_later_today_in_a_zone_west_of_utc() -> None:
    # 2026-12-02 03:00 UTC is still 2026-12-01 17:00 in Honolulu, so 18:01
    # local of that day (04:01 UTC) is the next slot, not the one a day later.
    assert next_refresh_at(
        Schedule(freq="daily", time="18:00", tz="Pacific/Honolulu"),
        UUID(int=1),
        after=utc(2026, 12, 2, 3, 0),
    ) == utc(2026, 12, 2, 4, 1)


def test_weekly_monday() -> None:
    assert next_refresh_at(
        Schedule(freq="weekly", weekday=1, tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 1, 12, 0),
    ) == utc(2026, 12, 7, 2, 31)


def test_monthly_same_day_before_slot() -> None:
    assert next_refresh_at(
        Schedule(freq="monthly", monthday=1, tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 1, 1, 0),
    ) == utc(2026, 12, 1, 2, 31)


def test_monthly_next_month() -> None:
    assert next_refresh_at(
        Schedule(freq="monthly", monthday=1, tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 1, 12, 0),
    ) == utc(2027, 1, 1, 2, 31)


def test_spring_gap() -> None:
    # 02:28 does not exist; 03:28 CEST
    assert next_refresh_at(
        Schedule(freq="daily", tz=BER), UUID(int=4), after=utc(2027, 3, 27, 12, 0)
    ) == utc(2027, 3, 28, 1, 28)


def test_autumn_repeat() -> None:
    # the first 02:28 (CEST)
    assert next_refresh_at(
        Schedule(freq="daily", tz=BER), UUID(int=4), after=utc(2027, 10, 30, 12, 0)
    ) == utc(2027, 10, 31, 0, 28)


def test_winter() -> None:
    assert next_refresh_at(
        Schedule(freq="daily", tz=BER), UUID(int=4), after=utc(2027, 1, 9, 12, 0)
    ) == utc(2027, 1, 10, 1, 28)


def test_no_zone_falls_back() -> None:
    schedule = Schedule(freq="daily")
    after = utc(2026, 12, 1, 12, 0)
    assert next_refresh_at(schedule, UUID(int=1), after=after, default_tz=None) == utc(
        2026, 12, 2, 3, 31
    )
    assert next_refresh_at(schedule, UUID(int=1), after=after, default_tz=BER) == utc(
        2026, 12, 2, 2, 31
    )
    assert next_refresh_at(
        schedule, UUID(int=1), after=after, default_tz="Not/AZone"
    ) == utc(2026, 12, 2, 3, 31)
    assert next_refresh_at(schedule, UUID(int=1), after=after, default_tz="") == utc(
        2026, 12, 2, 3, 31
    )


def test_zone_of() -> None:
    assert zone_of(Schedule(freq="daily", tz=BER), "America/New_York") == ZoneInfo(BER)
    assert zone_of(Schedule(freq="daily"), "America/New_York") == ZoneInfo(
        "America/New_York"
    )
    assert zone_of(Schedule(freq="daily"), None) == ZoneInfo("UTC")
    assert zone_of(Schedule(freq="daily"), "") == ZoneInfo("UTC")
    assert zone_of(Schedule(freq="daily"), "Not/AZone") == ZoneInfo("UTC")


@pytest.mark.parametrize("tz", ["Mars/Phobos", "", "A" * 200])
def test_bad_zone_refused(tz: str) -> None:
    with pytest.raises(ValidationError):
        Schedule(freq="daily", tz=tz)


@pytest.mark.parametrize(
    "fields",
    [
        {"freq": "weekly"},
        {"freq": "monthly"},
        {"freq": "daily", "weekday": 2},
        {"freq": "monthly", "monthday": 2},
        {"freq": "hourly", "time": "06:00"},
        {"freq": "weekly", "weekday": 8},
        {"freq": "weekly", "weekday": 0},
        {"freq": "daily", "time": "07:00"},
        {"freq": "off", "time": "06:00"},
        {"freq": "daily", "monthday": 5},
        {"freq": "yearly"},
    ],
)
def test_shape_rules(fields: dict) -> None:
    with pytest.raises(ValidationError):
        Schedule(**fields)


def test_valid_shapes() -> None:
    Schedule(freq="off")
    Schedule(freq="hourly", tz=BER)
    Schedule(freq="daily", time="18:00")
    Schedule(freq="weekly", weekday=7)
    Schedule(freq="monthly", monthday=28)


def test_every_night_slot_in_window() -> None:
    # 2027-03-28 is the spring change
    for n in range(2000):
        slot = next_refresh_at(
            Schedule(freq="daily", tz=BER), UUID(int=n), after=utc(2027, 3, 27, 12, 0)
        )
        assert slot is not None
        local = slot.astimezone(ZoneInfo(BER))
        assert local.date().isoformat() == "2027-03-28"
        assert time(0) <= local.time() < time(5)


def test_off() -> None:
    assert (
        next_refresh_at(Schedule(freq="off"), UUID(int=1), after=utc(2026, 12, 1))
        is None
    )


def test_naive_after_refused() -> None:
    with pytest.raises(ValueError):
        next_refresh_at(
            Schedule(freq="daily"), UUID(int=1), after=datetime(2026, 12, 1)
        )


def test_failing_horizon() -> None:
    assert failing_horizon(
        Schedule(freq="daily", tz=BER), at=utc(2026, 12, 2, 2, 0)
    ) == utc(2026, 12, 2, 4, 0)
    assert failing_horizon(Schedule(freq="hourly"), at=utc(2026, 12, 2, 2, 0)) == utc(
        2026, 12, 2, 3, 0
    )


def test_failing_horizon_outside_the_night() -> None:
    # 13:00 CET is no night window: within the next hour.
    assert failing_horizon(
        Schedule(freq="daily", tz=BER), at=utc(2026, 12, 2, 12, 0)
    ) == utc(2026, 12, 2, 13, 0)


def test_schedule_from_row() -> None:
    row = {
        "schedule_freq": "daily",
        "schedule_time": time(6, 0),
        "schedule_weekday": None,
        "schedule_monthday": None,
        "schedule_tz": BER,
    }
    assert schedule_from_row(row) == Schedule(freq="daily", time="06:00", tz=BER)
    assert schedule_from_row(
        {"schedule_freq": "weekly", "schedule_weekday": 3, "schedule_tz": None}
    ) == Schedule(freq="weekly", weekday=3)
    assert schedule_from_row(
        {"schedule_freq": "monthly", "schedule_monthday": 15}
    ) == Schedule(freq="monthly", monthday=15)


def test_schedule_from_row_tolerates_stale_columns() -> None:
    """A stored row is read whatever it holds: fields its frequency does not
    use are left out, and a zone the server no longer knows counts as unset."""
    row = {
        "schedule_freq": "off",
        "schedule_time": time(12, 0),
        "schedule_weekday": 2,
        "schedule_monthday": 5,
        "schedule_tz": "Mars/Phobos",
    }
    assert schedule_from_row(row) == Schedule(freq="off")
    assert schedule_from_row({"schedule_freq": "daily", "schedule_tz": ""}) == Schedule(
        freq="daily"
    )


def test_connector_defaults() -> None:
    assert CONNECTOR_DEFAULTS["wfs"] == Schedule(freq="daily")
    assert CONNECTOR_DEFAULTS["ogc"] == Schedule(freq="daily")
    for live in ("wms", "wmts", "xyz", "cog", "ogcapi_tiles", "vector_tiles"):
        assert CONNECTOR_DEFAULTS[live] == Schedule(freq="off")


def test_weekly_strictly_after() -> None:
    # after exactly the Monday slot: the next Monday
    assert next_refresh_at(
        Schedule(freq="weekly", weekday=1, tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 7, 2, 31),
    ) == utc(2026, 12, 14, 2, 31)


def test_monthly_strictly_after() -> None:
    assert next_refresh_at(
        Schedule(freq="monthly", monthday=1, tz=BER),
        UUID(int=1),
        after=utc(2026, 12, 1, 2, 31),
    ) == utc(2027, 1, 1, 2, 31)


def test_monthday_28_across_february() -> None:
    schedule = Schedule(freq="monthly", monthday=28, tz=BER)
    february = next_refresh_at(schedule, UUID(int=1), after=utc(2027, 1, 28, 12, 0))
    assert february == utc(2027, 2, 28, 2, 31)  # 03:31 CET
    # 2027-03-28 is the spring change; 03:31 is after the gap, so CEST
    assert next_refresh_at(schedule, UUID(int=1), after=february) == utc(
        2027, 3, 28, 1, 31
    )


def test_new_york_spring_gap() -> None:
    # 2027-03-14 02:28 does not exist in New York; 03:28 EDT
    assert next_refresh_at(
        Schedule(freq="daily", tz=NYC), UUID(int=4), after=utc(2027, 3, 13, 17, 0)
    ) == utc(2027, 3, 14, 7, 28)


def test_new_york_autumn_repeat() -> None:
    # slot_minute(UUID(int=0), 300) == 69: 01:09, which 2027-11-07 has twice;
    # the first is EDT (05:09 UTC), not EST (06:09 UTC)
    assert slot_minute(UUID(int=0), 300) == 69
    assert next_refresh_at(
        Schedule(freq="daily", tz=NYC), UUID(int=0), after=utc(2027, 11, 6, 17, 0)
    ) == utc(2027, 11, 7, 5, 9)


@pytest.mark.parametrize(
    "schedule",
    [
        Schedule(freq="weekly", weekday=3, tz=BER),
        Schedule(freq="monthly", monthday=15, tz=BER),
        Schedule(freq="off", tz=BER),
    ],
)
def test_failing_horizon_other_frequencies(schedule: Schedule) -> None:
    # 03:00 CET is in the night: until 05:00 CET; 13:00 CET is not: one hour
    assert failing_horizon(schedule, at=utc(2026, 12, 2, 2, 0)) == utc(
        2026, 12, 2, 4, 0
    )
    assert failing_horizon(schedule, at=utc(2026, 12, 2, 12, 0)) == utc(
        2026, 12, 2, 13, 0
    )


SWEEP_SCHEDULES = [
    Schedule(freq="hourly"),
    Schedule(freq="daily"),
    *(Schedule(freq="daily", time=fixed) for fixed in FIXED_TIMES),
    *(Schedule(freq="weekly", weekday=day) for day in range(1, 8)),
    *(Schedule(freq="monthly", monthday=day) for day in MONTHDAYS),
]
SWEEP_AFTER = [
    utc(2026, 12, 31, 23, 30),
    utc(2027, 3, 13, 12, 0),  # the day before New York's spring change
    utc(2027, 3, 27, 23, 0),  # the night of Berlin's spring change
    utc(2027, 10, 30, 22, 0),  # the night of Berlin's autumn change
    utc(2027, 11, 6, 18, 0),  # the day before New York's autumn change
]


@pytest.mark.parametrize("zone", [BER, NYC, "Asia/Kolkata"])
def test_sweep_invariants(zone: str) -> None:
    local_zone = ZoneInfo(zone)
    for shape in SWEEP_SCHEDULES:
        schedule = shape.model_copy(update={"tz": zone})
        for after in SWEEP_AFTER:
            for n in range(25):
                slot = next_refresh_at(schedule, UUID(int=n), after=after)
                assert slot is not None and slot.utcoffset() == timedelta(0)
                assert slot > after
                local = slot.astimezone(local_zone)
                if schedule.freq == "hourly":
                    assert slot - after <= timedelta(hours=1)
                elif schedule.time is not None:
                    start = time.fromisoformat(schedule.time)
                    end = time(start.hour, 10)
                    assert start <= local.time() < end
                    assert slot - after <= timedelta(days=1)
                else:
                    assert time(0) <= local.time() < time(5)
                if schedule.freq == "daily" and schedule.time is None:
                    assert slot - after <= timedelta(days=2)
                if schedule.freq == "weekly":
                    assert local.isoweekday() == schedule.weekday
                    assert slot - after <= timedelta(days=8)
                if schedule.freq == "monthly":
                    assert local.day == schedule.monthday
                    assert slot - after <= timedelta(days=32)


@pytest.mark.parametrize(
    ("row", "broken"),
    [
        ({"schedule_freq": "weekly", "schedule_weekday": None}, "schedule_weekday"),
        ({"schedule_freq": "monthly", "schedule_monthday": None}, "schedule_monthday"),
    ],
)
def test_broken_row_reads_as_off_and_warns_once(
    row: dict, broken: str, caplog: pytest.LogCaptureFixture
) -> None:
    stored = {**row, "schedule_tz": BER}
    with caplog.at_level(logging.WARNING, logger=schedule_module.__name__):
        assert schedule_from_row(stored) == Schedule(freq="off", tz=BER)
        assert schedule_from_row(dict(stored)) == Schedule(freq="off", tz=BER)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert broken in warnings[0].getMessage()
    assert (
        next_refresh_at(schedule_from_row(stored), UUID(int=1), after=utc(2026, 12, 1))
        is None
    )


def test_broken_row_values_read_as_off() -> None:
    # values the column checks refuse, should a row hold one anyway
    assert schedule_from_row({"schedule_freq": "yearly"}) == Schedule(freq="off")
    assert schedule_from_row(
        {"schedule_freq": "weekly", "schedule_weekday": 9}
    ) == Schedule(freq="off")
    assert schedule_from_row(
        {"schedule_freq": "daily", "schedule_time": time(7, 0)}
    ) == Schedule(freq="off")
