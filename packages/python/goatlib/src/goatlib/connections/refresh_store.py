"""The run lifecycle of kept-updated copies and the engine's state writes.

Claim, start, attach the job, finish, skip, recover and housekeeping all go
through this module, so processes (the dispatcher and the refresh routes)
and the refresh job apply the same rules (connectors phase 2 spec 12.3 to
12.7). Core's review and schedule actions write their ``connection_layer``
columns themselves.

Every statement runs over one asyncpg connection, in the schema the caller
names (core's ``customer``; tests a scratch one). Every timestamp comes from
the caller's ``now``, never from the database clock. The refresh job calls
``finish_run`` with its own job login, so ``finish_run`` writes only what
core's ``goat_job_grants()`` grants jobs: the run's outcome columns, the
copy's refresh columns and the connection's status columns, never an
``updated_at``.

Concurrency: ``claim_due`` takes a transaction-scoped advisory lock first
(safe behind a transaction pooler) and locks the rows it reads with
``FOR UPDATE SKIP LOCKED``; the unique partial index on running runs keeps a
layer from ever having two. A run is finished once: a second ``finish_run``
of the same run changes nothing.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import asyncpg

from goatlib.connections.address import host_of, one_subdomain
from goatlib.connections.model import NO_LONGER_OFFERED_BY_THE_SERVER
from goatlib.connections.refresh import (
    MESSAGE_MAX_CHARS,
    MESSAGES,
    RUNS_KEPT,
    STALE_AFTER,
    LayerState,
    RefreshReason,
    RefreshTrigger,
    RunResult,
    connection_after_run,
    layer_after_run,
)
from goatlib.connections.schedule import (
    Schedule,
    failing_horizon,
    next_refresh_at,
    schedule_from_row,
)

logger = logging.getLogger(__name__)

DISPATCH_LOCK_SQL = (
    "SELECT pg_try_advisory_xact_lock("
    "hashtextextended('goat.connection_refresh_dispatch', 0))"
)
#: The same lock, waited for: "Refresh all now" counts running runs under it,
#: so a tick never claims beside it on counts it has not seen.
DISPATCH_LOCK_WAIT_SQL = (
    "SELECT pg_advisory_xact_lock("
    "hashtextextended('goat.connection_refresh_dispatch', 0))"
)
#: The run message of a due copy whose stored schedule reads as off (a weekly
#: row without a weekday): skipped once, its slot cleared.
BROKEN_SCHEDULE_MESSAGE = (
    "Not refreshed: the layer's schedule is incomplete. Set the schedule again."
)
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
#: Due copies are read and locked in pages of this many, oldest due first;
#: a tick reads pages until its capacity is full or a page comes back short,
#: so copies held back by their entry's or host's cap never hide another
#: connection's due copy.
DUE_LIMIT = 200
#: What ``layer_after_run`` may set: the copy's refresh columns a job may write.
_COPY_COLUMNS = frozenset(
    {
        "refresh_status",
        "failure_count",
        "last_refresh_at",
        "last_success_at",
        "next_refresh_at",
        "review",
        "source_version",
        "waive_check",
    }
)
_SCHEDULE_COLUMNS = """
    cl.schedule_freq, cl.schedule_time, cl.schedule_weekday,
    cl.schedule_monthday, cl.schedule_tz
"""


@dataclass(frozen=True)
class Capacity:
    """Refresh jobs running at once: in total, per connection entry (an OGC
    service entry counts with its children) and per upstream host."""

    total: int = 10
    per_connection: int = 2
    per_host: int = 2


@dataclass(frozen=True)
class Claim:
    """A due copy the dispatcher claimed: its ``running`` run, the entry and
    host it counts against, and whom its job runs as (the layer's owner).
    ``trashed`` (``claim_of_run`` only; ``claim_due`` never claims such a
    copy): the entry is in the trash, so the copy is not read."""

    run_id: UUID
    batch_id: UUID
    layer_id: UUID
    connection_id: UUID
    entry_id: UUID
    owner_id: UUID | None
    organization_id: UUID | None
    host: str
    trashed: bool = False


class _Sql:
    """The store's statements for one schema."""

    def __init__(self, schema: str) -> None:
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError(f"not a schema name: {schema!r}")
        s = f'"{schema}"'
        run = f"{s}.connection_refresh_run"
        copy = f"{s}.connection_layer"
        running = (
            f"EXISTS (SELECT 1 FROM {run} r "
            "WHERE r.layer_id = cl.layer_id AND r.outcome = 'running')"
        )
        self.copy = copy
        self.running_runs = f"""
            SELECT COALESCE(c.parent_id, c.id) AS entry_id, c.url
            FROM {run} r
            LEFT JOIN {s}.connection c ON c.id = r.connection_id
            WHERE r.outcome = 'running'
        """
        # Due whatever the schedule: "Refresh all now" queues Off copies too.
        # A child's trash is its entry's.
        self.due = f"""
            SELECT cl.layer_id, cl.connection_id, cl.next_refresh_at,
                   {_SCHEDULE_COLUMNS},
                   COALESCE(c.parent_id, c.id) AS entry_id, c.url,
                   e.deleted_at IS NOT NULL AS trashed,
                   l.user_id AS owner_id, u.organization_id
            FROM {copy} cl
            JOIN {s}.layer l ON l.id = cl.layer_id AND l.deleted_at IS NULL
            JOIN {s}.connection c ON c.id = cl.connection_id
            JOIN {s}.connection e ON e.id = COALESCE(c.parent_id, c.id)
            LEFT JOIN {s}."user" u ON u.id = l.user_id
            WHERE cl.next_refresh_at <= $1 AND NOT {running}
              AND ($2::timestamptz IS NULL
                   OR (cl.next_refresh_at, cl.layer_id) > ($2, $3::uuid))
            ORDER BY cl.next_refresh_at, cl.layer_id
            LIMIT {DUE_LIMIT}
            FOR UPDATE OF cl SKIP LOCKED
        """
        # The copies "Refresh all now" names, locked in layer order (every
        # writer locks a copy before its run), with what a claim carries.
        self.named = f"""
            SELECT cl.layer_id, cl.connection_id,
                   COALESCE(c.parent_id, c.id) AS entry_id, c.url,
                   l.user_id AS owner_id, u.organization_id,
                   {running} AS running
            FROM {copy} cl
            JOIN {s}.layer l ON l.id = cl.layer_id AND l.deleted_at IS NULL
            JOIN {s}.connection c ON c.id = cl.connection_id
            LEFT JOIN {s}."user" u ON u.id = l.user_id
            WHERE cl.layer_id = ANY($1::uuid[])
            ORDER BY cl.layer_id
            FOR UPDATE OF cl
        """
        self.queued = f"""
            UPDATE {copy} SET next_refresh_at = $2 WHERE layer_id = $1
        """
        # As the due read: a child's trash is its entry's.
        self.claim_of_run = f"""
            SELECT r.id AS run_id, r.batch_id, r.layer_id, r.connection_id,
                   COALESCE(c.parent_id, c.id) AS entry_id, c.url,
                   e.deleted_at IS NOT NULL AS trashed,
                   l.user_id AS owner_id, u.organization_id
            FROM {run} r
            JOIN {s}.layer l ON l.id = r.layer_id
            JOIN {s}.connection c ON c.id = r.connection_id
            JOIN {s}.connection e ON e.id = COALESCE(c.parent_id, c.id)
            LEFT JOIN {s}."user" u ON u.id = l.user_id
            WHERE r.id = $1
        """
        self.start_run = f"""
            INSERT INTO {run} (layer_id, connection_id, batch_id, trigger,
                               started_at, outcome, requested_by)
            VALUES ($1, $2, $3, $4, $5, 'running', $6)
            ON CONFLICT (layer_id) WHERE outcome = 'running' DO NOTHING
            RETURNING id
        """
        self.finished_run = f"""
            INSERT INTO {run} (layer_id, connection_id, batch_id, trigger,
                               started_at, finished_at, outcome, reason, message)
            VALUES ($1, $2, $3, $4, $5, $5, $6, $7, $8)
            RETURNING id
        """
        self.refreshing = f"""
            UPDATE {copy} SET refresh_status = 'refreshing' WHERE layer_id = $1
        """
        self.claimed = f"""
            UPDATE {copy} SET refresh_status = 'refreshing', next_refresh_at = $2
            WHERE layer_id = $1
        """
        self.skipped_at_claim = f"""
            UPDATE {copy} SET next_refresh_at = $2, last_refresh_at = $3
            WHERE layer_id = $1
        """
        self.copy_for_run = f"""
            SELECT cl.connection_id FROM {copy} cl WHERE cl.layer_id = $1
            FOR UPDATE OF cl
        """
        self.running_run = f"""
            SELECT id, job_id FROM {run} WHERE layer_id = $1 AND outcome = 'running'
        """
        self.attach = f"""
            UPDATE {run} SET job_id = $2 WHERE id = $1 AND outcome = 'running'
        """
        # Read without a lock: every writer locks the copy before its run.
        self.run_layer = f"SELECT layer_id FROM {run} WHERE id = $1"
        self.running_of_job = f"""
            SELECT id FROM {run} WHERE job_id = $1 AND outcome = 'running'
        """
        self.finish = f"""
            UPDATE {run}
            SET finished_at = $2, outcome = $3, reason = $4, message = $5,
                rows = $6, bytes = $7, pages = $8, capped = $9
            WHERE id = $1 AND outcome = 'running'
            RETURNING batch_id, trigger
        """
        self.copy_state = f"""
            SELECT cl.layer_id, cl.connection_id, cl.next_refresh_at,
                   cl.failure_count, cl.review::text AS review,
                   {_SCHEDULE_COLUMNS},
                   COALESCE(c.parent_id, c.id) AS entry_id
            FROM {copy} cl
            LEFT JOIN {s}.connection c ON c.id = cl.connection_id
            WHERE cl.layer_id = $1
            FOR UPDATE OF cl
        """
        # The connection's status after a run; never its updated_at, and
        # never a service its server no longer offers (only an apply on the
        # entry, in core, sets or clears that).
        self.connection_status = f"""
            UPDATE {s}.connection
            SET status = $2::text, status_detail = $3::text, checked_at = $4,
                reached_at = CASE WHEN $2::text = 'ok' THEN $4 ELSE reached_at END,
                failing_since = CASE WHEN $2::text = 'ok' THEN NULL
                                     ELSE COALESCE(failing_since, $4) END
            WHERE id = $1 AND status_detail IS DISTINCT FROM $5::text
        """
        # The other scheduled copies of a failing entry (P12). A copy with a
        # running run is left to that run; a copy another transaction holds
        # is skipped rather than waited for.
        self.failing_siblings = f"""
            SELECT cl.layer_id, cl.connection_id, cl.next_refresh_at,
                   cl.failure_count, cl.review::text AS review,
                   {_SCHEDULE_COLUMNS}
            FROM {copy} cl
            JOIN {s}.connection c ON c.id = cl.connection_id
            JOIN {s}.layer l ON l.id = cl.layer_id AND l.deleted_at IS NULL
            WHERE COALESCE(c.parent_id, c.id) = $1 AND cl.layer_id <> $2
              AND cl.schedule_freq <> 'off' AND cl.next_refresh_at IS NOT NULL
              AND NOT {running}
            ORDER BY cl.next_refresh_at, cl.layer_id
            FOR UPDATE OF cl SKIP LOCKED
        """
        self.stale = f"""
            SELECT id, job_id FROM {run}
            WHERE outcome = 'running' AND started_at < $1
            ORDER BY started_at
        """
        grant = f"{s}.connection_job_grant"
        self.expired_grants = (
            f"DELETE FROM {grant} WHERE expires_at <= $1 RETURNING job_id"
        )
        self.running_of_jobs = f"""
            SELECT id FROM {run}
            WHERE outcome = 'running' AND job_id = ANY($1::text[])
            ORDER BY started_at
        """
        self.expired_parents = (
            f"DELETE FROM {s}.child_job_parent WHERE expires_at <= $1"
        )
        self.old_runs = (
            f"DELETE FROM {run} WHERE outcome <> 'running' AND started_at < $1"
        )


@functools.lru_cache(maxsize=16)
def _sql(schema: str) -> _Sql:
    return _Sql(schema)


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")


def _host(url: str | None) -> str:
    """The upstream host a copy's requests go to (the subdomain placeholder
    filled as the gateway fills it), else the address itself."""
    if not url:
        return ""
    return host_of(one_subdomain(url)) or url


def _following(
    schedule: Schedule,
    layer_id: UUID,
    current: datetime | None,
    now: datetime,
    default_tz: str | None,
) -> datetime | None:
    """The slot after the copy's current one (or after ``now`` when that is
    later or there is none); None while Off."""
    after = max(now, current) if current is not None else now
    return next_refresh_at(schedule, layer_id, after=after, default_tz=default_tz)


def _state(row: Mapping[str, Any], schedule: Schedule) -> LayerState:
    review = row["review"]
    return LayerState(
        failure_count=row["failure_count"],
        next_refresh_at=row["next_refresh_at"],
        review=json.loads(review) if review is not None else None,
        scheduled=schedule.freq != "off",
    )


def _deleted(status: str) -> int:
    """The row count of a ``DELETE n`` command status."""
    return int(status.rsplit(" ", 1)[-1])


async def _update_copy(
    conn: asyncpg.Connection, sql: _Sql, layer_id: UUID, update: dict[str, Any]
) -> None:
    unknown = set(update) - _COPY_COLUMNS
    if unknown:
        raise ValueError(f"not a refresh column: {sorted(unknown)}")
    columns = sorted(update)
    assignments = ", ".join(
        f"{name} = ${i}{'::jsonb' if name == 'review' else ''}"
        for i, name in enumerate(columns, start=2)
    )
    values = [
        json.dumps(update[name])
        if name == "review" and update[name] is not None
        else update[name]
        for name in columns
    ]
    await conn.execute(
        f"UPDATE {sql.copy} SET {assignments} WHERE layer_id = $1", layer_id, *values
    )


# Claims


@dataclass
class _Load:
    """Refresh jobs running: in total, per entry and per upstream host."""

    total: int
    per_entry: Counter[UUID]
    per_host: Counter[str]

    def fits(self, capacity: Capacity, entry_id: UUID, host: str) -> bool:
        return (
            self.total < capacity.total
            and self.per_entry[entry_id] < capacity.per_connection
            and self.per_host[host] < capacity.per_host
        )

    def add(self, entry_id: UUID, host: str) -> None:
        self.total += 1
        self.per_entry[entry_id] += 1
        self.per_host[host] += 1


async def _load(conn: asyncpg.Connection, sql: _Sql) -> _Load:
    running = await conn.fetch(sql.running_runs)
    return _Load(
        total=len(running),
        per_entry=Counter(row["entry_id"] for row in running),
        per_host=Counter(_host(row["url"]) for row in running),
    )


async def claim_due(
    conn: asyncpg.Connection,
    schema: str,
    *,
    now: datetime,
    capacity: Capacity,
    default_tz: str | None,
) -> list[Claim] | None:
    """Claim the copies due at ``now`` within ``capacity``, in one
    transaction; None when another tick holds the dispatch lock.

    Due is ``next_refresh_at <= now`` whatever the schedule (a copy "Refresh
    all now" queued starts even when Off), for a layer that is not deleted,
    a connection that exists, and no run running. Oldest due first:

    - a copy whose entry is trashed gets a finished ``skipped`` run
      (``source_trashed``) and its next slot, nothing counted;
    - a scheduled copy whose stored schedule reads as off (a weekly row
      without a weekday) gets a finished ``skipped`` run without a reason
      and no slot, nothing counted, so it is not claimed again every tick;
    - the rest, while ``capacity`` (running runs counted in total, per entry
      and per host) allows, get a ``running`` run (trigger ``schedule``, or
      ``manual`` for an Off copy; one batch per entry per tick), status
      Refreshing and the following slot (None for an Off copy). The others
      stay due for a later tick.
    """
    _require_aware(now)
    sql = _sql(schema)
    async with conn.transaction():
        if not await conn.fetchval(DISPATCH_LOCK_SQL):
            return None
        load = await _load(conn, sql)
        batches: dict[UUID, UUID] = {}
        claims: list[Claim] = []
        after: tuple[datetime | None, UUID | None] = (None, None)
        while True:
            page = await conn.fetch(sql.due, now, *after)
            claims.extend(
                await _claim_page(
                    conn,
                    sql,
                    page,
                    now=now,
                    capacity=capacity,
                    default_tz=default_tz,
                    batches=batches,
                    load=load,
                )
            )
            if len(page) < DUE_LIMIT or load.total >= capacity.total:
                return claims
            after = (page[-1]["next_refresh_at"], page[-1]["layer_id"])


async def _claim_page(
    conn: asyncpg.Connection,
    sql: _Sql,
    page: list[asyncpg.Record],
    *,
    now: datetime,
    capacity: Capacity,
    default_tz: str | None,
    batches: dict[UUID, UUID],
    load: _Load,
) -> list[Claim]:
    """``claim_due`` for one page of due rows; ``load`` (running runs, the
    page's claims added) and ``batches`` carry over between pages."""
    claims: list[Claim] = []
    for row in page:
        layer_id: UUID = row["layer_id"]
        entry_id: UUID = row["entry_id"]
        batch_id = batches.setdefault(entry_id, uuid4())
        schedule = schedule_from_row(dict(row))
        off = row["schedule_freq"] == "off"
        trigger: RefreshTrigger = "manual" if off else "schedule"
        if row["trashed"] or (not off and schedule.freq == "off"):
            trashed = bool(row["trashed"])
            await conn.execute(
                sql.finished_run,
                layer_id,
                row["connection_id"],
                batch_id,
                trigger,
                now,
                "skipped",
                "source_trashed" if trashed else None,
                None if trashed else BROKEN_SCHEDULE_MESSAGE,
            )
            following = _following(
                schedule, layer_id, row["next_refresh_at"], now, default_tz
            )
            await conn.execute(sql.skipped_at_claim, layer_id, following, now)
            continue
        host = _host(row["url"])
        if not load.fits(capacity, entry_id, host):
            continue
        run_id = await conn.fetchval(
            sql.start_run,
            layer_id,
            row["connection_id"],
            batch_id,
            trigger,
            now,
            None,
        )
        if run_id is None:
            # A refresh route started a run since the read.
            continue
        following = next_refresh_at(
            schedule, layer_id, after=now, default_tz=default_tz
        )
        await conn.execute(sql.claimed, layer_id, following)
        load.add(entry_id, host)
        claims.append(
            Claim(
                run_id=run_id,
                batch_id=batch_id,
                layer_id=layer_id,
                connection_id=row["connection_id"],
                entry_id=entry_id,
                owner_id=row["owner_id"],
                organization_id=row["organization_id"],
                host=host,
            )
        )
    return claims


# Runs


async def start_run(
    conn: asyncpg.Connection,
    schema: str,
    *,
    layer_id: UUID,
    trigger: RefreshTrigger,
    requested_by: UUID | None,
    now: datetime,
) -> UUID | None:
    """Start a run of one copy now (Refresh now, Retry, apply, import): a
    ``running`` run and status Refreshing; the slot stays as it is. None
    when a run of the copy is running ("Refreshing already"); LookupError
    for a layer without a ``connection_layer`` row."""
    _require_aware(now)
    sql = _sql(schema)
    async with conn.transaction():
        copy = await conn.fetchrow(sql.copy_for_run, layer_id)
        if copy is None:
            raise LookupError(f"layer {layer_id} is no connection copy")
        run_id = await conn.fetchval(
            sql.start_run,
            layer_id,
            copy["connection_id"],
            uuid4(),
            trigger,
            now,
            requested_by,
        )
        if run_id is None:
            return None
        await conn.execute(sql.refreshing, layer_id)
        return run_id


async def attach_run_job(
    conn: asyncpg.Connection, schema: str, run_id: UUID, run_job_id: str
) -> None:
    """Record the job a ``running`` run submitted (the id ``submit_job``
    returned), by which recovery, housekeeping and the grant route find the
    run. A run that has finished meanwhile is left as it is."""
    status = await conn.execute(_sql(schema).attach, run_id, run_job_id)
    if status.endswith(" 0"):
        logger.warning(
            "refresh run %s is not running; job %s not attached", run_id, run_job_id
        )


async def start_runs(
    conn: asyncpg.Connection,
    schema: str,
    *,
    layer_ids: Sequence[UUID],
    trigger: RefreshTrigger,
    requested_by: UUID | None,
    now: datetime,
    capacity: Capacity,
) -> tuple[list[Claim], list[UUID]]:
    """Start runs of the copies ``layer_ids`` now ("Refresh all now"), as
    many as ``capacity`` allows (counted as ``claim_due`` counts), in one
    batch and one transaction; the claims to submit, and the copies queued.

    In layer order, each copy without a running run gets a ``running`` run
    (``trigger``, ``requested_by``) and status Refreshing, its slot kept,
    while it fits; the others get ``next_refresh_at = now``, so
    ``claim_due`` starts them as capacity frees (logged ``manual`` for an
    Off copy, ``schedule`` for a scheduled one). A copy with a running run
    is left to it and a layer that is no copy (or deleted) is left out; both
    are in neither list. The transaction waits for the dispatch lock, so a
    tick claims after it, on counts that include its runs."""
    _require_aware(now)
    sql = _sql(schema)
    claims: list[Claim] = []
    queued: list[UUID] = []
    async with conn.transaction():
        await conn.execute(DISPATCH_LOCK_WAIT_SQL)
        load = await _load(conn, sql)
        batch_id = uuid4()
        for row in await conn.fetch(sql.named, list(layer_ids)):
            if row["running"]:
                continue
            layer_id: UUID = row["layer_id"]
            entry_id: UUID = row["entry_id"]
            host = _host(row["url"])
            if not load.fits(capacity, entry_id, host):
                await conn.execute(sql.queued, layer_id, now)
                queued.append(layer_id)
                continue
            run_id = await conn.fetchval(
                sql.start_run,
                layer_id,
                row["connection_id"],
                batch_id,
                trigger,
                now,
                requested_by,
            )
            if run_id is None:
                continue
            await conn.execute(sql.refreshing, layer_id)
            load.add(entry_id, host)
            claims.append(
                Claim(
                    run_id=run_id,
                    batch_id=batch_id,
                    layer_id=layer_id,
                    connection_id=row["connection_id"],
                    entry_id=entry_id,
                    owner_id=row["owner_id"],
                    organization_id=row["organization_id"],
                    host=host,
                )
            )
    return claims, queued


async def claim_of_run(
    conn: asyncpg.Connection, schema: str, run_id: UUID
) -> Claim | None:
    """The run ``run_id`` as a claim (its copy's connection, entry, host,
    owner, and whether the entry is in the trash), for submitting a run
    ``start_run`` started; None for a run that does not exist or whose
    connection is gone."""
    row = await conn.fetchrow(_sql(schema).claim_of_run, run_id)
    if row is None:
        return None
    return Claim(
        run_id=row["run_id"],
        batch_id=row["batch_id"],
        layer_id=row["layer_id"],
        connection_id=row["connection_id"],
        entry_id=row["entry_id"],
        owner_id=row["owner_id"],
        organization_id=row["organization_id"],
        host=_host(row["url"]),
        trashed=row["trashed"],
    )


async def finish_run(
    conn: asyncpg.Connection,
    schema: str,
    run_id: UUID,
    result: RunResult,
    *,
    now: datetime,
    default_tz: str | None,
) -> None:
    """End a running run with ``result``, then apply it, in one transaction:
    the run row, the copy (``layer_after_run``), the connection the copy
    points at (``connection_after_run``; ``failing_since`` kept once set,
    ``updated_at`` never moved) and, when the run found the connection
    unreachable or its sign-in refused, the entry's other scheduled copies
    due before ``failing_horizon``: each gets a finished, counted ``skipped``
    run (``connection_failing``) and its next slot, so one request per night
    reaches a failing source (P12). A run that is no longer running is left
    as it is.

    Lock order, as every writer here: the copy first, then its run, so a
    finish never deadlocks with a Refresh now of the same copy."""
    await _finish(conn, _sql(schema), run_id, result, now=now, default_tz=default_tz)


async def finish_run_of_job(
    pool_or_conn: asyncpg.Pool | asyncpg.Connection,
    schema: str,
    job_id: str,
    result: RunResult,
    *,
    now: datetime,
    default_tz: str | None = None,
) -> UUID | None:
    """``finish_run`` for the running run of the job ``job_id`` (the grant
    route's expired grant); the run's id, or None when no run of that job is
    running."""
    sql = _sql(schema)
    if isinstance(pool_or_conn, asyncpg.Pool):
        async with pool_or_conn.acquire() as conn:
            return await _finish_of_job(conn, sql, job_id, result, now, default_tz)
    return await _finish_of_job(pool_or_conn, sql, job_id, result, now, default_tz)


async def _finish_of_job(
    conn: Any,
    sql: _Sql,
    job_id: str,
    result: RunResult,
    now: datetime,
    default_tz: str | None,
) -> UUID | None:
    run_id = await conn.fetchval(sql.running_of_job, job_id)
    if run_id is None:
        return None
    finished = await _finish(conn, sql, run_id, result, now=now, default_tz=default_tz)
    return run_id if finished else None


async def _finish(
    conn: asyncpg.Connection,
    sql: _Sql,
    run_id: UUID,
    result: RunResult,
    *,
    now: datetime,
    default_tz: str | None,
) -> bool:
    _require_aware(now)
    message = result.message[:MESSAGE_MAX_CHARS] if result.message else None
    async with conn.transaction():
        # The copy first, then the run (start_run, record_skip and claim_due
        # take them in this order too).
        run_layer = await conn.fetchval(sql.run_layer, run_id)
        if run_layer is None:
            logger.info("refresh run %s does not exist; finish skipped", run_id)
            return False
        copy = await conn.fetchrow(sql.copy_state, run_layer)
        run = await conn.fetchrow(
            sql.finish,
            run_id,
            now,
            result.outcome,
            result.reason,
            message,
            result.rows,
            result.bytes,
            result.pages,
            result.capped,
        )
        if run is None:
            logger.info("refresh run %s is not running; finish skipped", run_id)
            return False
        if copy is None:
            return True
        layer_id: UUID = copy["layer_id"]
        schedule = schedule_from_row(dict(copy))
        following = next_refresh_at(
            schedule, layer_id, after=now, default_tz=default_tz
        )
        await _update_copy(
            conn,
            sql,
            layer_id,
            layer_after_run(
                _state(dict(copy), schedule),
                result,
                trigger=run["trigger"],
                now=now,
                following=following,
            ),
        )
        verdict = connection_after_run(
            RunResult(outcome=result.outcome, reason=result.reason, message=message)
        )
        if verdict is None or copy["connection_id"] is None:
            return True
        status, detail = verdict
        await conn.execute(
            sql.connection_status,
            copy["connection_id"],
            status,
            detail,
            now,
            NO_LONGER_OFFERED_BY_THE_SERVER,
        )
        if status != "ok":
            await _skip_failing_siblings(
                conn,
                sql,
                entry_id=copy["entry_id"],
                failed_layer=layer_id,
                batch_id=run["batch_id"],
                now=now,
                default_tz=default_tz,
            )
        return True


async def _skip_failing_siblings(
    conn: asyncpg.Connection,
    sql: _Sql,
    *,
    entry_id: UUID,
    failed_layer: UUID,
    batch_id: UUID,
    now: datetime,
    default_tz: str | None,
) -> None:
    skipped = RunResult(outcome="skipped", reason="connection_failing")
    for row in await conn.fetch(sql.failing_siblings, entry_id, failed_layer):
        schedule = schedule_from_row(dict(row))
        if schedule.freq == "off":
            continue
        if row["next_refresh_at"] >= failing_horizon(
            schedule, at=now, default_tz=default_tz
        ):
            continue
        layer_id: UUID = row["layer_id"]
        await conn.execute(
            sql.finished_run,
            layer_id,
            row["connection_id"],
            batch_id,
            "schedule",
            now,
            skipped.outcome,
            skipped.reason,
            None,
        )
        # Moved to the slot after the current one, not just past now.
        moved = _following(schedule, layer_id, row["next_refresh_at"], now, default_tz)
        update = layer_after_run(
            _state(dict(row), schedule),
            skipped,
            trigger="schedule",
            now=now,
            following=moved,
        )
        if update["refresh_status"] != "paused":
            update["next_refresh_at"] = moved
        await _update_copy(conn, sql, layer_id, update)


async def record_skip(
    conn: asyncpg.Connection,
    schema: str,
    *,
    layer_id: UUID,
    trigger: RefreshTrigger,
    outcome: Literal["skipped", "held", "failed"],
    reason: RefreshReason,
    requested_by: UUID | None,
    now: datetime,
    default_tz: str | None,
    run_id: UUID | None = None,
) -> UUID:
    """A run that ends before any job (no owner, no credits), finished
    through ``finish_run``'s rules with the reason's message.

    ``run_id`` names the run to end (the dispatcher passes its claim's run).
    Without it, a running run of the copy that submitted no job yet is the
    one that ends; otherwise a new run is written. RuntimeError ("Refreshing already") while a run with a job
    is running; LookupError for a layer without a ``connection_layer`` row.
    Returns the run's id.
    """
    _require_aware(now)
    sql = _sql(schema)
    async with conn.transaction():
        copy = await conn.fetchrow(sql.copy_for_run, layer_id)
        if copy is None:
            raise LookupError(f"layer {layer_id} is no connection copy")
        if run_id is not None and (
            await conn.fetchval(sql.run_layer, run_id) != layer_id
        ):
            raise ValueError(f"run {run_id} is no run of layer {layer_id}")
        running = (
            await conn.fetchrow(sql.running_run, layer_id) if run_id is None else None
        )
        if running is not None:
            if running["job_id"] is not None:
                raise RuntimeError("Refreshing already")
            run_id = running["id"]
        elif run_id is None:
            run_id = await conn.fetchval(
                sql.start_run,
                layer_id,
                copy["connection_id"],
                uuid4(),
                trigger,
                now,
                requested_by,
            )
        assert run_id is not None
        await _finish(
            conn,
            sql,
            run_id,
            RunResult(outcome=outcome, reason=reason, message=MESSAGES.get(reason)),
            now=now,
            default_tz=default_tz,
        )
        return run_id


# Recovery and housekeeping


async def recover_stale(
    conn: asyncpg.Connection,
    schema: str,
    *,
    now: datetime,
    job_ended: Callable[[str], Awaitable[bool | Literal["cancelled"]]],
) -> int:
    """Finish the runs running for longer than ``STALE_AFTER`` whose job is
    over: ``job_ended(job_id)`` answers True for a job that is gone or ended
    without writing its outcome (``failed``/``interrupted``, counted),
    ``"cancelled"`` for a job the stack reports canceled (``cancelled``,
    not counted), False for a job still queued or running (left). A stale
    run that never got a job is interrupted. A run whose check fails is
    logged and left for the next call. Returns how many runs ended. Called
    without a transaction: ``job_ended`` asks the job stack."""
    _require_aware(now)
    sql = _sql(schema)
    ended = 0
    for row in await conn.fetch(sql.stale, now - STALE_AFTER):
        try:
            job = row["job_id"]
            verdict = True if job is None else await job_ended(job)
            if verdict == "cancelled":
                result = RunResult(outcome="cancelled")
            elif verdict is True:
                result = RunResult(outcome="failed", reason="interrupted")
            else:
                continue
            if await _finish(conn, sql, row["id"], result, now=now, default_tz=None):
                ended += 1
        except Exception:
            logger.exception("stale refresh run %s not recovered", row["id"])
    return ended


async def housekeeping(
    conn: asyncpg.Connection, schema: str, *, now: datetime, daily: bool
) -> dict[str, int]:
    """Clear what has expired at ``now``: the expired grants go first, then
    the runs of exactly the jobs whose grant this call deleted end
    ``skipped``/``queue_wait`` (not counted; a grant the job redeemed in the
    meantime is gone already, so its run is not touched), then the expired
    parent-job records go; with ``daily``, finished runs started more than
    ``RUNS_KEPT`` ago too. Returns the counts by ``grants``, ``queue_wait``,
    ``child_job_parents`` and ``runs``."""
    _require_aware(now)
    sql = _sql(schema)
    waited = RunResult(
        outcome="skipped", reason="queue_wait", message=MESSAGES["queue_wait"]
    )
    expired = await conn.fetch(sql.expired_grants, now)
    jobs = [row["job_id"] for row in expired if row["job_id"] is not None]
    queue_wait = 0
    for row in await conn.fetch(sql.running_of_jobs, jobs) if jobs else []:
        # Its grant is gone: a run left running here would end later as a
        # counted interrupted failure, so one failing finish stops no other.
        try:
            if await _finish(conn, sql, row["id"], waited, now=now, default_tz=None):
                queue_wait += 1
        except Exception:
            logger.exception("refresh run %s not ended as queue_wait", row["id"])
    counts = {
        "grants": len(expired),
        "queue_wait": queue_wait,
        "child_job_parents": _deleted(await conn.execute(sql.expired_parents, now)),
        "runs": 0,
    }
    if daily:
        counts["runs"] = _deleted(await conn.execute(sql.old_runs, now - RUNS_KEPT))
    return counts
