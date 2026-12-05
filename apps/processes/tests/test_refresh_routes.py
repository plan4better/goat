"""The refresh routes, mocked: Refresh now and Retry of one copy
(`POST /layers/{id}/refresh`) and Refresh all now of a connection
(`POST /connections/{id}/refresh`).

The run store (`goatlib.connections.refresh_store`) and the submission are
replaced by recorders; a copy starts through the dispatcher's own path
(`dispatcher.start_claimed`), so the owner check, the submission as the
owner, the attach and the end of a run that got no job are the dispatcher's.
The store's SQL is tested in goatlib, the queue of Refresh all now against
Postgres in `tests/integration/test_refresh_all_queue.py`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from goatlib.connections.refresh import MESSAGES
from goatlib.connections.refresh_store import Capacity, Claim

from processes.config import settings
from processes.deps.auth import get_user_id
from processes.main import app
from processes.routers import refresh
from processes.services import access, dispatcher, grants, job_submit
from processes.services.windmill_client import WindmillError

USER = uuid.UUID("1c684d0f-f831-48a8-803f-98d7f00bbd23")
OWNER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
ORG = uuid.UUID("11111111-2222-4333-8444-555555555555")
ENTRY = uuid.UUID("5b1e2c3d-4f5a-4b6c-8d7e-9f0a1b2c3d4e")
LAYER = uuid.UUID("3f8a9b2c-1d4e-4f6a-8b7c-9d0e1f2a3b4c")
RUN = uuid.UUID("0b7a6c5d-4e3f-4a2b-9c1d-0e9f8a7b6c5d")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"


def claim_for(layer: uuid.UUID, run: uuid.UUID | None = None) -> Claim:
    return Claim(
        run_id=run or uuid.uuid4(),
        batch_id=uuid.uuid4(),
        layer_id=layer,
        connection_id=ENTRY,
        entry_id=ENTRY,
        owner_id=OWNER,
        organization_id=ORG,
        host="geo.example.org",
    )


class FakeConn:
    """The dispatcher's owner and credit checks, answered by text."""

    def __init__(self, fakes: Fakes) -> None:
        self.fakes = fakes

    async def fetchval(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        if "layer_write_allowed" in sql:
            return self.fakes.owner_may_write
        if "credits_exhausted" in sql:
            return self.fakes.exhausted
        raise AssertionError(f"unexpected fetchval: {sql}")


class FakePool:
    def __init__(self, fakes: Fakes) -> None:
        self.fakes = fakes

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncIterator[FakeConn]:
        yield FakeConn(self.fakes)


class Fakes:
    """The store, the access check and the submission, recorded."""

    def __init__(self) -> None:
        self.pool = FakePool(self)
        self.owner_may_write = True
        self.exhausted = False
        self.denied: set[str] = set()
        self.run: uuid.UUID | None = RUN
        self.not_a_copy = False
        self.connection_gone = False
        self.trashed = False
        self.readable_fails = False
        self.submit_error: BaseException | None = None
        self.copies: list[uuid.UUID] = []
        self.readable = True
        self.started: list[dict[str, Any]] = []
        self.start_runs_calls: list[dict[str, Any]] = []
        self.submitted: list[dict[str, Any]] = []
        self.attached: list[tuple[uuid.UUID, str]] = []
        self.skips: list[dict[str, Any]] = []
        self.calls: list[str] = []

    async def denied_references(
        self, user_id: Any, entries: list[dict[str, str]]
    ) -> list[dict[str, str]]:
        self.calls.append("access")
        assert user_id == str(USER) or user_id == USER
        return [
            {"kind": e["kind"], "raw_id": e["id"], "action": e["action"]}
            for e in entries
            if e["id"] in self.denied
        ]

    async def start_run(self, conn: Any, schema: str, **kwargs: Any) -> Any:
        self.calls.append("start_run")
        assert schema == settings.CUSTOMER_SCHEMA
        self.started.append(kwargs)
        if self.not_a_copy:
            raise LookupError("no copy")
        return self.run

    async def claim_of_run(
        self, conn: Any, schema: str, run_id: uuid.UUID
    ) -> Claim | None:
        if self.connection_gone:
            return None
        return dataclasses.replace(claim_for(LAYER, run_id), trashed=self.trashed)

    async def start_runs(self, conn: Any, schema: str, **kwargs: Any) -> Any:
        self.calls.append("start_runs")
        self.start_runs_calls.append(kwargs)
        # Capacity per entry, as the store counts it (nothing running here).
        per_entry = kwargs["capacity"].per_connection
        layers = list(kwargs["layer_ids"])
        return [claim_for(layer) for layer in layers[:per_entry]], layers[per_entry:]

    async def readable_entry(self, pool: Any, connection_id: Any, user_id: Any) -> Any:
        self.calls.append("readable_entry")
        assert user_id == USER
        if self.readable_fails:
            raise OSError("database gone")
        if not self.readable:
            raise grants.ConnectionNotAllowed("Connection not found")
        return {"id": connection_id, "entry_id": ENTRY}

    async def copies_of_entry(self, pool: Any, entry_id: uuid.UUID) -> list[uuid.UUID]:
        assert entry_id == ENTRY
        return self.copies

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


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fakes]:
    fakes = Fakes()

    async def get_pool() -> FakePool:
        return fakes.pool

    monkeypatch.setattr(access, "get_pool", get_pool)
    monkeypatch.setattr(access, "denied_references", fakes.denied_references)
    for name in ("start_run", "claim_of_run", "start_runs", "copies_of_entry"):
        monkeypatch.setattr(refresh, name, getattr(fakes, name))
    monkeypatch.setattr(grants, "readable_entry", fakes.readable_entry)
    monkeypatch.setattr(dispatcher, "attach_run_job", fakes.attach_run_job)
    monkeypatch.setattr(dispatcher, "record_skip", fakes.record_skip)
    monkeypatch.setattr(refresh, "record_skip", fakes.record_skip)
    monkeypatch.setattr(job_submit, "submit_job", fakes.submit_job)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    app.dependency_overrides[get_user_id] = lambda: USER
    yield fakes
    app.dependency_overrides.pop(get_user_id, None)


def post_refresh(body: dict[str, Any] | None = None, layer: uuid.UUID = LAYER) -> Any:
    return TestClient(app).post(f"/layers/{layer}/refresh", json=body)


# Refresh now and Retry


def test_refresh_now(fakes: Fakes) -> None:
    response = post_refresh()

    assert response.status_code == 202, response.text
    assert response.json() == {"run_id": str(RUN), "job_id": JOB}
    [started] = fakes.started
    assert started["layer_id"] == LAYER
    assert started["trigger"] == "manual"
    assert started["requested_by"] == USER
    assert isinstance(started["now"], datetime) and started["now"].tzinfo
    # Submitted as the layer's owner, the copy's connection named.
    assert fakes.submitted == [
        {
            "script_path": "f/goat/tools/layer_update",
            "args": {
                "layer_id": str(LAYER),
                "run_id": str(RUN),
                "user_id": str(OWNER),
            },
            "user_id": OWNER,
            "worker_tag": "tools",
            "connection_id": ENTRY,
        }
    ]
    assert fakes.attached == [(RUN, JOB)]
    assert fakes.calls == [
        "access",
        "start_run",
        "submit_job",
        "attach_run_job",
    ]
    assert fakes.skips == []


def test_refresh_now_without_a_body(fakes: Fakes) -> None:
    response = TestClient(app).post(f"/layers/{LAYER}/refresh")
    assert response.status_code == 202, response.text
    assert fakes.started[0]["trigger"] == "manual"


def test_retry_flag(fakes: Fakes) -> None:
    response = post_refresh({"retry": True})
    assert response.status_code == 202, response.text
    assert fakes.started[0]["trigger"] == "retry"


def test_refresh_needs_write(fakes: Fakes) -> None:
    fakes.denied = {str(LAYER)}
    response = post_refresh()
    assert response.status_code == 404
    assert response.json() == {"detail": "Resource not found"}
    assert fakes.started == [] and fakes.submitted == []


def test_refresh_asks_for_write(fakes: Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[dict[str, str]]] = []

    async def record(user_id: Any, entries: list[dict[str, str]]) -> list:
        asked.append(entries)
        return []

    monkeypatch.setattr(access, "denied_references", record)
    assert post_refresh().status_code == 202
    assert asked == [[{"kind": "layer", "id": str(LAYER), "action": "write"}]]


def test_refreshing_already(fakes: Fakes) -> None:
    fakes.run = None
    response = post_refresh()
    assert response.status_code == 409
    assert response.json() == {"detail": "Refreshing already"}
    assert fakes.submitted == [] and fakes.skips == []


def test_not_a_copy(fakes: Fakes) -> None:
    fakes.not_a_copy = True
    response = post_refresh()
    assert response.status_code == 404
    assert response.json() == {"detail": "Resource not found"}
    assert fakes.submitted == []


def test_an_owner_who_cannot_write_holds_the_copy(fakes: Fakes) -> None:
    fakes.owner_may_write = False
    response = post_refresh()

    assert response.status_code == 200, response.text
    assert response.json() == {
        "run_id": str(RUN),
        "outcome": "held",
        "reason": "owner_missing",
        "message": MESSAGES["owner_missing"],
    }
    assert fakes.submitted == []
    [skip] = fakes.skips
    assert (skip["run_id"], skip["outcome"], skip["reason"]) == (
        RUN,
        "held",
        "owner_missing",
    )


def test_out_of_credits_skips(fakes: Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "BILLING_ENABLED", True)
    fakes.exhausted = True
    response = post_refresh()
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "skipped"
    assert response.json()["reason"] == "credits"
    assert fakes.submitted == []


def test_an_owner_who_may_not_read_the_connection_holds_the_copy(
    fakes: Fakes,
) -> None:
    fakes.submit_error = grants.ConnectionNotAllowed("Connection not found")
    response = post_refresh()
    assert response.status_code == 200, response.text
    assert response.json()["reason"] == "owner_missing"
    assert fakes.attached == []


@pytest.mark.parametrize("why", ["purged", "trashed"])
def test_a_copy_whose_connection_is_gone_ends_its_run(fakes: Fakes, why: str) -> None:
    fakes.connection_gone = why == "purged"
    fakes.trashed = why == "trashed"
    response = post_refresh({"retry": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "run_id": str(RUN),
        "outcome": "skipped",
        "reason": "source_trashed",
        "message": "Not refreshed: the connection is in the trash or deleted.",
    }
    [skip] = fakes.skips
    assert (skip["run_id"], skip["outcome"], skip["reason"]) == (
        RUN,
        "skipped",
        "source_trashed",
    )
    assert (skip["trigger"], skip["requested_by"]) == ("retry", USER)
    assert fakes.submitted == []


def test_a_failed_submission_fails_the_run(fakes: Fakes) -> None:
    fakes.submit_error = WindmillError("Failed to submit job: 503")
    response = post_refresh()

    assert response.status_code == 503
    assert response.json() == {"detail": "Could not start the refresh"}
    [skip] = fakes.skips
    assert (skip["run_id"], skip["outcome"], skip["reason"]) == (
        RUN,
        "failed",
        "upstream_error",
    )
    assert fakes.attached == []


def test_refresh_needs_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AUTH", True)
    response = TestClient(app).post(f"/layers/{LAYER}/refresh")
    assert response.status_code == 401


def test_refresh_refuses_a_layer_that_is_no_id(fakes: Fakes) -> None:
    response = TestClient(app).post("/layers/not-a-layer/refresh")
    assert response.status_code == 422
    assert fakes.started == []


# Refresh all now


def post_refresh_all(connection: uuid.UUID = ENTRY) -> Any:
    return TestClient(app).post(f"/connections/{connection}/refresh")


def test_refresh_all_counts(fakes: Fakes) -> None:
    """Three copies, the caller writes two, two fit for the entry."""
    layers = sorted(uuid.uuid4() for _ in range(3))
    fakes.copies = layers
    fakes.denied = {str(layers[1])}

    response = post_refresh_all()

    assert response.status_code == 202, response.text
    assert response.json() == {"started": 2, "queued": 0, "skipped": 1}
    [call] = fakes.start_runs_calls
    assert call["layer_ids"] == [layers[0], layers[2]]
    assert (call["trigger"], call["requested_by"]) == ("manual", USER)
    assert call["capacity"] == dispatcher.REFRESH_CAPACITY
    # Each started copy submitted as its owner and attached to its run.
    assert sorted(s["args"]["layer_id"] for s in fakes.submitted) == sorted(
        str(layer) for layer in (layers[0], layers[2])
    )
    assert {s["user_id"] for s in fakes.submitted} == {OWNER}
    assert len(fakes.attached) == 2
    assert fakes.calls[:3] == ["readable_entry", "access", "start_runs"]


def test_refresh_all_queues_what_does_not_fit(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        dispatcher, "REFRESH_CAPACITY", Capacity(total=10, per_connection=2)
    )
    fakes.copies = sorted(uuid.uuid4() for _ in range(5))

    response = post_refresh_all()

    assert response.json() == {"started": 2, "queued": 3, "skipped": 0}
    assert len(fakes.submitted) == 2


def test_refresh_all_asks_write_on_each_copy_at_once(
    fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    fakes.copies = sorted(uuid.uuid4() for _ in range(2))
    asked: list[list[dict[str, str]]] = []

    async def record(user_id: Any, entries: list[dict[str, str]]) -> list:
        asked.append(entries)
        return []

    monkeypatch.setattr(access, "denied_references", record)
    post_refresh_all()
    assert asked == [
        [
            {"kind": "layer", "id": str(layer), "action": "write"}
            for layer in fakes.copies
        ]
    ]


def test_refresh_all_needs_read_on_the_connection(fakes: Fakes) -> None:
    fakes.readable = False
    fakes.copies = [LAYER]
    response = post_refresh_all()
    assert response.status_code == 404
    assert response.json() == {"detail": "Resource not found"}
    assert fakes.start_runs_calls == [] and fakes.submitted == []


def test_refresh_all_when_the_connection_cannot_be_checked(fakes: Fakes) -> None:
    fakes.readable_fails = True
    response = post_refresh_all()
    assert response.status_code == 503
    assert response.json() == {"detail": "Access could not be checked"}
    assert fakes.start_runs_calls == []


def test_refresh_all_without_writable_copies(fakes: Fakes) -> None:
    fakes.copies = [LAYER]
    fakes.denied = {str(LAYER)}
    response = post_refresh_all()
    assert response.json() == {"started": 0, "queued": 0, "skipped": 1}
    assert fakes.start_runs_calls == []


def test_refresh_all_counts_a_held_copy_as_started(fakes: Fakes) -> None:
    """A run that ended before its job (its owner lost write) was still
    started: it is in the log of this batch with its outcome."""
    fakes.copies = [LAYER]
    fakes.owner_may_write = False
    response = post_refresh_all()
    assert response.json() == {"started": 1, "queued": 0, "skipped": 0}
    assert fakes.submitted == []
    assert [s["reason"] for s in fakes.skips] == ["owner_missing"]


def test_refresh_all_needs_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AUTH", True)
    assert post_refresh_all().status_code == 401
