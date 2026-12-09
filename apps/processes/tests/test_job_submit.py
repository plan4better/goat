"""Every job processes submits goes through `submit_job`; a tools job gets a
grant and carries only its id and key.

The grant store is the real one (`grants.issue_grant` and friends) on
``FakeGrantPool`` where a test says so, else conftest's in-memory fake.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from goatlib.grants import decode_key, unseal
from goatlib.secrets import SecretBox

from processes.config import settings
from processes.main import app
from processes.routers import processes as processes_router
from processes.routers import workflows as workflows_router
from processes.services import grants, job_logins, job_submit
from processes.services.job_submit import StorageScopeRefused, submit_job
from processes.services.storage_scopes import StorageScope

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
OTHER_USER = uuid.UUID("1c684d0f-f831-48a8-803f-98d7f00bbd23")
LAYER = "3f8a9b2c-1d4e-4f6a-8b7c-9d0e1f2a3b4c"
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
WORKFLOW = "5b1e2c3d-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
PASSWORD = "p4ssw0rd"
KEY = Fernet.generate_key().decode()
UPLOAD = f"goat/users/{USER}/imports/uploads/data.gpkg"
#: Taken at import, before conftest's autouse fixture replaces them.
REAL_STORE = {
    name: getattr(grants, name)
    for name in ("issue_grant", "attach_job", "discard_grant")
}


class FakeWindmill:
    """Records submissions; ``fail`` makes the next one raise."""

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self.fail: Exception | None = None

    async def run_script_async(
        self,
        script_path: str,
        args: dict[str, Any],
        scheduled_in_secs: int | None = None,
        parent_job: str | None = None,
    ) -> str:
        if self.fail is not None:
            raise self.fail
        self.submitted.append(
            {"script_path": script_path, "args": args, "parent_job": parent_job}
        )
        return JOB

    async def cancel_job(self, job_id: str, reason: str = "") -> str:
        self.cancelled.append(job_id)
        return "cancelled"


@pytest.fixture
def fake_windmill(monkeypatch: pytest.MonkeyPatch) -> FakeWindmill:
    windmill = FakeWindmill()
    monkeypatch.setattr(job_submit, "windmill_client", windmill)
    return windmill


@pytest.fixture
def real_store(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> Any:
    """The real issuing, binding and discarding, on the fake pool."""
    monkeypatch.setattr(grants, "issue_grant", REAL_STORE["issue_grant"])
    monkeypatch.setattr(grants, "attach_job", REAL_STORE["attach_job"])
    monkeypatch.setattr(grants, "discard_grant", REAL_STORE["discard_grant"])
    monkeypatch.setattr(
        settings,
        "CONNECTION_SECRETS_KEY",
        type(settings.CONNECTION_SECRETS_KEY)(KEY),
    )
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    return fake_grant_store.pool


def add_connection(pool: Any) -> uuid.UUID:
    cid = uuid.uuid4()
    pool.connections[cid] = {
        "id": cid,
        "url": "https://geo.example.org/wfs",
        "entry_id": cid,
        "entry_kind": "wfs",
        "entry_url": "https://geo.example.org/wfs",
        "auth_kind": "basic",
        "secret_encrypted": SecretBox([KEY]).encrypt(
            {"username": "reader", "password": PASSWORD}
        ),
        "config": "{}",
    }
    return cid


async def test_args_hold_only_id_and_key(
    fake_windmill: FakeWindmill, real_store: Any
) -> None:
    cid = add_connection(real_store)
    job = await submit_job(
        "f/goat/tools/layer_import",
        {"connection_id": str(cid), "user_id": str(USER)},
        user_id=USER,
        worker_tag="tools",
        connection_id=cid,
    )
    assert job == JOB
    [submitted] = fake_windmill.submitted
    args = submitted["args"]
    assert set(args) >= {"_grant_id", "_grant_key"}
    text = json.dumps(args)
    assert "secret" not in text
    assert PASSWORD not in text
    assert "reader" not in text
    # The grant is bound to the job and opens with the key in the arguments.
    grant_id = uuid.UUID(args["_grant_id"])
    stored = real_store.grants[grant_id]
    assert stored["job_id"] == JOB
    bundle = unseal(
        stored["ciphertext"],
        decode_key(args["_grant_key"]),
        grant_id=args["_grant_id"],
    )
    assert bundle.signin.password == PASSWORD


@pytest.mark.parametrize(
    ("script_path", "worker_tag"),
    [
        ("f/goat/tools/print_report", "print"),
        ("f/goat/tools/workflow_runner", "workflows"),
    ],
)
async def test_print_jobs_get_no_grant(
    fake_windmill: FakeWindmill,
    fake_grant_store: Any,
    script_path: str,
    worker_tag: str,
) -> None:
    """The print and workflows workers keep their static credentials in 2a."""
    await submit_job(
        script_path,
        {"user_id": str(USER), "_grant_id": "sent", "_grant_key": "by a caller"},
        user_id=USER,
        worker_tag=worker_tag,
    )
    [submitted] = fake_windmill.submitted
    assert "_grant_id" not in submitted["args"]
    assert "_grant_key" not in submitted["args"]
    assert fake_grant_store.issued == []


async def test_a_callers_grant_arguments_are_replaced(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    await submit_job(
        "f/goat/tools/buffer",
        {"user_id": str(USER), "_grant_id": "sent", "_grant_key": "by a caller"},
        user_id=USER,
        worker_tag="tools",
    )
    [submitted] = fake_windmill.submitted
    [issued] = fake_grant_store.issued
    assert submitted["args"]["_grant_id"] == str(issued["grant_id"])
    assert submitted["args"]["_grant_key"] == "fake-grant-key"


async def test_tools_job_credentials(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    await submit_job(
        "f/goat/tools/layer_import",
        {"user_id": str(USER), "s3_key": UPLOAD},
        user_id=USER,
        worker_tag="tools",
        parent_job="parent-1",
    )
    [issued] = fake_grant_store.issued
    credentials = issued["credentials"]
    assert credentials.db is True
    assert credentials.storage == StorageScope(
        bucket="uploads", read=(f"goat/users/{USER}/imports/uploads/",)
    )
    assert issued["user_id"] == USER
    assert fake_grant_store.attached == {issued["grant_id"]: JOB}
    assert fake_windmill.submitted[0]["parent_job"] == "parent-1"


async def test_a_given_storage_scope_wins(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    scope = StorageScope(bucket="catalog", read=("",))
    await submit_job(
        "f/goat/tools/layer_import",
        {"user_id": str(USER), "s3_key": f"goat/users/{OTHER_USER}/x/y.gpkg"},
        user_id=USER,
        worker_tag="tools",
        storage=scope,
    )
    assert fake_grant_store.issued[0]["credentials"].storage == scope


async def test_foreign_storage_refused_before_anything(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    with pytest.raises(StorageScopeRefused):
        await submit_job(
            "f/goat/tools/layer_update",
            {
                "layer_id": LAYER,
                "s3_key": f"goat/users/{OTHER_USER}/imports/uploads/data.gpkg",
            },
            user_id=USER,
            worker_tag="tools",
        )
    assert fake_windmill.submitted == []
    assert fake_grant_store.issued == []


async def test_failed_submission_discards_the_grant(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    fake_windmill.fail = RuntimeError("windmill down")
    with pytest.raises(RuntimeError):
        await submit_job(
            "f/goat/tools/buffer",
            {"user_id": str(USER)},
            user_id=USER,
            worker_tag="tools",
        )
    [issued] = fake_grant_store.issued
    assert fake_grant_store.discarded == [issued["grant_id"]]
    assert fake_grant_store.attached == {}


async def test_failed_submission_drops_the_login(
    fake_windmill: FakeWindmill, real_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the real store: the row goes and the job's login is dropped."""
    from goatlib.grants import DbLogin

    login = DbLogin(user="goat_job_0123456789ab", password="pw", valid_until=_now())
    dropped: list[str] = []

    async def create_job_login(**_: Any) -> DbLogin:
        return login

    async def drop(name: str) -> None:
        dropped.append(name)

    monkeypatch.setattr(job_logins, "role_admin_login", lambda: object())
    monkeypatch.setattr(job_logins, "create_job_login", create_job_login)
    monkeypatch.setattr(grants, "_drop_job_login", drop)
    fake_windmill.fail = RuntimeError("windmill down")
    with pytest.raises(RuntimeError):
        await submit_job(
            "f/goat/tools/buffer",
            {"user_id": str(USER)},
            user_id=USER,
            worker_tag="tools",
        )
    assert real_store.grants == {}
    assert dropped == [login.user]


def _now() -> Any:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


async def test_unbindable_grant_cancels_the_job(
    fake_windmill: FakeWindmill,
    fake_grant_store: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(pool: Any, grant_id: Any, job_id: str) -> None:
        raise OSError("database gone")

    monkeypatch.setattr(grants, "attach_job", broken)
    with pytest.raises(OSError):
        await submit_job(
            "f/goat/tools/buffer",
            {"user_id": str(USER)},
            user_id=USER,
            worker_tag="tools",
        )
    assert fake_windmill.cancelled == [JOB]
    assert len(fake_grant_store.discarded) == 1


async def test_wfs_refresh_gets_its_layers_connection(
    fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    cid = uuid.uuid4()
    fake_grant_store.pool.links[uuid.UUID(LAYER)] = cid
    await submit_job(
        "f/goat/tools/layer_update",
        {"layer_id": LAYER, "refresh_wfs": True, "user_id": str(USER)},
        user_id=USER,
        worker_tag="tools",
    )
    await submit_job(
        "f/goat/tools/layer_update",
        {"layer_id": LAYER, "s3_key": UPLOAD, "user_id": str(USER)},
        user_id=USER,
        worker_tag="tools",
    )
    assert [i["connection_id"] for i in fake_grant_store.issued] == [cid, None]


# The routes


@pytest.fixture
def signed_in() -> Any:
    from processes.deps.auth import get_optional_user_id, get_user_id

    app.dependency_overrides[get_optional_user_id] = lambda: USER
    app.dependency_overrides[get_user_id] = lambda: USER
    yield
    app.dependency_overrides.pop(get_optional_user_id, None)
    app.dependency_overrides.pop(get_user_id, None)


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def capture(script_path: str, args: dict[str, Any], **kwargs: Any) -> str:
        calls.append({"script_path": script_path, "args": args, **kwargs})
        return JOB

    monkeypatch.setattr(processes_router, "submit_job", capture)
    monkeypatch.setattr(workflows_router, "submit_job", capture)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    return calls


def test_execute_process_submits_through_grants(
    signed_in: None, captured: list[dict[str, Any]]
) -> None:
    response = TestClient(app).post(
        "/processes/buffer/execution", json={"inputs": {"input_layer_id": LAYER}}
    )
    assert response.status_code == 201, response.text
    [call] = captured
    assert call["script_path"] == "f/goat/tools/buffer"
    assert call["worker_tag"] == "tools"
    assert call["user_id"] == USER
    assert call["connection_id"] is None
    assert call["windmill"] is processes_router.windmill_client


def test_execute_process_names_the_connection(
    signed_in: None, captured: list[dict[str, Any]]
) -> None:
    cid = uuid.uuid4()
    response = TestClient(app).post(
        "/processes/layer_import/execution",
        json={"inputs": {"connection_id": str(cid), "type_name": "ave:Flurstueck"}},
    )
    assert response.status_code == 201, response.text
    assert captured[0]["connection_id"] == cid


def test_print_report_keeps_its_tag(
    signed_in: None, captured: list[dict[str, Any]]
) -> None:
    from processes.services.tool_registry import tool_registry

    tool = tool_registry.get_tool("print_report")
    assert tool is not None and tool.worker_tag == "print"


def test_foreign_upload_key_refused(
    signed_in: None, fake_windmill: FakeWindmill, fake_grant_store: Any
) -> None:
    """The access check refuses another user's upload first (422); nothing
    is submitted and no grant is issued."""
    response = TestClient(app).post(
        "/processes/layer_update/execution",
        json={
            "inputs": {
                "layer_id": LAYER,
                "s3_key": f"goat/users/{OTHER_USER}/imports/uploads/data.gpkg",
            }
        },
    )
    assert response.status_code in (403, 422), response.text
    assert fake_grant_store.issued == []
    assert fake_windmill.submitted == []


def test_storage_scope_refusal_is_403(
    signed_in: None,
    fake_grant_store: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key the storage scope refuses (past the access check) is answered
    403 "Not allowed", with nothing submitted."""
    submitted: list[Any] = []

    async def run(*args: Any, **kwargs: Any) -> str:
        submitted.append(args)
        return JOB

    def refuse(tool: str, args: Any, user_id: Any) -> None:
        raise ValueError("s3_key must name one of the caller's own uploads")

    monkeypatch.setattr(job_submit, "storage_scope_for", refuse)
    monkeypatch.setattr(processes_router.windmill_client, "run_script_async", run)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    response = TestClient(app).post(
        "/processes/layer_update/execution",
        json={"inputs": {"layer_id": LAYER, "s3_key": UPLOAD}},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "Not allowed"}
    assert submitted == []
    assert fake_grant_store.issued == []


def test_unreadable_connection_is_404(
    signed_in: None,
    fake_grant_store: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(pool: Any, **kwargs: Any) -> Any:
        raise grants.ConnectionNotAllowed("Connection not found")

    async def run(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("submitted")

    monkeypatch.setattr(grants, "issue_grant", refuse)
    monkeypatch.setattr(processes_router.windmill_client, "run_script_async", run)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    response = TestClient(app).post(
        "/processes/layer_update/execution",
        json={"inputs": {"layer_id": LAYER, "refresh_wfs": True}},
    )
    assert response.status_code == 404


def _workflow_tags() -> dict[str, str]:
    """The tag goatlib's sync deploys each workflow script with."""
    from unittest.mock import patch

    from goatlib.tools.sync_windmill import WindmillSyncer

    tags: dict[str, str] = {}

    def capture(self: object, path: str, content: str, **kwargs: Any) -> dict:
        tags[path] = kwargs["tag"]
        return {}

    with patch.object(WindmillSyncer, "sync_special_script", capture):
        WindmillSyncer("http://windmill.test", "token").sync_workflow_scripts()
    return tags


def test_workflow_scripts_are_submitted_with_their_deployed_tags() -> None:
    """The runner runs on the workflows workers, which keep their static
    credentials in 2a, so it gets no grant (its steps are tools jobs of
    their own); finalize_layer runs on the tools workers and gets one."""
    assert _workflow_tags() == {
        workflows_router.WORKFLOW_RUNNER_PATH: workflows_router.WORKFLOW_RUNNER_TAG,
        workflows_router.FINALIZE_LAYER_PATH: workflows_router.FINALIZE_LAYER_TAG,
    }
    assert workflows_router.WORKFLOW_RUNNER_TAG == "workflows"
    assert workflows_router.FINALIZE_LAYER_TAG == "tools"


def test_finalize_submits_with_a_grant(
    signed_in: None, captured: list[dict[str, Any]]
) -> None:
    response = TestClient(app).post(
        f"/workflows/{WORKFLOW}/finalize",
        json={
            "workflow_id": WORKFLOW,
            "node_id": "n1",
            "project_id": str(uuid.uuid4()),
            "folder_id": str(uuid.uuid4()),
            "layer_name": "Result",
        },
    )
    assert response.status_code == 201, response.text
    [call] = captured
    assert call["script_path"] == "f/goat/tools/finalize_layer"
    assert call["worker_tag"] == "tools"


def test_the_tool_of_every_registry_path_is_its_name() -> None:
    """`storage_scope_for` is keyed by the registry's tool name, which
    `submit_job` reads from the script path."""
    from goatlib.tools.registry import TOOL_REGISTRY

    assert {job_submit.tool_of(t.windmill_path): t.name for t in TOOL_REGISTRY} == {
        t.name: t.name for t in TOOL_REGISTRY
    }


# A job's status shows its arguments, never the grant's id and key.

GRANTED_JOB = {
    "id": JOB,
    "script_path": "f/goat/tools/buffer",
    "created_at": "2026-12-01T00:00:00Z",
    "running": True,
    "args": {
        "user_id": str(USER),
        "input_layer_id": LAYER,
        "_grant_id": "5b1e2c3d-0000-4b6c-8d7e-9f0a1b2c3d4e",
        "_grant_key": "the-one-time-key",
    },
}


def test_status_never_shows_the_grant() -> None:
    info = processes_router._windmill_job_to_status_info(
        dict(GRANTED_JOB), "http://processes.test"
    )
    assert info.inputs == {"user_id": str(USER), "input_layer_id": LAYER}


def test_job_status_route_never_shows_the_grant(
    signed_in: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def get_job_with_result(job_id: str) -> dict[str, Any]:
        return dict(GRANTED_JOB)

    monkeypatch.setattr(
        processes_router.windmill_client, "get_job_with_result", get_job_with_result
    )
    response = TestClient(app).get(f"/jobs/{JOB}")
    assert response.status_code == 200, response.text
    assert "_grant" not in response.text
    assert "the-one-time-key" not in response.text
    assert response.json()["inputs"]["input_layer_id"] == LAYER
