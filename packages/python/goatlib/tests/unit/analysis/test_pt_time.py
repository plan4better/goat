"""The PT departure/arrival conversion, and the default network's days."""

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from goatlib.analysis.pt_time import (
    DEFAULT_SECONDS_OF_DAY,
    default_network_day,
    pt_anchor_unix_minutes,
)
from goatlib.config.settings import settings

TYPICAL = {"weekday": "2026-11-26", "saturday": "2026-11-21", "sunday": "2026-11-22"}

#: The Europe network's window: from Thursday 19 November 2026, four weeks.
WINDOW = {"start": "2026-11-19", "days": 28}


def _serve(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """The server's default network, as routing reads it."""
    monkeypatch.setattr(settings.routing, "pt_network_base_path", path)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No default network on the server unless a test installs one."""
    _serve(monkeypatch, str(tmp_path / "none" / "gtfs.bin"))


def _network(tmp_path: Path, info: dict | str) -> str:
    """A network whose tables' info.json is ``info``; its timetable's path."""
    tables = tmp_path / "pt_network" / "gtfs_tables"
    tables.mkdir(parents=True)
    (tables / "info.json").write_text(
        info if isinstance(info, str) else json.dumps(info)
    )
    return str(tmp_path / "pt_network" / "gtfs.bin")


def _days(path: str) -> dict:
    return {kind: default_network_day(kind, path) for kind in TYPICAL}


def _moment(minutes: int) -> datetime:
    return datetime.fromtimestamp(minutes * 60, timezone.utc)


@pytest.fixture
def typical_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's network, naming its typical days."""
    _serve(monkeypatch, _network(tmp_path, {"typical_days": TYPICAL}))


@pytest.mark.unit
@pytest.mark.parametrize("weekday", sorted(TYPICAL))
def test_weekday_resolves_to_the_networks_day(typical_network, weekday: str) -> None:
    moment = _moment(pt_anchor_unix_minutes(weekday, DEFAULT_SECONDS_OF_DAY))
    assert moment.date() == date.fromisoformat(TYPICAL[weekday])
    assert (moment.hour, moment.minute) == (7, 0)


@pytest.mark.unit
def test_date_wins_over_weekday() -> None:
    """A bundle's timetable does not contain the default network's days, so
    the picked date overrides the weekday rather than being reconciled with
    it, and needs no default network at all."""
    moment = _moment(pt_anchor_unix_minutes("saturday", 32400, "2026-03-04"))
    assert moment.date() == date(2026, 3, 4)
    assert (moment.hour, moment.minute) == (9, 0)


@pytest.mark.unit
@pytest.mark.parametrize("value", [None, "", "   ", "not-a-date", "2026-13-45"])
def test_unusable_date_falls_back_to_the_networks_day(
    typical_network, value: object
) -> None:
    """The field is free text in transit; a stray value must not fail a run
    that would have worked on the default network."""
    moment = _moment(pt_anchor_unix_minutes("sunday", DEFAULT_SECONDS_OF_DAY, value))
    assert moment.date() == date(2026, 11, 22)


@pytest.mark.unit
def test_accepts_date_and_datetime_objects() -> None:
    both = {
        pt_anchor_unix_minutes("weekday", 0, date(2026, 3, 4)),
        pt_anchor_unix_minutes("weekday", 0, datetime(2026, 3, 4, 18, 30)),
    }
    assert len(both) == 1
    assert _moment(both.pop()).date() == date(2026, 3, 4)


@pytest.mark.unit
def test_the_networks_typical_days(tmp_path: Path) -> None:
    path = _network(tmp_path, {"schema": 2, "typical_days": {"file": "t", **TYPICAL}})
    assert _days(path) == {kind: date.fromisoformat(d) for kind, d in TYPICAL.items()}
    # A kind the network does not know is a weekday.
    assert default_network_day("holiday", path) == date(2026, 11, 26)


@pytest.mark.unit
def test_a_network_without_typical_days_takes_its_windows_first_days(
    tmp_path: Path,
) -> None:
    """The first day of each kind in the window its timetable covers."""
    path = _network(tmp_path, {"schema": 2, "service_window": WINDOW})
    assert _days(path) == {
        "weekday": date(2026, 11, 19),
        "saturday": date(2026, 11, 21),
        "sunday": date(2026, 11, 22),
    }


@pytest.mark.unit
def test_typical_days_win_over_the_window(tmp_path: Path) -> None:
    path = _network(
        tmp_path,
        {"service_window": WINDOW, "typical_days": {"weekday": "2026-11-26"}},
    )
    assert _days(path) == {
        "weekday": date(2026, 11, 26),
        "saturday": date(2026, 11, 21),
        "sunday": date(2026, 11, 22),
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "info",
    [
        {"schema": 1},
        {"schema": 2, "typical_days": {"weekday": "not-a-date"}},
        {"service_window": {"start": "soon", "days": 28}},
        "{not json",
    ],
)
def test_a_network_naming_no_day_says_so(tmp_path: Path, info: dict | str) -> None:
    """No date is made up for it: any would lie outside its timetable."""
    with pytest.raises(ValueError, match="names no date to use for a weekday"):
        default_network_day("weekday", _network(tmp_path, info))


@pytest.mark.unit
def test_no_network_on_the_server_says_so() -> None:
    with pytest.raises(ValueError, match="no default public transport network"):
        pt_anchor_unix_minutes("sunday")


@pytest.mark.unit
def test_a_run_on_another_network_takes_that_ones_day(tmp_path: Path) -> None:
    """The timetable a run routes on, not the server's (which there is none
    of here)."""
    other = _network(tmp_path, {"service_window": WINDOW})
    moment = _moment(pt_anchor_unix_minutes("saturday", 0, network_path=other))
    assert moment.date() == date(2026, 11, 21)
