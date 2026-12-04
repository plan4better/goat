"""Keep updated in core: which layers are copies of a connection entry, and
the schedule a person sets on them (connectors phase 2 spec 12.1, 12.7, 12.9).

A copy is a layer with a `connection_layer` row of a copy kind (a WFS
connection, standalone or a child of an OGC services entry), whatever its
layer type: a feature type without a geometry is copied as a table. Its schedule
columns are written here directly (planner's call 29); the run lifecycle and
the engine's own writes stay with goatlib's `refresh_store`. Slots come from
goatlib's `next_refresh_at`, the function the dispatcher and the refresh job
use, so all three agree.

"Edits since the last refresh" is decided by the database clock, as the
refresh job decides it: `layer.updated_at` against `last_success_at`, both
stamped by PostgreSQL's `now()`. A copy without a recorded good read counts
as edited, as it does for the job.

The engine runs in AUTOCOMMIT, and a run that ends writes the same rows
(failure count, pause, review), so a schedule is read and written on one
`session_manager.transaction()` connection with the rows locked: a run that
ends meanwhile waits, and the schedule never writes back a stale count or
status. Rows are locked in `layer_id` order, the order every writer of
copies locks them in (goatlib's `refresh_store`), so two writers of an
overlapping set never deadlock; callers get them by name.
"""

import functools
import logging
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from uuid import UUID

from goatlib.connections.refresh import PAUSE_AFTER, STOPS_SCHEDULE
from goatlib.connections.schedule import CONNECTOR_DEFAULTS, Schedule, next_refresh_at
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from core.core.config import settings
from core.schemas.keep_updated import ScheduleDefault

logger = logging.getLogger(__name__)

#: Connection kinds whose layers are copies that can be kept updated.
COPY_KINDS: tuple[str, ...] = ("wfs",)

Db = AsyncSession | AsyncConnection


@dataclass(frozen=True)
class CopyRow:
    """A copy's `connection_layer` row with what its layer and connection
    say about it."""

    layer_id: UUID
    connection_id: UUID
    #: The entry the copy belongs to: the connection, or its OGC parent.
    entry_id: UUID
    kind: str
    name: str
    #: The layer's owner.
    user_id: UUID | None
    resource: Any
    schedule_freq: str
    schedule_time: time | None
    schedule_weekday: int | None
    schedule_monthday: int | None
    schedule_tz: str | None
    next_refresh_at: datetime | None
    refresh_status: str | None
    failure_count: int
    last_refresh_at: datetime | None
    last_success_at: datetime | None
    review: Any
    #: `review.reason`, or None without a review.
    review_reason: str | None
    layer_updated_at: datetime | None
    #: Whether the layer changed in GOAT since its last good read (or no
    #: good read is recorded), by the database clock.
    edited: bool
    #: Whether the user the rows were read for may write the layer; None
    #: when they were read for nobody.
    can_write: bool | None = None

    @property
    def scheduled(self) -> bool:
        return self.schedule_freq != "off"


@functools.lru_cache(maxsize=256)
def _warn_broken_default(entry_id: UUID) -> None:
    """Log a stored default that no longer validates once per process and
    entry, not once per Apply."""
    logger.warning(
        "Connection %s has a default schedule that is no longer valid; "
        "its connector's default is used",
        entry_id,
    )


def entry_default(entry_id: UUID, kind: str, stored: Any) -> ScheduleDefault:
    """The schedule "Apply to all" gives an entry's copies: its stored
    `default_schedule`, else its connector's (Off for a kind without one).
    A stored default that no longer validates (a rule narrowed since it was
    saved) counts as unset, as `schedule_from_row` reads a broken row: one
    bad value never breaks the route."""
    if stored is not None:
        try:
            return ScheduleDefault.model_validate(stored)
        except ValidationError:
            _warn_broken_default(entry_id)
    connector = CONNECTOR_DEFAULTS.get(kind, Schedule(freq="off"))
    return ScheduleDefault.model_validate(connector.model_dump(exclude={"tz"}))


def _copies_sql(where: str, *, for_user: bool, lock: bool) -> str:
    s = settings.SCHEMA
    can_write = (
        f", {s}.can('layer', cl.layer_id, :user_id, 'write') AS can_write"
        if for_user
        else ""
    )
    return f"""
SELECT cl.layer_id, cl.connection_id, COALESCE(c.parent_id, c.id) AS entry_id,
       c.kind, l.name, l.user_id, cl.resource,
       cl.schedule_freq, cl.schedule_time, cl.schedule_weekday,
       cl.schedule_monthday, cl.schedule_tz, cl.next_refresh_at,
       cl.refresh_status, cl.failure_count, cl.last_refresh_at,
       cl.last_success_at, cl.review, cl.review->>'reason' AS review_reason,
       l.updated_at AS layer_updated_at,
       (cl.last_success_at IS NULL OR l.updated_at > cl.last_success_at) AS edited
       {can_write}
  FROM {s}.connection_layer cl
  JOIN {s}.connection c ON c.id = cl.connection_id
  JOIN {s}.layer l ON l.id = cl.layer_id
 WHERE c.kind = ANY(:kinds)
   AND l.deleted_at IS NULL
   AND {where}
 ORDER BY cl.layer_id
{"FOR UPDATE OF cl" if lock else ""}
"""


def _rows(result: Any) -> list[CopyRow]:
    """By layer name; the statement reads (and locks) them by `layer_id`."""
    rows = [CopyRow(**row._mapping) for row in result]
    return sorted(rows, key=lambda row: (row.name.lower(), row.layer_id))


async def copies_of_entry(
    db: Db,
    entry_id: UUID,
    *,
    user_id: UUID | None = None,
    lock: bool = False,
) -> list[CopyRow]:
    """The copies of the connection entry `entry_id`: its own and its
    children's, trashed layers left out, by layer name. No access check;
    with `user_id`, each row says whether that user may write the layer
    (`can_write`). `lock` holds the rows until the transaction ends."""
    return _rows(
        await db.execute(
            text(
                _copies_sql(
                    "COALESCE(c.parent_id, c.id) = :entry",
                    for_user=user_id is not None,
                    lock=lock,
                )
            ),
            {
                "kinds": list(COPY_KINDS),
                "entry": entry_id,
                **({"user_id": user_id} if user_id is not None else {}),
            },
        )
    )


async def copy_of_layer(
    db: Db, layer_id: UUID, *, lock: bool = False
) -> CopyRow | None:
    """The layer's `CopyRow`, None when it is no copy (no `connection_layer`
    row, a live kind, a purged connection, or a trashed layer)."""
    rows = _rows(
        await db.execute(
            text(_copies_sql("cl.layer_id = :layer", for_user=False, lock=lock)),
            {"kinds": list(COPY_KINDS), "layer": layer_id},
        )
    )
    return rows[0] if rows else None


async def database_now(db: Db) -> datetime:
    """The database's `now()`, the clock every run stamp is taken from."""
    value: datetime = (await db.execute(text("SELECT now()"))).scalar_one()
    return value


def turns_on(copy: CopyRow, schedule: Schedule) -> bool:
    return not copy.scheduled and schedule.freq != "off"


def asks_before(copy: CopyRow, schedule: Schedule) -> bool:
    """Whether setting `schedule` replaces edits made in GOAT, so the
    person is asked first: turning the schedule on for an edited copy. A
    copy that is kept updated already is read-only (P7)."""
    return turns_on(copy, schedule) and copy.edited


def schedule_columns(
    copy: CopyRow, schedule: Schedule, *, now: datetime
) -> dict[str, Any]:
    """The `connection_layer` columns setting `schedule` writes.

    - The schedule's own columns, with what its frequency does not use
      cleared.
    - Turning it on, or off: `failure_count` 0, and a paused copy comes back
      to Needs review while a review is pending, else Updated. A copy
      un-pauses by having its schedule set again; an Off copy has nothing to
      pause.
    - `next_refresh_at`: the first slot after `now` in the schedule's zone,
      else the deployment's `TZ`; None while Off, while a copy that stays on
      is paused (it waits for a fix), and while a review that stops the
      schedule holds.
    """
    resets = turns_on(copy, schedule) or schedule.freq == "off"
    failure_count = 0 if resets else copy.failure_count
    status = copy.refresh_status
    if resets and status == "paused":
        status = "needs_review" if copy.review is not None else "updated"
    stays_paused = not resets and (
        copy.refresh_status == "paused" or copy.failure_count >= PAUSE_AFTER
    )
    if schedule.freq == "off" or stays_paused or copy.review_reason in STOPS_SCHEDULE:
        next_at = None
    else:
        next_at = next_refresh_at(
            schedule, copy.layer_id, after=now, default_tz=settings.TZ
        )
    hours_minutes = (
        time.fromisoformat(schedule.time) if schedule.time is not None else None
    )
    return {
        "schedule_freq": schedule.freq,
        "schedule_time": hours_minutes,
        "schedule_weekday": schedule.weekday,
        "schedule_monthday": schedule.monthday,
        "schedule_tz": schedule.tz,
        "next_refresh_at": next_at,
        "failure_count": failure_count,
        "refresh_status": status,
    }


async def set_schedule(
    db: Db, copy: CopyRow, schedule: Schedule, *, now: datetime
) -> Any:
    """Store `schedule` on `copy` in one statement (`schedule_columns`);
    returns the row's schedule columns. `copy` is read with its row locked
    in the same transaction."""
    values = schedule_columns(copy, schedule, now=now)
    assignments = ", ".join(f"{column} = :{column}" for column in values)
    return (
        await db.execute(
            text(
                f"UPDATE {settings.SCHEMA}.connection_layer SET {assignments} "
                "WHERE layer_id = :layer_id RETURNING schedule_freq, schedule_time, "
                "schedule_weekday, schedule_monthday, schedule_tz, next_refresh_at"
            ),
            {**values, "layer_id": copy.layer_id},
        )
    ).one()
