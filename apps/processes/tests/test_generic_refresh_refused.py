"""The generic process route and connection copies: a refresh of a copy
goes only through `POST /layers/{id}/refresh` (and the dispatcher), a
kept-updated copy takes no Update dataset (P7), and no caller names the run
a `layer_update` finishes.

Mocked: the copy lookup (`processes.routers.processes.linked_copy`) and the
submission are replaced; the lookup's SQL runs against Postgres in
`tests/integration/test_refresh_all_queue.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from processes.config import settings
from processes.deps.auth import get_optional_user_id, get_user_id
from processes.main import app
from processes.routers import processes as processes_router
from processes.routers.refresh import LinkedCopy
from processes.services import access

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
LINKED = "3f8a9b2c-1d4e-4f6a-8b7c-9d0e1f2a3b4c"
UNLINKED = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
ENTRY = uuid.UUID("5b1e2c3d-4f5a-4b6c-8d7e-9f0a1b2c3d4e")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
UPLOAD = f"users/{USER}/imports/uploads/a.gpkg"


class Copies:
    """`linked_copy` answered from a table: layer id -> its copy."""

    def __init__(self) -> None:
        self.rows: dict[str, LinkedCopy] = {}
        self.asked: list[str] = []

    async def linked_copy(self, layer_id: Any) -> LinkedCopy | None:
        self.asked.append(str(layer_id))
        return self.rows.get(str(layer_id))


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> Copies:
    found = Copies()
    monkeypatch.setattr(processes_router, "linked_copy", found.linked_copy)
    return found


@pytest.fixture
def submitted(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    async def capture(script_path: str, args: dict[str, Any], **kwargs: Any) -> str:
        calls.append({"script_path": script_path, "args": args, **kwargs})
        return JOB

    monkeypatch.setattr(processes_router, "submit_job", capture)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    app.dependency_overrides[get_optional_user_id] = lambda: USER
    app.dependency_overrides[get_user_id] = lambda: USER
    yield calls
    app.dependency_overrides.pop(get_optional_user_id, None)
    app.dependency_overrides.pop(get_user_id, None)


def execute(inputs: dict[str, Any]) -> Any:
    return TestClient(app).post(
        "/processes/layer_update/execution", json={"inputs": inputs}
    )


def kept(freq: str = "daily") -> LinkedCopy:
    return LinkedCopy(
        schedule_freq=freq, connection_id=ENTRY, connection_name="Geodaten Stadt"
    )


def test_generic_refresh_refused(copies: Copies, submitted: list) -> None:
    copies.rows[LINKED] = kept("off")

    response = execute({"layer_id": LINKED, "refresh_wfs": True})

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Refresh connection copies with POST /layers/{id}/refresh"
    }
    assert submitted == []


def test_generic_refresh_of_an_unlinked_layer(copies: Copies, submitted: list) -> None:
    response = execute({"layer_id": UNLINKED, "refresh_wfs": True})
    assert response.status_code == 201, response.text
    assert len(submitted) == 1
    assert copies.asked == [UNLINKED]


def test_update_dataset_on_kept_updated(copies: Copies, submitted: list) -> None:
    copies.rows[LINKED] = kept("daily")

    response = execute({"layer_id": LINKED, "s3_key": UPLOAD})

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "kept_updated",
        "connection_id": str(ENTRY),
        "connection_name": "Geodaten Stadt",
    }
    assert submitted == []


def test_update_dataset_on_a_copy_not_kept_updated(
    copies: Copies, submitted: list
) -> None:
    copies.rows[LINKED] = kept("off")
    response = execute({"layer_id": LINKED, "s3_key": UPLOAD})
    assert response.status_code == 201, response.text
    assert len(submitted) == 1


def test_update_dataset_on_an_unlinked_layer(copies: Copies, submitted: list) -> None:
    response = execute({"layer_id": UNLINKED, "s3_key": UPLOAD})
    assert response.status_code == 201, response.text


def test_kept_updated_conflict_shape() -> None:
    from processes.routers.refresh import kept_updated_conflict

    assert kept_updated_conflict(ENTRY, "Geodaten Stadt") == {
        "code": "kept_updated",
        "connection_id": str(ENTRY),
        "connection_name": "Geodaten Stadt",
    }
    # A copy whose connection was purged names none.
    assert kept_updated_conflict(None, None) == {
        "code": "kept_updated",
        "connection_id": None,
        "connection_name": None,
    }


@pytest.mark.parametrize(
    "inputs",
    [
        {"layer_id": UNLINKED, "run_id": str(uuid.uuid4())},
        {"layer_id": LINKED, "run_id": str(uuid.uuid4()), "refresh_wfs": True},
        {"layer_id": UNLINKED, "run_id": None, "s3_key": UPLOAD},
    ],
)
def test_a_caller_never_names_the_run(
    copies: Copies, submitted: list, inputs: dict[str, Any]
) -> None:
    """A run is the dispatcher's or a refresh route's to start and finish:
    a caller-supplied run id is refused before anything is looked up."""
    response = execute(inputs)
    assert response.status_code == 422
    assert "run_id" in response.text
    assert submitted == []
    assert copies.asked == []


def test_a_reader_gets_404_not_the_copy(
    copies: Copies, submitted: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether a layer is a copy, and of which connection, is only told to
    someone who may write the layer."""
    copies.rows[LINKED] = kept("daily")

    async def deny_all(user_id: Any, entries: list) -> list:
        return [
            {"kind": e["kind"], "raw_id": e["id"], "action": e["action"]}
            for e in entries
        ]

    monkeypatch.setattr(access, "denied_references", deny_all)
    response = execute({"layer_id": LINKED, "s3_key": UPLOAD})
    assert response.status_code == 404
    assert copies.asked == []


def test_other_tools_never_look_up_copies(copies: Copies, submitted: list) -> None:
    response = TestClient(app).post(
        "/processes/buffer/execution", json={"inputs": {"input_layer_id": LINKED}}
    )
    assert response.status_code == 201, response.text
    assert copies.asked == []
