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

The reads (the Keep updated tab, the refresh log) take no lock and run on
the request's session. They show only the copies, and the runs of copies,
the caller can read. A copy the import made keeps `refresh_status` NULL until
its first run; every read shows it as Updated (`shown_status`).
"""

import functools
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from uuid import UUID

from goatlib.connections.refresh import (
    PAUSE_AFTER,
    STOPS_SCHEDULE,
    RefreshStatus,
    ReviewReason,
)
from goatlib.connections.schedule import CONNECTOR_DEFAULTS, Schedule, next_refresh_at
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from core.core.config import settings
from core.schemas.connection import ConnectionStatus
from core.schemas.keep_updated import (
    Banner,
    BannerKind,
    KeptUpdatedRead,
    KeptUpdatedRow,
    RefreshBatch,
    RefreshRunRead,
    ScheduleDefault,
    ScheduleOut,
)

logger = logging.getLogger(__name__)

#: Connection kinds whose layers are copies that can be kept updated.
COPY_KINDS: tuple[str, ...] = ("wfs",)
#: Connection kinds whose layers are drawn live from the service: the kinds
#: goatlib gives no schedule ("Live kinds have no schedule"), copy kinds
#: left out. The OGC services entry has a schedule for its copies and holds
#: no layers itself.
LIVE_KINDS: frozenset[str] = frozenset(
    kind
    for kind, default in CONNECTOR_DEFAULTS.items()
    if default.freq == "off" and kind not in COPY_KINDS
)

#: The tab's banners, the most urgent first (spec 12.7).
BANNER_ORDER: tuple[BannerKind, ...] = (
    "geometry_changed",
    "paused",
    "unreachable",
    "column_removed",
    "zero_rows",
    "refreshing",
)
#: The review reasons with a banner of their own.
_REVIEW_BANNERS: frozenset[ReviewReason] = frozenset(
    {"geometry_changed", "column_removed", "zero_rows"}
)
#: Connection statuses, worst first.
_STATUS_ORDER: tuple[ConnectionStatus, ...] = (
    "needs_sign_in",
    "failed",
    "unknown",
    "ok",
)
#: The statuses the tab counts as needing someone.
_ISSUES: frozenset[RefreshStatus] = frozenset({"paused", "needs_review"})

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
    #: Whether that user may read it; None when read for nobody.
    can_read: bool | None = None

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
        f", {s}.can('layer', cl.layer_id, :user_id, 'read') AS can_read"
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
    with `user_id`, each row says whether that user may read and write the
    layer (`can_read`, `can_write`). `lock` holds the rows until the
    transaction ends."""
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


# --- reads: the Keep updated tab and the refresh log --------------------------


def shown_status(stored: str | None) -> str:
    """A copy's refresh status as every read shows it: NULL (the import made
    the copy, nothing ran on it yet) is Updated."""
    return stored or "updated"


@dataclass(frozen=True)
class EntryConnection:
    """A connection of an entry (itself or an OGC service of it) as the
    banner reads it."""

    status: str
    reached_at: datetime | None


async def entry_connections(db: Db, entry_id: UUID) -> dict[UUID, EntryConnection]:
    """The entry and its services, by id."""
    rows = await db.execute(
        text(
            f"SELECT id, status, reached_at FROM {settings.SCHEMA}.connection "
            "WHERE id = :entry OR parent_id = :entry"
        ),
        {"entry": entry_id},
    )
    return {
        row.id: EntryConnection(status=row.status, reached_at=row.reached_at)
        for row in rows
    }


def _worst(statuses: Sequence[str]) -> str:
    ranked = [status for status in _STATUS_ORDER if status in statuses]
    return ranked[0] if ranked else "unknown"


def banner_of(
    copies: Sequence[CopyRow], connections: Mapping[UUID, EntryConnection]
) -> Banner | None:
    """The banner over `copies` (the rows the caller sees), the first kind of
    `BANNER_ORDER` that has a row: a held copy by its review reason, a
    paused or refreshing one by its status, and `unreachable` for the
    scheduled copies drawn from a connection whose last contact failed (a
    run that could not reach the service sets `failed`). Its connection
    status and last reach are those of the connections the rows come from."""
    affected: dict[str, list[CopyRow]] = {kind: [] for kind in BANNER_ORDER}
    for copy in copies:
        status = shown_status(copy.refresh_status)
        if status in ("paused", "refreshing"):
            affected[status].append(copy)
        elif (
            status == "needs_review"
            and copy.review_reason is not None
            and copy.review_reason in _REVIEW_BANNERS
        ):
            affected[copy.review_reason].append(copy)
        drawn_from = connections.get(copy.connection_id)
        if copy.scheduled and drawn_from is not None and drawn_from.status == "failed":
            affected["unreachable"].append(copy)
    for kind in BANNER_ORDER:
        rows = affected[kind]
        if not rows:
            continue
        sources = [
            connections[connection_id]
            for connection_id in dict.fromkeys(row.connection_id for row in rows)
            if connection_id in connections
        ]
        reached = [source.reached_at for source in sources if source.reached_at]
        return Banner(
            kind=kind,
            layer_ids=[row.layer_id for row in rows],
            connection_status=_worst([source.status for source in sources]),
            reached_at=max(reached) if reached else None,
        )
    return None


async def _feature_counts(
    db: Db, connection_ids: Sequence[UUID], layer_ids: Sequence[UUID]
) -> dict[UUID, int]:
    """The features of each copy's latest good read (an ok or unchanged run
    that recorded them). Read through the entry's connections, the index
    the log is kept by."""
    if not layer_ids:
        return {}
    rows = await db.execute(
        text(
            "SELECT DISTINCT ON (layer_id) layer_id, rows "
            f"FROM {settings.SCHEMA}.connection_refresh_run "
            "WHERE connection_id = ANY(:connections) AND layer_id = ANY(:layers) "
            "AND outcome IN ('ok', 'unchanged') AND rows IS NOT NULL "
            "ORDER BY layer_id, finished_at DESC NULLS LAST, started_at DESC"
        ),
        {"connections": list(connection_ids), "layers": list(layer_ids)},
    )
    return {row.layer_id: row.rows for row in rows}


async def _project_names(
    db: Db, layer_ids: Sequence[UUID], user_id: UUID
) -> dict[UUID, list[str]]:
    """The live projects showing each layer that `user_id` can read, by
    name (a project's name is its owner's content: it is not shown to
    someone who cannot open it)."""
    if not layer_ids:
        return {}
    s = settings.SCHEMA
    rows = await db.execute(
        text(
            "SELECT DISTINCT lp.layer_id, p.id, p.name "
            f"FROM {s}.layer_project lp JOIN {s}.project p ON p.id = lp.project_id "
            "WHERE lp.layer_id = ANY(:layers) AND p.deleted_at IS NULL "
            "AND NOT p.is_template_source "
            f"AND {s}.can('project', p.id, :user_id, 'read')"
        ),
        {"layers": list(layer_ids), "user_id": user_id},
    )
    names: dict[UUID, list[tuple[str, UUID]]] = {}
    for row in rows:
        names.setdefault(row.layer_id, []).append((row.name, row.id))
    return {
        layer_id: [
            name for name, _ in sorted(found, key=lambda p: (p[0].lower(), p[1]))
        ]
        for layer_id, found in names.items()
    }


def _source_item(resource: Any) -> str | None:
    if isinstance(resource, Mapping):
        item = resource.get("type_name")
        return item if isinstance(item, str) else None
    return None


async def kept_updated(
    db: Db, entry_id: UUID, kind: str, stored_default: Any, user_id: UUID
) -> KeptUpdatedRead:
    """The Keep updated tab of the entry `entry_id` (authorize read on it
    first): its copies `user_id` can read, the banner and count over them,
    and the default schedule."""
    copies = [
        copy
        for copy in await copies_of_entry(db, entry_id, user_id=user_id)
        if copy.can_read
    ]
    connections = await entry_connections(db, entry_id)
    layer_ids = [copy.layer_id for copy in copies]
    counts = await _feature_counts(db, list(connections), layer_ids)
    projects = await _project_names(db, layer_ids, user_id)
    rows = [
        KeptUpdatedRow(
            layer_id=copy.layer_id,
            name=copy.name,
            source_item=_source_item(copy.resource),
            schedule=ScheduleOut.of(copy),
            last_refresh_at=copy.last_refresh_at,
            last_success_at=copy.last_success_at,
            refresh_status=shown_status(copy.refresh_status),
            review=copy.review if isinstance(copy.review, dict) else None,
            failure_count=copy.failure_count,
            rows=counts.get(copy.layer_id),
            projects=projects.get(copy.layer_id, []),
            can_write=bool(copy.can_write),
        )
        for copy in copies
    ]
    return KeptUpdatedRead(
        default_schedule=entry_default(entry_id, kind, stored_default),
        connector_default=entry_default(entry_id, kind, None),
        rows=rows,
        banner=banner_of(copies, connections),
        issue_count=sum(
            1 for copy in copies if shown_status(copy.refresh_status) in _ISSUES
        ),
    )


def _refreshes_sql(schema: str) -> str:
    """The newest batches of the entry's runs with what of them the caller
    may see: runs of layers they cannot read (or in the trash) are left out
    before the batches are counted, so a batch of only such runs is gone and
    takes no place under the limit. `can` runs once per layer, not per run."""
    return f"""
WITH entry_runs AS MATERIALIZED (
    SELECT r.id, r.layer_id, r.batch_id, r.trigger, r.started_at, r.finished_at,
           r.outcome, r.reason, r.message, r.rows, r.requested_by
      FROM {schema}.connection_refresh_run r
     WHERE r.connection_id = ANY(:connections)
),
readable AS MATERIALIZED (
    SELECT l.id, l.name
      FROM {schema}.layer l
     WHERE l.id IN (SELECT DISTINCT layer_id FROM entry_runs)
       AND l.deleted_at IS NULL
       AND {schema}.can('layer', l.id, :user_id, 'read')
),
shown AS MATERIALIZED (
    SELECT er.*, rd.name AS layer_name
      FROM entry_runs er JOIN readable rd ON rd.id = er.layer_id
),
batches AS (
    SELECT batch_id,
           min(started_at) AS started_at,
           CASE WHEN bool_or(outcome = 'running') THEN NULL
                ELSE max(finished_at) END AS finished_at,
           (array_agg(trigger ORDER BY started_at, id))[1] AS trigger,
           COALESCE(bool_or(requested_by = :user_id), false) AS started_by_me
      FROM shown
     GROUP BY batch_id
     ORDER BY min(started_at) DESC, batch_id
     LIMIT :limit
)
SELECT b.batch_id, b.started_at AS batch_started_at,
       b.finished_at AS batch_finished_at, b.trigger, b.started_by_me,
       s.layer_id, s.layer_name, s.outcome, s.reason, s.rows, s.message,
       floor(extract(epoch FROM s.finished_at - s.started_at))::int AS seconds
  FROM batches b
  JOIN shown s ON s.batch_id = b.batch_id
 ORDER BY b.started_at DESC, b.batch_id, s.started_at DESC, lower(s.layer_name),
          s.layer_id
"""


async def refreshes(
    db: Db, entry_id: UUID, user_id: UUID, *, limit: int
) -> list[RefreshBatch]:
    """The Last refreshes log of the entry `entry_id` (authorize read on it
    first): its newest `limit` batches, newest first, each with its runs of
    layers `user_id` can read, newest first. Runs of a purged connection
    have lost it and are no entry's."""
    connections = list(await entry_connections(db, entry_id))
    rows = await db.execute(
        text(_refreshes_sql(settings.SCHEMA)),
        {"connections": connections, "user_id": user_id, "limit": limit},
    )
    batches: dict[UUID, RefreshBatch] = {}
    for row in rows:
        batch = batches.get(row.batch_id)
        if batch is None:
            batch = batches[row.batch_id] = RefreshBatch(
                batch_id=row.batch_id,
                started_at=row.batch_started_at,
                finished_at=row.batch_finished_at,
                trigger=row.trigger,
                started_by_me=row.started_by_me,
                runs=[],
            )
        batch.runs.append(
            RefreshRunRead(
                layer_id=row.layer_id,
                layer_name=row.layer_name,
                outcome=row.outcome,
                reason=row.reason,
                rows=row.rows,
                seconds=row.seconds,
                message=row.message,
            )
        )
    return list(batches.values())
