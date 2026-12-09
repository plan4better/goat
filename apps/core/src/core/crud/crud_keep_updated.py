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

A review action (spec 12.5, 12.6) reads the copy with its row locked too, so
it acts on the review the copy holds, not on one a run replaced since the
dialog opened. Keep it empty and Refresh anyway only set the check the next
run skips (`waive_check`, which that run consumes) and queue it now; Turn
off goes through Off as a schedule does and also drops the review. Apply
rewrites the field references of the layer and of every project layer of it
(goatlib's `rewrite_fields`, the places `columns_in_use` calls replaceable,
locked report styles included) and queues a run; a published project keeps
its snapshot until it is published again, and Apply names every one the
caller can read that still shows a replaced column.

The reads (the Keep updated tab, the refresh log) take no lock and run on
the request's session. They show only the copies, and the runs of copies,
the caller can read. A copy the import made keeps `refresh_status` NULL until
its first run; every read shows it as Updated (`shown_status`).
"""

import dataclasses
import functools
import json
import logging
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from uuid import UUID

from goatlib.connections.columns_in_use import (
    ColumnPlace,
    columns_in_use,
    replaceable,
    rewrite_fields,
)
from goatlib.connections.refresh import (
    PAUSE_AFTER,
    STOPS_SCHEDULE,
    RefreshStatus,
    ReviewReason,
)
from goatlib.connections.schedule import (
    CONNECTOR_DEFAULTS,
    Schedule,
    next_refresh_at,
    schedule_from_row,
)
from goatlib.style.parse import parse_for_write
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from core.core.config import settings
from core.schemas.connection import ConnectionStatus
from core.schemas.keep_updated import (
    Banner,
    BannerKind,
    ColumnPlaceRead,
    KeptUpdatedRead,
    KeptUpdatedRow,
    RefreshBatch,
    RefreshRunRead,
    ScheduleDefault,
    ScheduleOut,
)
from core.services.style import store_document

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
#: Connection statuses, worst first: the banner's status over several
#: connections, and the status an OGC services entry shows over its services.
STATUS_SEVERITY: tuple[ConnectionStatus, ...] = (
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

    `_unpause_sql` applies the same status and slot rules in SQL: change
    both together.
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


#: The database's `now()` as a value `_write` sets.
NOW: Any = object()


async def _write(db: Db, layer_id: UUID, values: Mapping[str, Any]) -> Any:
    """Set `values` on the copy's `connection_layer` row in one statement
    (`now()` for a value of `NOW`); returns the row's schedule columns."""
    assignments = ", ".join(
        f"{column} = now()" if value is NOW else f"{column} = :{column}"
        for column, value in values.items()
    )
    params = {column: value for column, value in values.items() if value is not NOW}
    return (
        await db.execute(
            text(
                f"UPDATE {settings.SCHEMA}.connection_layer SET {assignments} "
                "WHERE layer_id = :layer_id RETURNING schedule_freq, schedule_time, "
                "schedule_weekday, schedule_monthday, schedule_tz, next_refresh_at"
            ),
            {**params, "layer_id": layer_id},
        )
    ).one()


async def set_schedule(
    db: Db, copy: CopyRow, schedule: Schedule, *, now: datetime
) -> Any:
    """Store `schedule` on `copy` in one statement (`schedule_columns`);
    returns the row's schedule columns. `copy` is read with its row locked
    in the same transaction."""
    return await _write(db, copy.layer_id, schedule_columns(copy, schedule, now=now))


# --- reviewing a held refresh (spec 12.5, 12.6) -------------------------------

#: The review each action answers. Turn off answers any, and a copy without
#: a review too: it is the way out of every hold.
ACTION_REVIEW: dict[str, ReviewReason] = {
    "keep_empty": "zero_rows",
    "refresh_anyway": "column_removed",
    "import_as_new": "geometry_changed",
    "apply_replacements": "column_removed",
}
#: The check the next run skips, per action (`waive_check`).
WAIVES: dict[str, str] = {
    "keep_empty": "zero_rows",
    "refresh_anyway": "column_removed",
}


def answers_review(copy: CopyRow, action: str) -> bool:
    """Whether `action` answers the review `copy` holds now."""
    reason = ACTION_REVIEW.get(action)
    return reason is None or copy.review_reason == reason


def review_columns(copy: CopyRow) -> list[str]:
    """The columns a `column_removed` review names (`detail.columns`)."""
    detail = copy.review.get("detail") if isinstance(copy.review, Mapping) else None
    columns = detail.get("columns") if isinstance(detail, Mapping) else None
    if not isinstance(columns, list):
        return []
    return [column for column in columns if isinstance(column, str)]


def stored_schedule(copy: CopyRow) -> Schedule:
    """The copy's schedule as the dispatcher reads it (`schedule_from_row`):
    a row that is no valid schedule reads as Off."""
    return schedule_from_row(dataclasses.asdict(copy))


async def waive_and_queue(db: Db, copy: CopyRow, action: str) -> Any:
    """Keep it empty, Refresh anyway: the next run skips the check, and it is
    due now (the dispatcher takes a due copy whatever its status). The review
    stays until that run ends, which clears the waived check."""
    return await _write(
        db, copy.layer_id, {"waive_check": WAIVES[action], "next_refresh_at": NOW}
    )


def turn_off_columns(copy: CopyRow, *, now: datetime) -> dict[str, Any]:
    """Turn off: Keep updated Off as `schedule_columns` sets it (the count
    and the pause reset), the review and a waived check gone, the copy
    Updated; a running run's status stays until it ends. The stored zone is
    kept."""
    values = schedule_columns(
        copy, Schedule(freq="off", tz=stored_schedule(copy).tz), now=now
    )
    values.update(
        review=None,
        waive_check=None,
        refresh_status="refreshing"
        if copy.refresh_status == "refreshing"
        else "updated",
    )
    return values


async def turn_off(db: Db, copy: CopyRow, *, now: datetime) -> Any:
    return await _write(db, copy.layer_id, turn_off_columns(copy, now=now))


# --- the connection's own lifecycle (spec 12.7, 12.10) ------------------------


def _unpause_sql() -> str:
    s = settings.SCHEMA
    return f"""
UPDATE {s}.connection_layer cl
   SET refresh_status = CASE WHEN cl.review IS NULL THEN 'updated'
                             ELSE 'needs_review' END,
       failure_count = 0,
       next_refresh_at = CASE WHEN cl.review->>'reason' = ANY(:stops) THEN NULL
                              ELSE now() END
  FROM (SELECT p.layer_id
          FROM {s}.connection_layer p
          JOIN {s}.connection c ON c.id = p.connection_id
          JOIN {s}.layer l ON l.id = p.layer_id
         WHERE c.kind = ANY(:kinds)
           AND l.deleted_at IS NULL
           AND COALESCE(c.parent_id, c.id) = :entry
           AND (p.refresh_status = 'paused'
                OR (p.failure_count >= :pause_after
                    AND p.schedule_freq <> 'off'
                    AND p.refresh_status IS DISTINCT FROM 'refreshing'))
         ORDER BY p.layer_id
           FOR UPDATE OF p) paused
 WHERE cl.layer_id = paused.layer_id
RETURNING cl.layer_id
"""


async def unpause_entry(db: Db, entry_id: UUID) -> list[UUID]:
    """The connection's address or sign-in was saved (spec 12.7, "Saving
    restarts the schedule"): the entry's paused copies, its own and its
    services', count no failure and are due now, so the dispatcher starts
    them at its next tick. Paused is the engine's rule, as `schedule_columns`
    reads it: status Paused, or a scheduled copy at `PAUSE_AFTER` failures
    whatever status a later run left (a Retry of a paused copy that ended
    held keeps the count and no slot); one whose run is going on is left to
    that run. Only what the pause froze is reset: a copy still counting
    toward the pause keeps its count. A review stays for the person
    to answer, so such a copy shows Needs review again (the engine's own
    status rule), and one whose review stops the schedule stays without a
    slot. Returns the un-paused layers.

    One statement, the paused rows locked in `layer_id` order. Other rows,
    Refreshing ones included, are never locked: a run ending on a copy
    (status Refreshing) holds its row and then writes the connection's
    status, while the caller (apply) holds the connection row, so waiting on
    that row could deadlock."""
    result = await db.execute(
        text(_unpause_sql()),
        {
            "kinds": list(COPY_KINDS),
            "entry": entry_id,
            "stops": list(STOPS_SCHEDULE),
            "pause_after": PAUSE_AFTER,
        },
    )
    return list(result.scalars().all())


async def resume_after_restore(db: Db, entry_ids: Collection[UUID]) -> int:
    """The entries come back from the trash (spec 12.10, "Restoring resumes
    the schedules at their next slot"): a scheduled copy whose slot passed
    while it was in the trash gets its next slot after the database's now,
    so the restore does not start a catch-up run. A copy without a slot
    (paused, Off, or held by a review that stops the schedule) keeps none,
    and the failure count is not touched. Each row is written only while its
    slot is still the one read, so a slot the dispatcher moved meanwhile
    stays. Returns how many copies moved."""
    if not entry_ids:
        return 0
    copies = _rows(
        await db.execute(
            text(
                _copies_sql(
                    "COALESCE(c.parent_id, c.id) = ANY(:entries) "
                    "AND cl.schedule_freq <> 'off' AND cl.next_refresh_at <= now()",
                    for_user=False,
                    lock=False,
                )
            ),
            {"kinds": list(COPY_KINDS), "entries": list(entry_ids)},
        )
    )
    now = await database_now(db)
    moved = 0
    for copy in copies:
        following = next_refresh_at(
            stored_schedule(copy), copy.layer_id, after=now, default_tz=settings.TZ
        )
        result = await db.execute(
            text(
                f"UPDATE {settings.SCHEMA}.connection_layer "
                "SET next_refresh_at = :following "
                "WHERE layer_id = :layer AND next_refresh_at = :current"
            ),
            {
                "layer": copy.layer_id,
                "following": following,
                "current": copy.next_refresh_at,
            },
        )
        moved += result.rowcount
    return moved


async def import_inputs(db: Db, copy: CopyRow) -> dict[str, Any]:
    """Import as new layer: the `layer_import` inputs of a new copy of the
    same feature type from the same connection, with the same schedule and
    name, in the old layer's folder and in no project (P24)."""
    folder_id = (
        await db.execute(
            text(f"SELECT folder_id FROM {settings.SCHEMA}.layer WHERE id = :l"),
            {"l": copy.layer_id},
        )
    ).scalar_one()
    type_name = _source_item(copy.resource)
    if type_name is None:
        # Without one the import would copy the service's first feature type.
        raise NoFeatureTypeError
    return {
        "connection_id": str(copy.connection_id),
        "type_name": type_name,
        "folder_id": str(folder_id),
        "name": copy.name,
        "schedule": stored_schedule(copy).model_dump(mode="json"),
    }


class NoFeatureTypeError(Exception):
    """The copy's resource names no feature type to import again."""


class BreaksStyleError(Exception):
    """A replacement would leave a style that no longer reads as one."""


@dataclass(frozen=True)
class Replaced:
    projects_changed: int
    published_project_ids: list[UUID]


def _jsonb(value: Any) -> str | None:
    """A document as a JSONB parameter; None stays SQL NULL."""
    return None if value is None else json.dumps(value)


def _errors(document: Any) -> set[str]:
    return {i.code for i in parse_for_write(document)[1] if i.level == "error"}


def _rewritten_style(document: Any, replacements: Mapping[str, str | None]) -> Any:
    """A style document with the replacements; raises `BreaksStyleError` when a
    GOAT Style would break a structural rule it kept before."""
    rewritten = rewrite_fields(document, replacements)
    if (
        isinstance(document, Mapping)
        and "version" in document
        and rewritten != document
        and not _errors(rewritten) <= _errors(document)
    ):
        raise BreaksStyleError
    return rewritten


def _rewritten_properties(
    properties: Any, replacements: Mapping[str, str | None]
) -> Any:
    """A layer's or project layer's `properties` (a style document, or the
    pre-GOAT-Style one) with the replacements, checked as a style; a rewrite
    that would leave no document at all keeps the stored one (a filter may go
    whole, a style may not)."""
    rewritten = _rewritten_style(properties, replacements)
    return properties if rewritten is None else rewritten


def _rewritten_report(
    config: Any, lp_ids: Sequence[int], replacements: Mapping[str, str | None]
) -> Any:
    """A report layout's config with the replacements in the styles its maps
    locked for the layer's project layers."""
    if not isinstance(config, Mapping) or not isinstance(config.get("elements"), list):
        return config
    keys = {str(i) for i in lp_ids}
    elements = []
    for element in config["elements"]:
        locked = (
            element.get("config", {}).get("locked_layer_styles")
            if isinstance(element, Mapping)
            and isinstance(element.get("config"), Mapping)
            else None
        )
        if isinstance(locked, Mapping):
            locked = {
                key: _rewritten_style(style, replacements) if key in keys else style
                for key, style in locked.items()
            }
            element = {
                **element,
                "config": {**element["config"], "locked_layer_styles": locked},
            }
        elements.append(element)
    return {**config, "elements": elements}


#: An asyncpg parameter, with the cast that may follow it.
_POSITIONAL = re.compile(r"\$(\d+)(?:::([a-z_][a-z0-9_]*(?:\[\])?)(?![\w\"]))?")
#: What the translation leaves of a parameter it does not support: a cast it
#: did not take into its `CAST` (a quoted type). Every `$n` itself becomes a
#: bind, so none is left.
_UNTRANSLATED = re.compile(r":p\d+::")


class _Reads:
    """The reads goatlib's `columns_in_use` makes of an asyncpg connection
    (`fetch`, `fetchrow`, `fetchval`, `$n` parameters), on core's SQLAlchemy
    connection, whichever driver it runs on: in its transaction, with what it
    locked. It supports `$n` alone or with a one-word cast (`$1::text`,
    `$2::int4[]`), the forms goatlib's queries use; a quoted type raises
    instead of reaching the database half translated, and a two-word one
    fails there as a syntax error."""

    def __init__(self, db: Db) -> None:
        self.db = db

    async def _run(self, sql: str, args: Sequence[Any]) -> Any:
        def bind(m: re.Match[str]) -> str:
            name = f":p{m.group(1)}"
            return f"CAST({name} AS {m.group(2)})" if m.group(2) else name

        translated = _POSITIONAL.sub(bind, sql)
        if _UNTRANSLATED.search(translated):
            raise ValueError("A query parameter the adapter cannot translate")
        return await self.db.execute(
            text(translated),
            {f"p{i}": value for i, value in enumerate(args, 1)},
        )

    async def fetch(self, sql: str, *args: Any) -> list[Mapping[str, Any]]:
        return [row._mapping for row in await self._run(sql, args)]

    async def fetchrow(self, sql: str, *args: Any) -> Mapping[str, Any] | None:
        row = (await self._run(sql, args)).first()
        return row._mapping if row is not None else None

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return (await self._run(sql, args)).scalar()


async def apply_replacements(
    db: AsyncConnection,
    copy: CopyRow,
    replacements: Mapping[str, str | None],
    *,
    user_id: UUID,
) -> Replaced:
    """Apply (spec 12.6): each replaced column's field references in the
    layer's own style and properties and in every project layer of it (its
    properties, filter and named styles, and the styles report maps locked
    for it), then a run now. Rewritten styles get a new revision, as a save
    gives them, so an editor that read the old one merges. Raises
    `BreaksStyleError` before anything is kept when a style would break.

    Published snapshots are left as they are. The places of the replaced
    columns are read again after the rewrite: every published project
    `user_id` can read whose snapshot still shows one of them, changed by
    Apply or not, is in `published_project_ids`, since each of them keeps the
    next run holding until it is published again."""
    s = settings.SCHEMA
    changed: set[UUID] = set()

    layer = (
        await db.execute(
            text(f"SELECT properties FROM {s}.layer WHERE id = :l FOR UPDATE"),
            {"l": copy.layer_id},
        )
    ).one()
    properties = _rewritten_properties(layer.properties, replacements)
    if properties != layer.properties:
        await db.execute(
            text(f"UPDATE {s}.layer SET properties = CAST(:p AS jsonb) WHERE id = :l"),
            {"p": _jsonb(properties), "l": copy.layer_id},
        )

    project_layers = (
        await db.execute(
            text(
                f"SELECT id, project_id, properties, query FROM {s}.layer_project "
                "WHERE layer_id = :l ORDER BY id FOR UPDATE"
            ),
            {"l": copy.layer_id},
        )
    ).all()
    project_of = {row.id: row.project_id for row in project_layers}
    for row in project_layers:
        properties = _rewritten_properties(row.properties, replacements)
        query = rewrite_fields(row.query, replacements)
        if (properties, query) != (row.properties, row.query):
            await db.execute(
                text(
                    f"UPDATE {s}.layer_project SET properties = CAST(:p AS jsonb), "
                    "query = CAST(:q AS jsonb), updated_at = now() WHERE id = :id"
                ),
                {"p": _jsonb(properties), "q": _jsonb(query), "id": row.id},
            )
            changed.add(row.project_id)

    styles = (
        await db.execute(
            text(
                f"SELECT id, layer_project_id, document FROM {s}.layer_style "
                "WHERE layer_id = :l OR layer_project_id = ANY(:lps) "
                "ORDER BY id FOR UPDATE"
            ),
            {"l": copy.layer_id, "lps": list(project_of)},
        )
    ).all()
    for row in styles:
        document = _rewritten_style(row.document, replacements)
        if document == row.document:
            continue
        await store_document(
            db,
            row.id,
            document,
            user_id,
            named=row.layer_project_id is not None,
            read=None,
        )
        if row.layer_project_id is not None:
            changed.add(project_of[row.layer_project_id])

    if project_of:
        reports = (
            await db.execute(
                text(
                    f"SELECT id, project_id, config FROM {s}.report_layout "
                    "WHERE project_id = ANY(:projects) ORDER BY id FOR UPDATE"
                ),
                {"projects": list(set(project_of.values()))},
            )
        ).all()
        for row in reports:
            config = _rewritten_report(row.config, list(project_of), replacements)
            if config == row.config:
                continue
            await db.execute(
                text(
                    f"UPDATE {s}.report_layout SET config = CAST(:c AS jsonb), "
                    "revision = revision + 1, updated_at = now(), updated_by = :u "
                    "WHERE id = :id"
                ),
                {"c": _jsonb(config), "u": user_id, "id": row.id},
            )
            changed.add(row.project_id)

    await _write(db, copy.layer_id, {"next_refresh_at": NOW})
    places = await columns_in_use(_Reads(db), s, copy.layer_id, list(replacements))
    published = {
        place.project_id
        for found in places.values()
        for place in found
        if place.published and place.project_id is not None
    }
    return Replaced(
        projects_changed=len(changed),
        published_project_ids=sorted(await _readable_projects(db, published, user_id)),
    )


async def _readable_projects(
    db: Db, project_ids: Collection[UUID], user_id: UUID
) -> set[UUID]:
    """Those of `project_ids` that `user_id` can read."""
    if not project_ids:
        return set()
    rows = await db.execute(
        text(
            f"SELECT id FROM {settings.SCHEMA}.project WHERE id = ANY(:ids) "
            f"AND {settings.SCHEMA}.can('project', id, :u, 'read')"
        ),
        {"ids": list(project_ids), "u": user_id},
    )
    return set(rows.scalars())


#: What a place in a project the caller cannot open shows of itself.
HIDDEN_PLACE = "In a project you cannot open"


async def columns_in_use_read(
    db: AsyncSession, layer_id: UUID, columns: Sequence[str], user_id: UUID
) -> dict[str, list[ColumnPlaceRead]]:
    """The places that use each of `columns` (goatlib's `columns_in_use`, the
    refresh job's own reading), as `user_id` may see them (authorize read on
    the layer first): a place in a project they cannot open shows only its
    kind and "In a project you cannot open", once per kind and column."""
    if not columns:
        return {}
    found = await columns_in_use(_Reads(db), settings.SCHEMA, layer_id, columns)
    projects = {
        place.project_id
        for places in found.values()
        for place in places
        if place.project_id is not None
    }
    readable = await _readable_projects(db, projects, user_id)
    return {column: _shown_places(places, readable) for column, places in found.items()}


def _shown_places(
    places: Sequence[ColumnPlace], readable: set[UUID]
) -> list[ColumnPlaceRead]:
    shown: list[ColumnPlaceRead] = []
    hidden: set[str] = set()
    for place in places:
        if place.project_id is None or place.project_id in readable:
            shown.append(
                ColumnPlaceRead(
                    kind=place.kind,
                    label=place.label,
                    project_id=place.project_id,
                    project_name=place.project_name,
                    workflow_id=place.workflow_id,
                    published=place.published,
                    replaceable=replaceable(place),
                )
            )
        elif place.kind not in hidden:
            hidden.add(place.kind)
            shown.append(ColumnPlaceRead(kind=place.kind, label=HIDDEN_PLACE))
    return shown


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


def worst_status(statuses: Iterable[str]) -> str:
    """The worst of the statuses by `STATUS_SEVERITY`; unknown for none. A
    value outside it counts as unknown."""
    present = {s if s in STATUS_SEVERITY else "unknown" for s in statuses}
    ranked = [status for status in STATUS_SEVERITY if status in present]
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
            connection_status=worst_status([source.status for source in sources]),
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
