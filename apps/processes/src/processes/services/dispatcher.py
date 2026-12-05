"""The dispatcher of kept-updated copies: every minute it starts the
refreshes that are due (connectors phase 2 spec 12.3).

A tick claims the due copies through goatlib's run store (`claim_due`): its
transaction takes a transaction-scoped advisory lock first, so one replica
acts per tick and the lock ends with the claim's transaction (safe behind a
transaction pooler). Only the replica that got the lock goes on. The claim
commits before any job is submitted, so nothing holds the lock or the
claimed rows while Windmill answers.

Each claimed copy then gets, before any grant or job, the checks a job
cannot pass on its own: its owner exists and may still write the layer
(else the run is held, `owner_missing`), and with billing on the owner's
organization has credits left (else skipped, `credits`; a check that
fails lets the refresh run, as the tool gate does). The refresh job runs as
the layer's owner through `submit_job`, which issues its grant for the
copy's connection; the job is attached to its run right away. A grant the
owner is refused (`ConnectionNotAllowed`: no read on the connection, an
entry trashed since the claim, an unusable address) holds the run
(`owner_missing`); any other failed submission ends it `failed`
(`upstream_error`). Every claimed run thus leaves the tick either with its
job or finished. A shutdown waits for a running tick. The refresh routes
(Refresh now, Retry, Refresh all now) start their runs through the same
path (`start_claimed`), with the same capacity (`REFRESH_CAPACITY`).

After its claims the leader ends stale runs (`recover_stale`, asking this
install's Windmill). Every tick then clears what expired (`housekeeping`:
grants, the runs of their jobs as queue waits, parent records; once a day
old runs), drops expired job logins and revokes expired storage
credentials. A failure is logged once with its traceback, then one line per
failure until a tick runs without one.

`CONNECTION_REFRESH_DISPATCH` off (another install sharing the database
dispatches): no claims and no recovery, since this install's Windmill does
not know the other's jobs. The cleanup still runs on every tick of every
replica, without a lock or leader; each of its steps is idempotent.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from datetime import time as clock
from typing import Any, Literal

from goatlib.connections.refresh import RefreshReason
from goatlib.connections.refresh_store import (
    Capacity,
    Claim,
    attach_run_job,
    claim_due,
    housekeeping,
    record_skip,
    recover_stale,
)

from processes.config import default_tz, settings
from processes.services import (
    access,
    grants,
    job_logins,
    job_submit,
    storage_credentials,
)
from processes.services.credit_gate import CHECK_TIMEOUT_SECONDS
from processes.services.windmill_client import (
    WindmillClient,
    WindmillJobNotFound,
    windmill_client,
)

logger = logging.getLogger(__name__)

#: Seconds between two ticks.
TICK_SECONDS = 60
#: The script a refresh runs and the workers it runs on.
REFRESH_SCRIPT = "f/goat/tools/layer_update"
REFRESH_WORKER_TAG = "tools"
#: The first tick after this time (UTC) each day also deletes old runs.
DAILY_AFTER = clock(3, 0)
#: Refresh jobs running at once (spec 12.3), for the dispatcher and for
#: Refresh all now alike.
REFRESH_CAPACITY = Capacity()


@dataclass
class TickReport:
    """What one tick did: copies claimed, jobs submitted, claims ended
    before a job (by reason), stale runs ended, what housekeeping cleared,
    and whether this replica got the lock."""

    claimed: int = 0
    submitted: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    recovered: int = 0
    housekeeping: dict[str, int] = field(default_factory=dict)
    leader: bool = False


@dataclass(frozen=True)
class Started:
    """What became of a claimed run: its job, or how it ended before one."""

    job_id: str | None = None
    outcome: Literal["held", "skipped", "failed"] | None = None
    reason: RefreshReason | None = None


class RefreshDispatcher:
    """Starts due refreshes; one tick per ``TICK_SECONDS`` (`run_forever`).

    ``pool`` defaults to processes' own database pool, ``capacity`` to the
    spec's limits, ``windmill`` to the shared client (asked whether a stale
    run's job has ended)."""

    def __init__(
        self,
        *,
        pool: Any = None,
        capacity: Capacity = REFRESH_CAPACITY,
        windmill: WindmillClient | None = None,
    ) -> None:
        self._pool = pool
        self.capacity = capacity
        self._windmill = windmill or windmill_client
        self._daily_done: date | None = None
        # Something failed on an earlier tick and has not worked since
        # (throttles the log), and whether it failed again on this tick.
        self._failing = False
        self._tick_failed = False

    async def run_forever(self) -> None:
        """Ticks until cancelled; a failed tick is logged and the next one
        runs. A cancel interrupts the wait between ticks, never a tick: a
        running tick finishes first, so every run it claimed leaves it with
        its job or finished."""
        while True:
            started = time.monotonic()
            self._tick_failed = False
            running = asyncio.create_task(self.tick(datetime.now(timezone.utc)))
            try:
                report = await asyncio.shield(running)
            except asyncio.CancelledError:
                if not running.done():
                    await asyncio.wait({running})
                if not running.cancelled() and running.exception() is not None:
                    error = running.exception()
                    assert isinstance(error, Exception)
                    self._log_failure(error)
                raise
            except Exception as error:
                self._log_failure(error)
            else:
                if self._failing and not self._tick_failed:
                    logger.info("refresh dispatcher ticks again")
                    self._failing = False
                if (
                    report.claimed
                    or report.recovered
                    or any(report.housekeeping.values())
                ):
                    logger.info("refresh dispatcher tick: %s", report)
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(1.0, TICK_SECONDS - elapsed))

    def _log_failure(
        self, error: Exception, what: str = "refresh dispatcher tick failed"
    ) -> None:
        """The first failure (a tick, or one of its recovery or cleanup
        steps) with its traceback; until a tick runs without one (the
        database down), one line per failure."""
        self._tick_failed = True
        if self._failing:
            logger.warning("%s again: %s", what, error)
            return
        self._failing = True
        logger.error("%s: %s", what, error, exc_info=error)

    async def tick(self, now: datetime) -> TickReport:
        """One tick at ``now``. With ``CONNECTION_REFRESH_DISPATCH`` on:
        claim, start each claim, then (as the replica that got the lock)
        recover stale runs and clean up. Switched off, only the cleanup: an
        install sharing the database dispatches, and its jobs are not this
        install's Windmill's to judge."""
        pool = self._pool if self._pool is not None else await access.get_pool()
        schema = settings.CUSTOMER_SCHEMA
        report = TickReport()
        if settings.CONNECTION_REFRESH_DISPATCH:
            # Outside any transaction: claim_due commits its own, which holds
            # the dispatch lock, before any job is submitted.
            async with pool.acquire() as conn:
                claims = await claim_due(
                    conn,
                    schema,
                    now=now,
                    capacity=self.capacity,
                    default_tz=default_tz(),
                )
            if claims is None:
                return report
            report.leader = True
            report.claimed = len(claims)
            for claim in claims:
                await self._start(pool, schema, claim, now, report)
            await self._recover(pool, schema, now, report)
        # Switched off there is no lock and so no leader: every replica
        # cleans up each tick, which is safe since every step is idempotent.
        await self._clean_up(pool, schema, now, report)
        return report

    # Each claim

    async def _start(
        self, pool: Any, schema: str, claim: Claim, now: datetime, report: TickReport
    ) -> None:
        """Starts one claim (`start_claimed`) and counts what became of it."""
        started = await start_claimed(pool, schema, claim, now)
        if started.job_id is not None:
            report.submitted += 1
        elif started.reason is not None:
            report.skipped[started.reason] = report.skipped.get(started.reason, 0) + 1

    # Once per tick

    async def _recover(
        self, pool: Any, schema: str, now: datetime, report: TickReport
    ) -> None:
        """Ends stale runs whose job is over, asking this install's
        Windmill."""
        try:
            async with pool.acquire() as conn:
                report.recovered = await recover_stale(
                    conn, schema, now=now, job_ended=self.job_ended
                )
        except Exception as error:
            self._log_failure(error, "stale refresh runs not recovered")

    async def _clean_up(
        self, pool: Any, schema: str, now: datetime, report: TickReport
    ) -> None:
        """Housekeeping, expired job logins and storage credentials; each
        step's failure is logged (`_log_failure`) and the next step runs."""
        daily = now.astimezone(timezone.utc).time() >= DAILY_AFTER and (
            self._daily_done != now.astimezone(timezone.utc).date()
        )
        try:
            async with pool.acquire() as conn:
                report.housekeeping.update(
                    await housekeeping(conn, schema, now=now, daily=daily)
                )
            if daily:
                self._daily_done = now.astimezone(timezone.utc).date()
        except Exception as error:
            self._log_failure(error, "refresh housekeeping failed")
        if job_logins.role_admin_login() is not None:
            try:
                report.housekeeping[
                    "job_logins"
                ] = await job_logins.drop_expired_job_logins(now=now)
            except Exception as error:
                self._log_failure(error, "expired job logins not dropped")
        try:
            report.housekeeping[
                "storage_credentials"
            ] = await storage_credentials.storage_issuer().revoke_expired(now=now)
        except Exception as error:
            self._log_failure(error, "expired storage credentials not revoked")

    async def job_ended(self, job_id: str) -> bool | Literal["cancelled"]:
        """Whether a stale run's job is over (``recover_stale``): True for a
        job Windmill no longer knows or that completed, ``"cancelled"`` for
        one completed as canceled, False while it is queued or running. A
        failure to ask raises (the run is asked about again later)."""
        try:
            job = await self._windmill.get_job_status(job_id)
        except WindmillJobNotFound:
            return True
        if job.get("type") != "CompletedJob":
            return False
        return "cancelled" if job.get("canceled") else True


# Starting a claimed run: the dispatcher's claims, and the runs the refresh
# routes start (Refresh now, Retry, Refresh all now).


async def start_claimed(pool: Any, schema: str, claim: Claim, now: datetime) -> Started:
    """Checks, submits and attaches one claimed run, or ends it before a job.

    The checks a job cannot pass on its own come first (`_refused`); then
    the refresh job is submitted as the layer's owner with the copy's
    connection, and attached to its run right away. A grant the owner is
    refused holds the run (``owner_missing``), any other failed submission
    ends it ``failed`` (``upstream_error``)."""
    reason = await _refused(pool, schema, claim)
    if reason is not None:
        outcome: Literal["held", "skipped"] = (
            "held" if reason == "owner_missing" else "skipped"
        )
        await _end(pool, schema, claim, now, outcome, reason)
        return Started(outcome=outcome, reason=reason)
    assert claim.owner_id is not None
    try:
        job_id = await job_submit.submit_job(
            REFRESH_SCRIPT,
            {
                "layer_id": str(claim.layer_id),
                "run_id": str(claim.run_id),
                "user_id": str(claim.owner_id),
            },
            user_id=claim.owner_id,
            worker_tag=REFRESH_WORKER_TAG,
            connection_id=claim.connection_id,
        )
    except grants.ConnectionNotAllowed as error:
        # The owner may not read the connection (or it went to the trash,
        # or its address is unusable, since the claim): no grant, no job,
        # and nothing the next try would change until someone acts.
        logger.warning(
            "refresh of layer %s (run %s) held: %s",
            claim.layer_id,
            claim.run_id,
            error,
        )
        await _end(pool, schema, claim, now, "held", "owner_missing")
        return Started(outcome="held", reason="owner_missing")
    except Exception as error:  # noqa: BLE001
        # The message only: a refusal's text never names a secret, and
        # a traceback would show the job's arguments.
        logger.warning(
            "refresh of layer %s (run %s) not started: %s: %s",
            claim.layer_id,
            claim.run_id,
            type(error).__name__,
            error,
        )
        await _end(pool, schema, claim, now, "failed", "upstream_error")
        return Started(outcome="failed", reason="upstream_error")
    try:
        async with pool.acquire() as conn:
            await attach_run_job(conn, schema, claim.run_id, job_id)
    except Exception:
        # The job is running and finishes its run by the run's id; only
        # recovery, which waits for the job, ends a run without it.
        logger.exception("job %s not attached to refresh run %s", job_id, claim.run_id)
    return Started(job_id=job_id)


async def _refused(pool: Any, schema: str, claim: Claim) -> RefreshReason | None:
    """Why the claim may not start a job: ``owner_missing`` or
    ``credits``; None when it may. A check that fails lets it start:
    the job checks the owner's write access itself, and the credit gate
    fails open."""
    if claim.owner_id is None:
        return "owner_missing"
    try:
        async with pool.acquire() as conn:
            allowed = await conn.fetchval(
                f'SELECT EXISTS (SELECT 1 FROM "{schema}"."user" WHERE id = $2) '
                f'AND "{schema}".layer_write_allowed($1::uuid, $2::uuid)',
                claim.layer_id,
                claim.owner_id,
            )
        if not allowed:
            return "owner_missing"
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "owner check of layer %s failed, starting the refresh (%s)",
            claim.layer_id,
            error,
        )
    if settings.BILLING_ENABLED and claim.organization_id is not None:
        try:
            async with pool.acquire() as conn:
                exhausted = await conn.fetchval(
                    f'SELECT "{schema}".credits_exhausted($1::uuid)',
                    claim.organization_id,
                    timeout=CHECK_TIMEOUT_SECONDS,
                )
            if exhausted:
                return "credits"
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "credit check of layer %s failed, starting the refresh (%s)",
                claim.layer_id,
                error,
            )
    return None


async def _end(
    pool: Any,
    schema: str,
    claim: Claim,
    now: datetime,
    outcome: Literal["held", "skipped", "failed"],
    reason: RefreshReason,
) -> None:
    """Ends the claim's run before any job, with the reason's message."""
    try:
        async with pool.acquire() as conn:
            await record_skip(
                conn,
                schema,
                layer_id=claim.layer_id,
                # Unused: the run named by run_id keeps the trigger it was
                # started with (schedule, manual or retry).
                trigger="manual",
                outcome=outcome,
                reason=reason,
                requested_by=None,
                now=now,
                default_tz=default_tz(),
                run_id=claim.run_id,
            )
    except Exception:
        # Left running without a job, recovery ends it once stale.
        logger.exception(
            "refresh run %s not ended (%s, %s)", claim.run_id, outcome, reason
        )


def start_refresh_dispatcher() -> asyncio.Task[None]:
    """The dispatcher's loop as a task. It runs whatever
    ``CONNECTION_REFRESH_DISPATCH`` says: switched off, its ticks only clean
    up what expired."""
    if not settings.CONNECTION_REFRESH_DISPATCH:
        logger.info(
            "CONNECTION_REFRESH_DISPATCH is off: no scheduled refreshes here, "
            "expired grants and job logins are still cleared"
        )
    return asyncio.create_task(
        RefreshDispatcher().run_forever(), name="refresh-dispatcher"
    )
