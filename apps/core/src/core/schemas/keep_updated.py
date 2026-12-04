"""Request and response shapes of Keep updated schedules (connectors phase 2
spec 12.1).

What people send is checked with goatlib's ``Schedule``, the one rule the
dispatcher and the refresh job compute slots with: a weekly schedule needs a
weekday, a monthly one a day of the month, a time of day is for daily only,
and a zone must be one the server knows. Read shapes take what a row holds as
it is.
"""

from datetime import datetime, time
from typing import Any, Self

from goatlib.connections.schedule import (
    FixedTime,
    Monthday,
    Schedule,
    ScheduleFreq,
)
from pydantic import BaseModel, ValidationError, model_validator


def _checked(fields: dict[str, Any]) -> Schedule:
    """``fields`` as a ``Schedule``; ValueError with its first problem (a 422)
    when they are none."""
    try:
        return Schedule.model_validate(fields)
    except ValidationError as error:
        raise ValueError(error.errors()[0]["msg"].removeprefix("Value error, "))


class ScheduleDefault(BaseModel):
    """A schedule without a zone: a connection's "Default for new layers"
    (`connection.default_schedule`). Each copy it is applied to keeps the
    zone of whoever applies it."""

    freq: ScheduleFreq
    #: Daily only: 06:00, 12:00 or 18:00; None is at night.
    time: FixedTime | None = None
    #: Weekly only: 1 (Monday) to 7.
    weekday: int | None = None
    #: Monthly only: 1, 5, 10, 15, 20 or 28.
    monthday: Monthday | None = None

    @model_validator(mode="after")
    def _shape(self) -> Self:
        _checked(self.model_dump(include={"freq", "time", "weekday", "monthday"}))
        return self

    def schedule(self, tz: str | None = None) -> Schedule:
        """This schedule in the zone ``tz`` (None: the deployment's)."""
        return _checked(
            {
                **self.model_dump(include={"freq", "time", "weekday", "monthday"}),
                "tz": tz,
            }
        )


class ScheduleIn(ScheduleDefault):
    """`PUT /layer/{id}/schedule`: a copy's schedule with the browser's zone."""

    #: The browser's IANA zone; None falls back to the deployment's `TZ`.
    tz: str | None = None
    #: Turn the schedule on although the copy has edits since its last good
    #: read, which the next refresh replaces (spec 12.9).
    confirm_replace_edits: bool = False

    @model_validator(mode="after")
    def _shape(self) -> Self:
        _checked(self.model_dump(include={"freq", "time", "weekday", "monthday", "tz"}))
        return self


class ScheduleOut(BaseModel):
    """A copy's stored schedule and when it next refreshes (None while Off,
    paused or stopped by a review)."""

    freq: str
    time: str | None = None
    weekday: int | None = None
    monthday: int | None = None
    tz: str | None = None
    next_refresh_at: datetime | None = None

    @classmethod
    def of(cls, row: Any) -> "ScheduleOut":
        """From a ``connection_layer`` row (its ``schedule_*`` columns)."""
        stored: time | None = row.schedule_time
        return cls(
            freq=row.schedule_freq,
            time=stored.strftime("%H:%M") if stored is not None else None,
            weekday=row.schedule_weekday,
            monthday=row.schedule_monthday,
            tz=row.schedule_tz,
            next_refresh_at=row.next_refresh_at,
        )


class ScheduleApplyIn(BaseModel):
    """`POST /connection/{id}/schedule/apply`: "Apply to all"."""

    #: Also the copies with edits since their last good read.
    confirm_replace_edits: bool = False
    #: The browser's IANA zone, stored on every copy it is applied to.
    tz: str | None = None

    @model_validator(mode="after")
    def _zone(self) -> Self:
        _checked({"freq": "off", "tz": self.tz})
        return self


class ScheduleApplyResult(BaseModel):
    """What "Apply to all" did with each copy of the entry; the three counts
    do not overlap."""

    #: Copies that got the default.
    applied: int
    #: Copies the caller may not write.
    skipped: int
    #: Copies the caller may write, left out for their edits since their last
    #: good read (0 when the request confirms replacing them).
    with_edits: int
