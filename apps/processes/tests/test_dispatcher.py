"""The refresh dispatcher, mocked: what a tick does with each claim (owner,
credits, submission as the owner, the job attached to its run), what it does
once per tick, the loop, the switch, and the redeem route ending the run of
a job whose grant expired.

The store (`goatlib.connections.refresh_store`) is replaced by recorders;
its SQL is tested in goatlib and, with the dispatcher, in
`tests/integration/test_dispatcher_replicas.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from goatlib.connections.refresh import MESSAGES, NOT_COUNTED, RunResult
from goatlib.connections.refresh_store import Capacity, Claim

from processes import main
from processes.config import settings
from processes.services import dispatcher, grants, job_logins, job_submit
from processes.services.windmill_client import WindmillError, WindmillJobNotFound

NOW = datetime(2027, 3, 1, 1, 30, tzinfo=timezone.utc)
OWNER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
ORG = uuid.UUID("11111111-2222-4333-8444-555555555555")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"


def claim(owner: uuid.UUID | None = OWNER, org: uuid.UUID | None = ORG) -> Claim:
    entry = uuid.uuid4()
    return Claim(
        run_id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        layer_id=uuid.uuid4(),
        connection_id=entry,
        entry_id=entry,
        owner_id=owner,
        organization_id=org,
        host="geo.example.org",
    )


class FakeConn:
    """Answers the dispatcher's two checks by the statement's text."""

    def __init__(self, fakes: Fakes) -> None:
        self.fakes = fakes

    async def fetchval(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        self.fakes.statements.append(sql)
        if "layer_write_allowed" in sql:
            if self.fakes.write_check_fails:
                raise OSError("database gone")
            return self.fakes.writable
        if "credits_exhausted" in sql:
            if self.fakes.credit_check_fails:
                raise OSError("database gone")
            return self.fakes.exhausted
        raise AssertionError(f"unexpected fetchval: {sql}")


class FakePool:
    def __init__(self, fakes: Fakes) -> None:
        self.fakes = fakes

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncIterator[FakeConn]:
        yield FakeConn(self.fakes)


class Fakes:
    """The store, submission and cleanup the dispatcher calls, recorded."""

    def __init__(self) -> None:
        self.claims: list[Claim] | None = []
        self.writable = True
        self.write_check_fails = False
        self.exhausted = False
        self.credit_check_fails = False
        self.submit_error: BaseException | None = None
        self.statements: list[str] = []
        self.submitted: list[dict[str, Any]] = []
        self.attached: list[tuple[uuid.UUID, str]] = []
        self.skips: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.daily: list[bool] = []
        self.pool = FakePool(self)

    async def claim_due(self, conn: Any, schema: str, **kwargs: Any) -> Any:
        self.calls.append("claim_due")
        assert schema == settings.CUSTOMER_SCHEMA
        assert self.now is None or kwargs["now"] == self.now
        return self.claims

    async def submit_job(self, script_path: str, args: dict, **kwargs: Any) -> str:
        self.calls.append("submit_job")
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append({"script_path": script_path, "args": args, **kwargs})
        return JOB

    async def attach_run_job(
        self, conn: Any, schema: str, run_id: uuid.UUID, job_id: str
    ) -> None:
        self.calls.append("attach_run_job")
        self.attached.append((run_id, job_id))

    async def record_skip(self, conn: Any, schema: str, **kwargs: Any) -> uuid.UUID:
        self.calls.append("record_skip")
        self.skips.append(kwargs)
        return kwargs["run_id"]

    async def recover_stale(self, conn: Any, schema: str, **kwargs: Any) -> int:
        self.calls.append("recover_stale")
        self.job_ended = kwargs["job_ended"]
        return 1

    async def housekeeping(self, conn: Any, schema: str, **kwargs: Any) -> dict:
        self.calls.append("housekeeping")
        self.daily.append(kwargs["daily"])
        return {"grants": 2, "queue_wait": 1, "child_job_parents": 0, "runs": 0}

    async def drop_expired_job_logins(self, **kwargs: Any) -> int:
        self.calls.append("drop_expired_job_logins")
        return 3

    async def revoke_expired(self, **kwargs: Any) -> int:
        self.calls.append("revoke_expired")
        return 0

    now: datetime | None = NOW


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    fakes = Fakes()
    for name in (
        "claim_due",
        "attach_run_job",
        "record_skip",
        "recover_stale",
        "housekeeping",
    ):
        monkeypatch.setattr(dispatcher, name, getattr(fakes, name))
    monkeypatch.setattr(job_submit, "submit_job", fakes.submit_job)
    monkeypatch.setattr(
        job_logins, "drop_expired_job_logins", fakes.drop_expired_job_logins
    )
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: object())

    class Issuer:
        revoke_expired = fakes.revoke_expired

    monkeypatch.setattr(dispatcher.storage_credentials, "storage_issuer", Issuer)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", True)
    return fakes


@pytest.fixture
def billing_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "BILLING_ENABLED", True)


def new_dispatcher(fakes: Fakes) -> dispatcher.RefreshDispatcher:
    return dispatcher.RefreshDispatcher(pool=fakes.pool)


# Per claim


async def test_tick_submits_as_owner(fakes: Fakes) -> None:
    claimed = claim()
    fakes.claims = [claimed]
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.submitted == [
        {
            "script_path": "f/goat/tools/layer_update",
            "args": {
                "layer_id": str(claimed.layer_id),
                "run_id": str(claimed.run_id),
                "user_id": str(OWNER),
            },
            "user_id": OWNER,
            "worker_tag": "tools",
            "connection_id": claimed.connection_id,
        }
    ]
    assert fakes.attached == [(claimed.run_id, JOB)]
    # Attached right after its submission, before the once-per-tick part.
    assert fakes.calls[:3] == ["claim_due", "submit_job", "attach_run_job"]
    assert fakes.skips == []
    assert report.claimed == 1
    assert report.submitted == 1
    assert report.leader is True


async def test_each_claim_is_attached_after_its_own_submission(fakes: Fakes) -> None:
    claims = [claim(), claim()]
    fakes.claims = claims
    await new_dispatcher(fakes).tick(NOW)
    assert fakes.calls[:5] == [
        "claim_due",
        "submit_job",
        "attach_run_job",
        "submit_job",
        "attach_run_job",
    ]
    assert fakes.attached == [(c.run_id, JOB) for c in claims]


async def test_owner_missing_no_job(fakes: Fakes) -> None:
    claimed = claim()
    fakes.claims = [claimed]
    fakes.writable = False
    report = await new_dispatcher(fakes).tick(NOW)
    assert "submit_job" not in fakes.calls
    assert fakes.attached == []
    [skip] = fakes.skips
    assert skip["run_id"] == claimed.run_id
    assert skip["layer_id"] == claimed.layer_id
    assert (skip["outcome"], skip["reason"]) == ("held", "owner_missing")
    assert skip["now"] == NOW
    assert report.skipped == {"owner_missing": 1}
    assert report.submitted == 0
    # The owner's existence and write access in one statement.
    [check] = [s for s in fakes.statements if "layer_write_allowed" in s]
    assert '"user"' in check
    assert f'"{settings.CUSTOMER_SCHEMA}".layer_write_allowed' in check


async def test_a_layer_without_owner_is_held_without_asking(fakes: Fakes) -> None:
    claimed = claim(owner=None)
    fakes.claims = [claimed]
    await new_dispatcher(fakes).tick(NOW)
    assert "submit_job" not in fakes.calls
    [skip] = fakes.skips
    assert (skip["outcome"], skip["reason"]) == ("held", "owner_missing")
    assert skip["run_id"] == claimed.run_id
    assert fakes.statements == []


async def test_a_failed_owner_check_lets_the_refresh_run(fakes: Fakes) -> None:
    """The job checks the owner's write access itself (held, owner_missing),
    so a check that cannot answer here does not stop the refresh."""
    fakes.claims = [claim()]
    fakes.write_check_fails = True
    await new_dispatcher(fakes).tick(NOW)
    assert len(fakes.submitted) == 1
    assert fakes.skips == []


async def test_out_of_credits(fakes: Fakes, billing_on: None) -> None:
    claimed = claim()
    fakes.claims = [claimed]
    fakes.exhausted = True
    report = await new_dispatcher(fakes).tick(NOW)
    assert "submit_job" not in fakes.calls
    [skip] = fakes.skips
    assert (skip["outcome"], skip["reason"]) == ("skipped", "credits")
    assert skip["run_id"] == claimed.run_id
    assert report.skipped == {"credits": 1}


async def test_credits_left_submits(fakes: Fakes, billing_on: None) -> None:
    fakes.claims = [claim()]
    fakes.exhausted = False
    await new_dispatcher(fakes).tick(NOW)
    assert len(fakes.submitted) == 1
    assert any("credits_exhausted" in s for s in fakes.statements)


async def test_a_failed_credit_check_lets_the_refresh_run(
    fakes: Fakes, billing_on: None
) -> None:
    fakes.claims = [claim()]
    fakes.credit_check_fails = True
    await new_dispatcher(fakes).tick(NOW)
    assert len(fakes.submitted) == 1
    assert fakes.skips == []


async def test_credits_not_checked_with_billing_off(fakes: Fakes) -> None:
    fakes.claims = [claim()]
    fakes.exhausted = True
    await new_dispatcher(fakes).tick(NOW)
    assert len(fakes.submitted) == 1
    assert not any("credits_exhausted" in s for s in fakes.statements)


@pytest.mark.parametrize(
    "error",
    [
        WindmillError("Failed to submit job: 503"),
        grants.GrantIssueError("The connection's sign-in cannot be read"),
        job_submit.ParentRecordError(),
        RuntimeError("anything else"),
    ],
)
async def test_submit_failure(fakes: Fakes, error: Exception) -> None:
    claimed = claim()
    fakes.claims = [claimed]
    fakes.submit_error = error
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.attached == []
    [skip] = fakes.skips
    assert skip["run_id"] == claimed.run_id
    assert (skip["outcome"], skip["reason"]) == ("failed", "upstream_error")
    assert MESSAGES["upstream_error"] == "Could not start the refresh"
    assert report.skipped == {"upstream_error": 1}
    assert report.submitted == 0


@pytest.mark.parametrize(
    "error",
    [
        grants.ConnectionNotAllowed("Connection not found"),
        grants.ConnectionNotAllowed("The connection's address cannot be used"),
    ],
)
async def test_an_owner_who_may_not_read_the_connection_holds_the_copy(
    fakes: Fakes, error: Exception
) -> None:
    """The grant refuses the owner the connection's sign-in: the owner can
    no longer run this refresh, so it is held as `owner_missing` (not
    counted), like an owner who may not write the layer."""
    claimed = claim()
    fakes.claims = [claimed]
    fakes.submit_error = error
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.attached == []
    [skip] = fakes.skips
    assert skip["run_id"] == claimed.run_id
    assert (skip["outcome"], skip["reason"]) == ("held", "owner_missing")
    assert "owner_missing" in NOT_COUNTED
    assert report.skipped == {"owner_missing": 1}


async def test_one_failed_claim_does_not_stop_the_others(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = claim(), claim()
    fakes.claims = [first, second]
    submitted: list[str] = []

    async def submit_job(script_path: str, args: dict, **kwargs: Any) -> str:
        submitted.append(args["layer_id"])
        if args["layer_id"] == str(first.layer_id):
            raise WindmillError("down")
        return JOB

    monkeypatch.setattr(job_submit, "submit_job", submit_job)
    report = await new_dispatcher(fakes).tick(NOW)
    assert submitted == [str(first.layer_id), str(second.layer_id)]
    assert fakes.attached == [(second.run_id, JOB)]
    assert [s["run_id"] for s in fakes.skips] == [first.run_id]
    assert report.submitted == 1


async def test_a_failed_attach_is_logged_and_the_job_left_running(
    fakes: Fakes, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job finishes its run by its id; ending the run here would race
    the job that is running."""
    fakes.claims = [claim()]

    async def attach_fails(*args: Any) -> None:
        raise OSError("database gone")

    monkeypatch.setattr(dispatcher, "attach_run_job", attach_fails)
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.skips == []
    assert report.submitted == 1
    assert JOB in caplog.text


# Once per tick


async def test_not_the_leader_does_nothing_more(fakes: Fakes) -> None:
    fakes.claims = None
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.calls == ["claim_due"]
    assert report.leader is False
    assert report.claimed == 0


async def test_switched_off_claims_nothing_and_asks_windmill_nothing(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off where another install sharing the database dispatches: this one
    starts no run and judges no run by its own Windmill (whose "not found"
    would end the other install's runs as interrupted), but still clears
    what expired, which is the database's alone."""
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", False)
    fakes.claims = [claim()]
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.calls == [
        "housekeeping",
        "drop_expired_job_logins",
        "revoke_expired",
    ]
    assert report.leader is False
    assert report.claimed == 0
    assert report.housekeeping["grants"] == 2


async def test_once_per_tick(fakes: Fakes) -> None:
    report = await new_dispatcher(fakes).tick(NOW)
    assert fakes.calls == [
        "claim_due",
        "recover_stale",
        "housekeeping",
        "drop_expired_job_logins",
        "revoke_expired",
    ]
    assert report.recovered == 1
    assert report.housekeeping == {
        "grants": 2,
        "queue_wait": 1,
        "child_job_parents": 0,
        "runs": 0,
        "job_logins": 3,
        "storage_credentials": 0,
    }


async def test_no_role_admin_no_login_drop(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    await new_dispatcher(fakes).tick(NOW)
    assert "drop_expired_job_logins" not in fakes.calls
    assert "revoke_expired" in fakes.calls


async def test_one_failing_cleanup_does_not_stop_the_others(
    fakes: Fakes, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def housekeeping_fails(*args: Any, **kwargs: Any) -> dict:
        fakes.calls.append("housekeeping")
        raise OSError("database gone")

    monkeypatch.setattr(dispatcher, "housekeeping", housekeeping_fails)
    await new_dispatcher(fakes).tick(NOW)
    assert fakes.calls[-3:] == [
        "housekeeping",
        "drop_expired_job_logins",
        "revoke_expired",
    ]
    assert "database gone" in caplog.text


async def test_daily_on_the_first_tick_after_three(fakes: Fakes) -> None:
    one = new_dispatcher(fakes)
    for hour, minute in [(2, 59), (3, 0), (3, 1), (23, 59)]:
        fakes.now = NOW.replace(hour=hour, minute=minute)
        await one.tick(fakes.now)
    fakes.now = NOW.replace(day=2, hour=0, minute=10)
    await one.tick(fakes.now)
    fakes.now = NOW.replace(day=2, hour=3, minute=5)
    await one.tick(fakes.now)
    assert fakes.daily == [False, True, False, False, False, True]


async def test_daily_retried_when_housekeeping_failed(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = new_dispatcher(fakes)
    failures = [OSError("database gone")]

    async def fails_once(*args: Any, **kwargs: Any) -> dict:
        fakes.daily.append(kwargs["daily"])
        if failures:
            raise failures.pop()
        return {}

    monkeypatch.setattr(dispatcher, "housekeeping", fails_once)
    fakes.now = NOW.replace(hour=3, minute=1)
    await one.tick(fakes.now)
    fakes.now = NOW.replace(hour=3, minute=2)
    await one.tick(fakes.now)
    fakes.now = NOW.replace(hour=3, minute=3)
    await one.tick(fakes.now)
    assert fakes.daily == [True, True, False]


@pytest.mark.parametrize(
    ("job", "ended"),
    [
        ({"type": "QueuedJob", "running": True, "canceled": False}, False),
        ({"type": "QueuedJob", "running": False, "canceled": True}, False),
        ({"type": "CompletedJob", "success": True, "canceled": False}, True),
        ({"type": "CompletedJob", "success": False, "canceled": False}, True),
        ({"type": "CompletedJob", "success": False, "canceled": True}, "cancelled"),
        ({}, False),
    ],
)
async def test_job_ended_reads_windmill(
    fakes: Fakes, job: dict[str, Any], ended: bool | str
) -> None:
    class Windmill:
        async def get_job_status(self, job_id: str) -> dict[str, Any]:
            assert job_id == JOB
            return job

    one = dispatcher.RefreshDispatcher(pool=fakes.pool, windmill=Windmill())  # type: ignore[arg-type]
    await one.tick(NOW)
    assert await fakes.job_ended(JOB) == ended


async def test_a_job_windmill_does_not_know_has_ended(fakes: Fakes) -> None:
    class Windmill:
        async def get_job_status(self, job_id: str) -> dict[str, Any]:
            raise WindmillJobNotFound(job_id)

    one = dispatcher.RefreshDispatcher(pool=fakes.pool, windmill=Windmill())  # type: ignore[arg-type]
    await one.tick(NOW)
    assert await fakes.job_ended(JOB) is True


async def test_a_windmill_failure_is_no_answer(fakes: Fakes) -> None:
    """`recover_stale` logs it and asks again on a later tick."""

    class Windmill:
        async def get_job_status(self, job_id: str) -> dict[str, Any]:
            raise WindmillError("down")

    one = dispatcher.RefreshDispatcher(pool=fakes.pool, windmill=Windmill())  # type: ignore[arg-type]
    await one.tick(NOW)
    with pytest.raises(WindmillError):
        await fakes.job_ended(JOB)


async def test_default_capacity_is_the_specs() -> None:
    assert dispatcher.RefreshDispatcher().capacity == Capacity(10, 2, 2)
    assert dispatcher.TICK_SECONDS == 60


async def test_the_default_zone_reaches_the_claim(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    async def claim_due(conn: Any, schema: str, **kwargs: Any) -> list:
        seen.append(kwargs["default_tz"])
        return []

    monkeypatch.setattr(dispatcher, "claim_due", claim_due)
    monkeypatch.setenv("TZ", "Europe/Berlin")
    await new_dispatcher(fakes).tick(NOW)
    monkeypatch.setenv("TZ", "")
    await new_dispatcher(fakes).tick(NOW)
    assert seen == ["Europe/Berlin", None]


# The loop


async def test_run_forever_goes_on_after_a_failed_tick(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ticks: list[datetime] = []
    waits: list[float] = []

    async def tick(self: Any, now: datetime) -> Any:
        ticks.append(now)
        if len(ticks) == 1:
            raise OSError("database gone")
        if len(ticks) == 3:
            raise asyncio.CancelledError()
        return dispatcher.TickReport(0, 0, {}, 0, {}, True)

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(dispatcher.RefreshDispatcher, "tick", tick)
    monkeypatch.setattr(dispatcher.asyncio, "sleep", sleep)
    caplog.set_level(logging.ERROR)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(dispatcher.RefreshDispatcher().run_forever(), 5)
    assert len(ticks) == 3
    assert all(t.tzinfo is not None for t in ticks)
    assert len(waits) == 2
    assert all(0 < w <= dispatcher.TICK_SECONDS for w in waits)
    assert "database gone" in caplog.text


async def test_a_failing_database_logs_one_traceback_until_it_recovers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    outcomes: list[BaseException | None] = [
        OSError("database gone"),
        OSError("database gone"),
        OSError("database gone"),
        None,
        OSError("database gone again"),
        asyncio.CancelledError(),
    ]

    async def tick(self: Any, now: datetime) -> Any:
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome
        return dispatcher.TickReport()

    async def sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(dispatcher.RefreshDispatcher, "tick", tick)
    monkeypatch.setattr(dispatcher.asyncio, "sleep", sleep)
    caplog.set_level(logging.INFO, logger=dispatcher.__name__)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(dispatcher.RefreshDispatcher().run_forever(), 5)
    failures = [r for r in caplog.records if "database gone" in r.getMessage()]
    assert [(r.levelno, r.exc_info is not None) for r in failures] == [
        (logging.ERROR, True),
        (logging.WARNING, False),
        (logging.WARNING, False),
        (logging.ERROR, True),
    ]


async def test_a_switched_off_outage_logs_one_traceback_until_it_recovers(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Switched off, the ticks only clean up; a database outage there is
    throttled like a failed tick: one traceback, then a line per failure."""
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", False)
    down = [True, True, True, False]

    async def housekeeping(*args: Any, **kwargs: Any) -> dict:
        if down[0]:
            raise OSError("database gone")
        return {}

    async def drop_expired_job_logins(**kwargs: Any) -> int:
        if down[0]:
            raise OSError("database gone")
        return 0

    sleeps = 0

    async def sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        down.pop(0)
        if not down:
            raise asyncio.CancelledError()

    monkeypatch.setattr(dispatcher, "housekeeping", housekeeping)
    monkeypatch.setattr(job_logins, "drop_expired_job_logins", drop_expired_job_logins)
    monkeypatch.setattr(dispatcher.asyncio, "sleep", sleep)
    caplog.set_level(logging.INFO, logger=dispatcher.__name__)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(new_dispatcher(fakes).run_forever(), 5)
    failures = [r for r in caplog.records if "database gone" in r.getMessage()]
    # Three ticks with two failing steps each.
    assert [(r.levelno, r.exc_info is not None) for r in failures] == [
        (logging.ERROR, True)
    ] + [(logging.WARNING, False)] * 5
    assert "refresh dispatcher ticks again" in caplog.text


async def test_a_tick_failing_while_shutdown_waits_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def tick(self: Any, now: datetime) -> Any:
        entered.set()
        await release.wait()
        raise OSError("database gone")

    monkeypatch.setattr(dispatcher.RefreshDispatcher, "tick", tick)
    caplog.set_level(logging.INFO, logger=dispatcher.__name__)
    loop = asyncio.create_task(dispatcher.RefreshDispatcher().run_forever())
    await asyncio.wait_for(entered.wait(), 5)
    loop.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(loop, 5)
    [failure] = [
        r
        for r in caplog.records
        if r.name == dispatcher.__name__ and "database gone" in r.getMessage()
    ]
    assert failure.levelno == logging.ERROR
    assert failure.exc_info is not None
    assert isinstance(failure.exc_info[1], OSError)


async def test_a_tick_that_only_cleaned_up_is_logged(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def tick(self: Any, now: datetime) -> Any:
        if hasattr(self, "_ticked"):
            raise asyncio.CancelledError()
        self._ticked = True
        return dispatcher.TickReport(housekeeping={"grants": 1, "runs": 0})

    async def sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(dispatcher.RefreshDispatcher, "tick", tick)
    monkeypatch.setattr(dispatcher.asyncio, "sleep", sleep)
    caplog.set_level(logging.INFO, logger=dispatcher.__name__)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(dispatcher.RefreshDispatcher().run_forever(), 5)
    assert "'grants': 1" in caplog.text


async def test_a_cancel_during_a_tick_lets_its_claims_finish(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shutdown interrupts the wait between ticks, never a tick: a claim
    whose job is being submitted is still attached (or ended), so no run is
    left running without its job."""
    claims = [claim(), claim()]
    fakes.claims = claims
    fakes.now = None  # run_forever ticks at the clock's time
    submitting = asyncio.Event()
    release = asyncio.Event()
    submit = fakes.submit_job

    async def slow_submit(script_path: str, args: dict, **kwargs: Any) -> str:
        submitting.set()
        await release.wait()
        return await submit(script_path, args, **kwargs)

    monkeypatch.setattr(job_submit, "submit_job", slow_submit)
    loop = asyncio.create_task(new_dispatcher(fakes).run_forever())
    await asyncio.wait_for(submitting.wait(), 5)
    loop.cancel()
    await asyncio.sleep(0.05)
    assert not loop.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(loop, 5)
    assert fakes.attached == [(c.run_id, JOB) for c in claims]
    # The tick ran to its end, cleanup included.
    assert fakes.calls[-1] == "revoke_expired"


# The switch


class LifespanEvents(list[str]):
    started: asyncio.Event


@pytest.fixture
def quiet_lifespan(monkeypatch: pytest.MonkeyPatch) -> LifespanEvents:
    """The lifespan with every outside call replaced by a recorder."""
    events = LifespanEvents()

    async def noop(*args: Any, **kwargs: Any) -> None:
        return None

    def sync_noop(*args: Any, **kwargs: Any) -> None:
        return None

    async def close_access_pool() -> None:
        events.append("close_access_pool")

    events.started = asyncio.Event()

    async def run_forever(self: Any) -> None:
        events.append("dispatcher started")
        events.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("dispatcher cancelled")
            raise

    for manager in (
        main.ducklake_manager,
        main.preview_ducklake_manager,
        main.search_ducklake_manager,
    ):
        monkeypatch.setattr(manager, "init", sync_noop)
        monkeypatch.setattr(manager, "close", sync_noop)
    monkeypatch.setattr(main, "prepare_job_roles", noop)
    monkeypatch.setattr(main, "check_windmill_connection_key", noop)
    monkeypatch.setattr(main.windmill_client, "close", noop)
    monkeypatch.setattr(main, "close_access_pool", close_access_pool)
    monkeypatch.setattr(main, "close_mirror_db", sync_noop)
    monkeypatch.setattr(dispatcher.RefreshDispatcher, "run_forever", run_forever)
    return events


@pytest.mark.parametrize("switch", [True, False])
async def test_the_loop_runs_and_stops_before_the_pool_closes(
    monkeypatch: pytest.MonkeyPatch, quiet_lifespan: LifespanEvents, switch: bool
) -> None:
    """The loop starts whatever the switch says: switched off it still
    clears what expired (the tick itself skips the claim and recovery)."""
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", switch)

    async def start_and_stop() -> None:
        async with main.lifespan(main.app):
            await quiet_lifespan.started.wait()

    await asyncio.wait_for(start_and_stop(), 5)
    assert quiet_lifespan == [
        "dispatcher started",
        "dispatcher cancelled",
        "close_access_pool",
    ]


# The redeem route ends the run of a job whose grant expired

TOKEN = "jwt_eyJhbGciOiJIUzI1NiJ9.eyJqb2JfaWQiOiJ4In0.c2lnbmF0dXJl"


@pytest.fixture
def redeem_pool(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> Any:
    from processes.services import access

    async def get_pool() -> Any:
        return fake_grant_store.pool

    async def job_of_token(token: str) -> str | None:
        return JOB if token == TOKEN else None

    monkeypatch.setattr(access, "get_pool", get_pool)
    monkeypatch.setattr(grants.windmill_client, "job_of_token", job_of_token)
    return fake_grant_store.pool


def _expired_grant(pool: Any, job_id: str | None) -> uuid.UUID:
    grant_id = uuid.uuid4()
    pool.grants[grant_id] = {
        "connection_id": None,
        "job_id": job_id,
        "ciphertext": b"sealed",
        "expired": True,
    }
    return grant_id


def _redeem(grant_id: uuid.UUID) -> Any:
    return TestClient(main.app).post(
        f"/internal/grants/{grant_id}/redeem",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


async def test_redeem_expired_finishes_run(
    redeem_pool: Any, fake_grant_store: Any
) -> None:
    grant_id = _expired_grant(redeem_pool, JOB)
    response = _redeem(grant_id)
    assert response.status_code == 410
    assert grant_id not in redeem_pool.grants
    [(schema, job_id, result, kwargs)] = fake_grant_store.finished_jobs
    assert schema == settings.CUSTOMER_SCHEMA
    assert job_id == JOB
    assert result == RunResult(
        outcome="skipped", reason="queue_wait", message=MESSAGES["queue_wait"]
    )
    # A queue wait never counts toward the pause (failure_count unchanged;
    # the store's rule, run against Postgres in the integration test).
    assert "queue_wait" in NOT_COUNTED
    assert kwargs["now"].tzinfo is not None


async def test_redeem_expired_without_a_job_finishes_nothing(
    redeem_pool: Any, fake_grant_store: Any
) -> None:
    grant_id = _expired_grant(redeem_pool, None)
    assert _redeem(grant_id).status_code == 410
    assert fake_grant_store.finished_jobs == []


async def test_redeem_expired_keeps_the_grant_when_the_run_cannot_end(
    redeem_pool: Any, fake_grant_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Housekeeping deletes the grant and ends the run as a queue wait; a
    run left without its grant would end as a counted interruption."""

    async def fails(*args: Any, **kwargs: Any) -> None:
        raise OSError("database gone")

    monkeypatch.setattr(grants, "finish_run_of_job", fails)
    grant_id = _expired_grant(redeem_pool, JOB)
    assert _redeem(grant_id).status_code == 410
    assert grant_id in redeem_pool.grants


async def test_redeem_live_grant_finishes_nothing(
    redeem_pool: Any, fake_grant_store: Any
) -> None:
    grant_id = _expired_grant(redeem_pool, JOB)
    redeem_pool.grants[grant_id]["expired"] = False
    assert _redeem(grant_id).status_code == 200
    assert fake_grant_store.finished_jobs == []
