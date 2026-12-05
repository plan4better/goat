"""`POST /internal/jobs/child`: a running job starts its child through
processes, which checks it as a direct submission and issues its grant.

The parent is the job of the presented token (`queued_job_of_token`), and
only one processes recorded when it submitted it (`child_jobs`); its script
and user come from that record. The child must be one that script may start
(`CHILD_JOB_PARENTS`), for the recorded user, with everything it names
allowed to that user. Every refusal is 403 "Not allowed". `submit_job` is
replaced by a recorder where a test says so; parent records live in
conftest's in-memory store; the access check is conftest's allow-all unless
a test says otherwise.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from goatlib.tools.registry import TOOL_REGISTRY
from goatlib.tools.workflow_arguments import build_check_arguments

from processes.main import app
from processes.routers import internal
from processes.routers import workflows as workflows_router
from processes.services import access, child_jobs, grants, job_submit

#: Taken at import, before conftest's autouse fixture replaces them.
REAL_STORE = {
    name: getattr(grants, name)
    for name in ("issue_grant", "attach_job", "discard_grant")
}

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
OTHER_USER = uuid.UUID("1c684d0f-f831-48a8-803f-98d7f00bbd23")
LAYER = "3f8a9b2c-1d4e-4f6a-8b7c-9d0e1f2a3b4c"
PROJECT = "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
FOLDER = "0b1c2d3e-4f5a-4b6c-9d7e-8f9a0b1c2d3e"
WORKFLOW = "5b1e2c3d-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
BUNDLE = "6c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
PARENT = "01a23228-9907-fb20-0dac-f60ba7077089"
CHILD = "01a23229-0000-0000-0000-000000000001"
# Shaped like a Windmill job token.
TOKEN = "jwt_eyJhbGciOiJIUzI1NiJ9.eyJqb2JfaWQiOiJ4In0.c2lnbmF0dXJl"
RUNNER = "f/goat/tools/workflow_runner"
FINALIZE = "f/goat/tools/finalize_layer"
ARTIFACT_BUILD = "f/goat/tools/bundle_artifact_rebuild"
BUNDLE_PARENTS = (
    "f/goat/tools/bundle_import",
    "f/goat/tools/fetch_street_network",
    "f/goat/tools/fetch_pt_network",
    "f/goat/tools/bundle_create_filtered",
)


def parent_job(
    script_path: str = RUNNER,
    user_id: object = USER,
    job_kind: str = "script",
) -> dict[str, Any]:
    """A queued job as `jobs_u/get` answers for it."""
    return {
        "type": "QueuedJob",
        "id": PARENT,
        "job_kind": job_kind,
        "script_path": script_path,
        "running": True,
        "canceled": False,
        "args": {"user_id": str(user_id), "project_id": PROJECT},
    }


class Parent:
    """`windmill_client.queued_job_of_token`: the job of TOKEN, or None; and
    processes' record of that job (conftest's store)."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.job: dict[str, Any] | None = None
        self.asked: list[str] = []
        self.set()

    def set(
        self,
        script_path: str = RUNNER,
        user_id: object = USER,
        job_kind: str = "script",
    ) -> None:
        """The parent as Windmill reports it and as processes recorded it."""
        self.job = parent_job(script_path, user_id, job_kind)
        self.store.parents[PARENT] = (script_path, uuid.UUID(str(user_id)))

    async def __call__(self, token: str) -> dict[str, Any] | None:
        self.asked.append(token)
        return self.job if token == TOKEN else None


@pytest.fixture
def parent(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> Parent:
    fake = Parent(fake_grant_store)

    async def get_pool() -> Any:
        return fake_grant_store.pool

    monkeypatch.setattr(internal.windmill_client, "queued_job_of_token", fake)
    monkeypatch.setattr(access, "get_pool", get_pool)
    return fake


@pytest.fixture
def submitted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def submit(script_path: str, args: dict[str, Any], **kwargs: Any) -> str:
        calls.append({"script_path": script_path, "args": args, **kwargs})
        return CHILD

    monkeypatch.setattr(internal, "submit_job", submit)
    return calls


def post(body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    return TestClient(app).post(
        "/internal/jobs/child",
        json=body,
        headers={"Authorization": f"Bearer {TOKEN}"} if headers is None else headers,
    )


def buffer_args(user_id: object = USER) -> dict[str, Any]:
    return {
        "user_id": str(user_id),
        "input_layer_id": LAYER,
        "distances": [100],
        "project_id": PROJECT,
        "folder_id": FOLDER,
    }


def assert_refused(response: Any) -> None:
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": "Not allowed"}


# The brief's cases.


def test_child_of_runner_gets_grant(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == 200, response.text
    assert response.json() == {"job_id": CHILD}
    [call] = submitted
    assert call["script_path"] == "f/goat/tools/buffer"
    assert call["parent_job"] == PARENT
    assert call["worker_tag"] == "tools"
    assert call["user_id"] == USER
    assert call["args"]["user_id"] == str(USER)
    assert parent.asked == [TOKEN]


def test_child_other_user_refused(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    assert_refused(
        post({"script_path": "f/goat/tools/buffer", "args": buffer_args(OTHER_USER)})
    )
    assert submitted == []


@pytest.mark.parametrize(
    "args",
    [
        {"input_layer_id": LAYER, "distances": [100]},
        {"user_id": None, "input_layer_id": LAYER},
        {"user_id": "not-a-user", "input_layer_id": LAYER},
    ],
    ids=["missing", "null", "not a uuid"],
)
def test_child_without_its_user_refused(
    parent: Parent, submitted: list[dict[str, Any]], args: dict[str, Any]
) -> None:
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": args}))
    assert submitted == []


# Only parents processes recorded.


def test_unrecorded_parent_refused_even_with_matching_args(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    """Windmill reports a runner job of the same user, but processes never
    submitted it (another way into Windmill): refused."""
    del parent.store.parents[PARENT]
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}))
    assert submitted == []


def test_the_recorded_user_wins_over_windmills_args(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    assert parent.job is not None
    parent.job["args"] = {"user_id": str(OTHER_USER)}
    # The user Windmill reports: refused.
    assert_refused(
        post({"script_path": "f/goat/tools/buffer", "args": buffer_args(OTHER_USER)})
    )
    assert submitted == []
    # The user processes recorded: started for that user.
    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == 200, response.text
    assert submitted[0]["user_id"] == USER


def test_parent_whose_reported_script_differs_from_the_record_refused(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    """processes recorded a runner, but the job of the token is of another
    script: not the job processes submitted."""
    assert parent.job is not None
    parent.job["script_path"] = "f/goat/tools/bundle_import"
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}))
    assert submitted == []


class FakeWindmill:
    """Windmill's run route: answers the given job ids in turn."""

    def __init__(self, job_ids: list[str]) -> None:
        self.job_ids = list(job_ids)
        self.submitted: list[dict[str, Any]] = []

    async def run_script_async(
        self,
        script_path: str,
        args: dict[str, Any],
        scheduled_in_secs: int | None = None,
        parent_job: str | None = None,
    ) -> str:
        self.submitted.append(
            {"script_path": script_path, "args": args, "parent_job": parent_job}
        )
        return self.job_ids.pop(0)

    async def cancel_job(self, job_id: str, reason: str = "") -> str:
        raise AssertionError(f"{job_id} cancelled")


async def test_recorded_runner_starts_its_step_end_to_end(
    parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real `submit_job` records the runner it submits (as
    `execute_workflow` calls it); the runner's token then starts a step,
    which the real `submit_job` submits with its grant as the runner's
    child."""
    del parent.store.parents[PARENT]
    windmill = FakeWindmill([PARENT, CHILD])
    monkeypatch.setattr(job_submit, "windmill_client", windmill)
    job_id = await job_submit.submit_job(
        RUNNER,
        {"user_id": str(USER), "workflow_id": WORKFLOW, "nodes": [], "edges": []},
        user_id=USER,
        worker_tag=workflows_router.WORKFLOW_RUNNER_TAG,
        windmill=windmill,  # type: ignore[arg-type]
    )
    assert job_id == PARENT
    assert parent.store.parents[PARENT] == (RUNNER, USER)

    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == 200, response.text
    assert response.json() == {"job_id": CHILD}
    step = windmill.submitted[-1]
    assert step["script_path"] == "f/goat/tools/buffer"
    assert step["parent_job"] == PARENT
    assert {"_grant_id", "_grant_key"} <= set(step["args"])
    # A step is no parent: nothing recorded for it.
    assert CHILD not in parent.store.parents


@pytest.mark.parametrize("kind", ["export", "append"])
def test_finalize_children_through_the_real_submit_job(
    parent: Parent,
    fake_grant_store: Any,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Runner-shaped finalize children through the real `submit_job`: a grant
    with a database login and no storage or connection (`storage_scope_for`
    and `linked_connection` find none for finalize_layer), the grant
    arguments added, nested under the runner."""
    windmill = FakeWindmill([CHILD])
    monkeypatch.setattr(job_submit, "windmill_client", windmill)
    shape = _finalize_export() if kind == "export" else _finalize_append()
    response = post({"script_path": FINALIZE, "args": shape})
    assert response.status_code == 200, response.text
    [issued] = fake_grant_store.issued
    assert issued["connection_id"] is None
    assert issued["signin"] is None
    assert issued["credentials"].db is True
    assert issued["credentials"].storage is None
    assert issued["user_id"] == USER
    [sent] = windmill.submitted
    assert sent["script_path"] == FINALIZE
    assert sent["parent_job"] == PARENT
    assert sent["args"]["_grant_id"] == str(issued["grant_id"])
    assert fake_grant_store.attached[issued["grant_id"]] == CHILD
    # No SQL ran: linked_connection asks only for a layer_update refresh.
    assert fake_grant_store.pool.statements == []


def test_child_from_other_script_refused(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    parent.set(script_path="f/goat/tools/buffer")
    assert_refused(post({"script_path": "f/goat/tools/clip", "args": buffer_args()}))
    assert submitted == []


def test_child_access_checked(
    parent: Parent,
    submitted: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[object, list[dict[str, str]]]] = []

    async def deny(user_id: object, entries: list[dict[str, str]]) -> list:
        asked.append((user_id, entries))
        return [e for e in entries if e["kind"] == "layer"]

    monkeypatch.setattr(access, "denied_references", deny)
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}))
    assert submitted == []
    [(user_id, entries)] = asked
    assert user_id == USER
    assert {"kind": "layer", "id": LAYER, "action": "read"} in entries


# Who may start what.


@pytest.mark.parametrize("parent_path", BUNDLE_PARENTS)
def test_bundle_tools_start_their_artifact_build_top_level(
    parent: Parent, submitted: list[dict[str, Any]], parent_path: str
) -> None:
    parent.set(script_path=parent_path)
    response = post(
        {
            "script_path": ARTIFACT_BUILD,
            "args": {"user_id": str(USER), "bundle_id": BUNDLE},
            "top_level": True,
        }
    )
    assert response.status_code == 200, response.text
    [call] = submitted
    assert call["parent_job"] is None
    assert call["worker_tag"] == "tools"


@pytest.mark.parametrize("parent_path", BUNDLE_PARENTS)
def test_bundle_tools_start_nothing_else(
    parent: Parent, submitted: list[dict[str, Any]], parent_path: str
) -> None:
    parent.set(script_path=parent_path)
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}))
    assert_refused(post({"script_path": FINALIZE, "args": {"user_id": str(USER)}}))
    assert submitted == []


@pytest.mark.parametrize("parent_path", BUNDLE_PARENTS)
def test_bundle_tools_may_also_nest_their_build(
    parent: Parent, submitted: list[dict[str, Any]], parent_path: str
) -> None:
    parent.set(script_path=parent_path)
    response = post(
        {
            "script_path": ARTIFACT_BUILD,
            "args": {"user_id": str(USER), "bundle_id": BUNDLE},
        }
    )
    assert response.status_code == 200, response.text
    assert submitted[0]["parent_job"] == PARENT


def test_runner_children_are_never_top_level(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    assert_refused(
        post(
            {
                "script_path": "f/goat/tools/buffer",
                "args": buffer_args(),
                "top_level": True,
            }
        )
    )
    assert submitted == []


def test_runner_may_start_every_registry_tool_and_finalize_layer() -> None:
    allowed = child_jobs.CHILD_JOB_PARENTS[RUNNER]
    assert allowed == frozenset(
        {
            t.windmill_path
            for t in TOOL_REGISTRY
            if t.windmill_path.startswith("f/goat/tools/")
        }
        - {"f/goat/tools/layer_update"}
        | {FINALIZE}
    )
    assert RUNNER not in allowed


def test_runner_cannot_start_layer_update(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    """A copy's refresh and its Update dataset go only through processes'
    own checks (the refresh routes, the dispatcher, the generic route's
    refusals); no workflow step is a layer_update."""
    assert_refused(
        post(
            {
                "script_path": "f/goat/tools/layer_update",
                "args": {
                    "layer_id": str(uuid.uuid4()),
                    "refresh_wfs": True,
                    "user_id": str(USER),
                },
            }
        )
    )
    assert_refused(
        post(
            {
                "script_path": "f/goat/tools/layer_update",
                "args": {
                    "layer_id": str(uuid.uuid4()),
                    "run_id": str(uuid.uuid4()),
                    "user_id": str(USER),
                },
            }
        )
    )
    assert submitted == []


def test_child_jobs_go_to_the_worker_their_script_is_deployed_on() -> None:
    """finalize_layer is no registry tool: the runner starts it on the tools
    workers, where goatlib's sync deploys it (and where it needs a grant)."""
    from goatlib.tools.sync_windmill import WindmillSyncer

    deployed: dict[str, str] = {}

    def capture(self: object, path: str, content: str, **kwargs: Any) -> dict:
        deployed[path] = kwargs["tag"]
        return {}

    from unittest.mock import patch

    with patch.object(WindmillSyncer, "sync_special_script", capture):
        WindmillSyncer("http://windmill.test", "token").sync_workflow_scripts()
    deployed |= {t.windmill_path: t.worker_tag for t in TOOL_REGISTRY}
    children = set().union(*child_jobs.CHILD_JOB_PARENTS.values())
    assert {path: child_jobs.child_worker_tag(path) for path in children} == {
        path: deployed[path] for path in children
    }
    assert child_jobs.child_worker_tag(FINALIZE) == "tools"
    assert child_jobs.child_worker_tag(FINALIZE) == workflows_router.FINALIZE_LAYER_TAG


def test_preview_job_claiming_the_runner_path_refused(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    """Anyone who may run a preview job names its script_path freely; only a
    job of the deployed script counts as the runner."""
    parent.set(job_kind="preview")
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}))
    assert submitted == []


@pytest.mark.parametrize(
    "child",
    [
        RUNNER,
        "f/goat/tasks/purge_trash",
        "f/goat/tools/../tasks/purge_trash",
        "f/goat/tools/BUFFER",
        "",
    ],
)
def test_runner_cannot_start_scripts_outside_its_set(
    parent: Parent, submitted: list[dict[str, Any]], child: str
) -> None:
    assert_refused(post({"script_path": child, "args": buffer_args()}))
    assert submitted == []


# The token.


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN} extra"},
        {"Authorization": "Bearer jwt_someone.else.entirely"},
    ],
    ids=["none", "empty", "no token", "basic", "two tokens", "no job's token"],
)
def test_child_without_a_job_token_refused(
    parent: Parent, submitted: list[dict[str, Any]], headers: dict[str, str]
) -> None:
    assert_refused(
        post({"script_path": "f/goat/tools/buffer", "args": buffer_args()}, headers)
    )
    assert submitted == []


def test_malformed_body_of_an_unknown_caller_is_refused_before_it_is_read(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    response = TestClient(app).post(
        "/internal/jobs/child", content=b"not json", headers={}
    )
    assert_refused(response)
    assert parent.asked == []


@pytest.mark.parametrize(
    "body",
    [
        {"args": {}},
        {"script_path": "f/goat/tools/buffer"},
        {"script_path": "f/goat/tools/buffer", "args": [], "top_level": False},
        {"script_path": "f/goat/tools/buffer", "args": {}, "extra": 1},
    ],
)
def test_malformed_body_of_a_job_is_422(
    parent: Parent, submitted: list[dict[str, Any]], body: dict[str, Any]
) -> None:
    response = post(body)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid request"}
    assert submitted == []


# What a child gets and what it may not carry.


def test_server_values_replace_what_the_caller_sent(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    args = {
        **buffer_args(str(USER).upper()),
        "_grant_id": "forged",
        "_grant_key": "forged",
        "_triggered_by_email": "someone@example.org",
        "triggered_by_email": "someone@example.org",
    }
    assert post({"script_path": "f/goat/tools/buffer", "args": args}).status_code == 200
    [call] = submitted
    assert call["args"]["user_id"] == str(USER)
    for key in ("_triggered_by_email", "triggered_by_email"):
        assert key not in call["args"]


def test_child_names_the_connection_its_grant_carries(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    connection = uuid.uuid4()
    args = {
        "user_id": str(USER),
        "connection_id": str(connection),
        "project_id": PROJECT,
        "folder_id": FOLDER,
    }
    response = post({"script_path": "f/goat/tools/layer_import", "args": args})
    assert response.status_code == 200, response.text
    assert submitted[0]["connection_id"] == connection


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (job_submit.StorageScopeRefused(), 403),
        (grants.ConnectionNotAllowed("Connection not found"), 403),
        (grants.GrantIssueError("The connection's sign-in cannot be read"), 500),
    ],
    ids=["storage", "connection", "grant failed"],
)
def test_submission_refusals_and_failures(
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int,
) -> None:
    async def submit(*args: Any, **kwargs: Any) -> str:
        raise error

    monkeypatch.setattr(internal, "submit_job", submit)
    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == status
    if status == 403:
        assert response.json() == {"detail": "Not allowed"}
    else:
        # A constant text: nothing of the error reaches the job.
        assert "sign-in" not in response.text


def test_failed_access_check_is_no_refusal(
    parent: Parent,
    submitted: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(user_id: object, entries: list) -> list:
        raise RuntimeError("database down")

    monkeypatch.setattr(access, "denied_references", broken)
    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == 503
    assert submitted == []


def test_location_refusal_is_403(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    """The location check answers a direct submission with 422; a child
    gets the uniform refusal."""
    args = {**buffer_args(), "output_path": "/data/elsewhere"}
    assert_refused(post({"script_path": "f/goat/tools/buffer", "args": args}))
    assert submitted == []


def test_empty_copy_of_template_checked(
    parent: Parent,
    submitted: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[tuple[str, str]] = []

    async def not_a_template_input(template_id: str, layer_id: str) -> None:
        checked.append((template_id, layer_id))
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Resource not found")

    monkeypatch.setattr(internal, "ensure_empty_copy_of_template", not_a_template_input)
    template = str(uuid.uuid4())
    args = {
        "user_id": str(USER),
        "source_layer_id": LAYER,
        "template_id": template,
        "copy_content": False,
        "project_id": PROJECT,
        "folder_id": FOLDER,
    }
    assert_refused(post({"script_path": "f/goat/tools/layer_copy", "args": args}))
    assert checked == [(template, LAYER)]
    assert submitted == []


# What the runner really sends (built by goatlib, not by hand).


def _graph(process_id: str, config: dict[str, Any]) -> tuple[list, list]:
    nodes = [
        {"id": "d1", "data": {"type": "dataset", "layerId": LAYER}},
        {
            "id": "t1",
            "data": {
                "type": "tool",
                "processId": process_id,
                "label": "Step",
                "config": config,
            },
        },
    ]
    edges = [
        {
            "id": "e1",
            "source": "d1",
            "target": "t1",
            "targetHandle": "input_layer_id",
        }
    ]
    return nodes, edges


def _runner_args(process_id: str, config: dict[str, Any]) -> dict[str, Any]:
    nodes, edges = _graph(process_id, config)
    args = build_check_arguments(nodes[1], nodes, edges, [])
    # A run's own values in place of the check's placeholders.
    return {
        **args,
        "user_id": str(USER),
        "project_id": PROJECT,
        "folder_id": FOLDER,
        "workflow_id": WORKFLOW,
        "language": "de",
    }


@pytest.mark.parametrize(
    ("process_id", "config"),
    [
        ("buffer", {"distances": [100]}),
        ("centroid", {}),
        ("layer_create_filtered", {}),
    ],
)
def test_runner_tool_steps_pass(
    parent: Parent,
    submitted: list[dict[str, Any]],
    process_id: str,
    config: dict[str, Any],
) -> None:
    args = _runner_args(process_id, config)
    assert args["temp_mode"] is True
    response = post({"script_path": f"f/goat/tools/{process_id}", "args": args})
    assert response.status_code == 200, response.text
    assert submitted[0]["parent_job"] == PARENT


def test_runner_step_reading_a_temp_result_passes(
    parent: Parent, submitted: list[dict[str, Any]]
) -> None:
    args = {
        **_runner_args("buffer", {"distances": [100]}),
        "input_layer_id": f"{WORKFLOW}:t0:{LAYER}",
    }
    response = post({"script_path": "f/goat/tools/buffer", "args": args})
    assert response.status_code == 200, response.text


def _finalize_export() -> dict[str, Any]:
    """As `workflow_runner` builds it for an export node."""
    return {
        "user_id": str(USER),
        "workflow_id": WORKFLOW,
        "node_id": "t1",
        "export_node_id": "x1",
        "project_id": PROJECT,
        "folder_id": FOLDER,
        "layer_name": "Result",
        "delete_temp": False,
        "overwrite_previous": True,
        "style": {"color": [255, 0, 0], "opacity": 0.8},
    }


def _finalize_append() -> dict[str, Any]:
    """As `workflow_runner.run_append_nodes` builds it."""
    return {
        "user_id": str(USER),
        "workflow_id": WORKFLOW,
        "node_id": "t1",
        "export_node_id": "a1",
        "project_id": PROJECT,
        "folder_id": FOLDER,
        "target_layer_id": LAYER,
        "add_to_project": True,
        "delete_temp": False,
    }


@pytest.mark.parametrize(
    "args", [_finalize_export(), _finalize_append()], ids=["export", "append"]
)
def test_runner_finalize_steps_pass_with_a_grant(
    parent: Parent, submitted: list[dict[str, Any]], args: dict[str, Any]
) -> None:
    response = post({"script_path": FINALIZE, "args": args})
    assert response.status_code == 200, response.text
    [call] = submitted
    assert call["script_path"] == FINALIZE
    assert call["worker_tag"] == "tools"
    assert call["parent_job"] == PARENT


def test_append_needs_write_on_its_target(
    parent: Parent,
    submitted: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[dict[str, str]] = []

    async def deny_writes(user_id: object, entries: list[dict[str, str]]) -> list:
        asked.extend(entries)
        return [e for e in entries if e["kind"] == "layer" and e["action"] == "write"]

    monkeypatch.setattr(access, "denied_references", deny_writes)
    assert_refused(post({"script_path": FINALIZE, "args": _finalize_append()}))
    assert {"kind": "layer", "id": LAYER, "action": "write"} in asked
    assert submitted == []


# The record `submit_job` writes.


async def test_a_bundle_tools_job_is_recorded_as_a_parent(
    fake_grant_store: Any,
) -> None:
    windmill = FakeWindmill([PARENT])
    await job_submit.submit_job(
        "f/goat/tools/bundle_import",
        {"user_id": str(USER), "bundle_id": BUNDLE},
        user_id=USER,
        worker_tag="tools",
        windmill=windmill,  # type: ignore[arg-type]
    )
    assert fake_grant_store.parents == {PARENT: ("f/goat/tools/bundle_import", USER)}


class CancellingWindmill(FakeWindmill):
    """Records cancellations instead of refusing them."""

    def __init__(self, job_ids: list[str]) -> None:
        super().__init__(job_ids)
        self.cancelled: list[str] = []

    async def cancel_job(self, job_id: str, reason: str = "") -> str:
        self.cancelled.append(job_id)
        return "cancelled"


async def _record_fails(*args: Any) -> None:
    raise OSError("database down")


async def test_a_parent_that_cannot_be_recorded_is_cancelled(
    fake_grant_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    windmill = CancellingWindmill([PARENT])
    monkeypatch.setattr(child_jobs, "record_parent", _record_fails)
    with pytest.raises(job_submit.ParentRecordError):
        await job_submit.submit_job(
            RUNNER,
            {"user_id": str(USER)},
            user_id=USER,
            worker_tag="workflows",
            windmill=windmill,  # type: ignore[arg-type]
        )
    assert windmill.cancelled == [PARENT]


async def test_a_tools_parent_that_cannot_be_recorded_leaves_no_grant(
    fake_grant_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle builder on the tools workers: cancelled, and its grant row
    deleted and its login dropped, as when the grant cannot be bound."""
    from goatlib.grants import DbLogin

    from processes.services import job_logins

    login = DbLogin(user="goat_job_0123456789ab", password="pw", valid_until=_now())
    dropped: list[str] = []

    async def create_job_login(**_: Any) -> DbLogin:
        return login

    async def drop(name: str) -> None:
        dropped.append(name)

    monkeypatch.setattr(grants, "issue_grant", REAL_STORE["issue_grant"])
    monkeypatch.setattr(grants, "attach_job", REAL_STORE["attach_job"])
    monkeypatch.setattr(grants, "discard_grant", REAL_STORE["discard_grant"])
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: object())
    monkeypatch.setattr(job_logins, "create_job_login", create_job_login)
    monkeypatch.setattr(grants, "_drop_job_login", drop)
    monkeypatch.setattr(child_jobs, "record_parent", _record_fails)
    windmill = CancellingWindmill([PARENT])
    with pytest.raises(job_submit.ParentRecordError):
        await job_submit.submit_job(
            "f/goat/tools/bundle_import",
            {"user_id": str(USER), "bundle_id": BUNDLE},
            user_id=USER,
            worker_tag="tools",
            windmill=windmill,  # type: ignore[arg-type]
        )
    assert windmill.cancelled == [PARENT]
    [sent] = windmill.submitted
    assert "_grant_id" in sent["args"]
    assert fake_grant_store.pool.grants == {}
    assert dropped == [login.user]


def _now() -> Any:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


# Failures that are no refusal: 503, a constant body.


def test_unreadable_parent_record_is_503(
    parent: Parent,
    submitted: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def pool_down() -> Any:
        raise OSError("database down at db.example.org")

    monkeypatch.setattr(access, "get_pool", pool_down)
    response = post({"script_path": "f/goat/tools/buffer", "args": buffer_args()})
    assert response.status_code == 503
    assert response.json() == {"detail": "Access could not be checked"}
    assert submitted == []


def test_a_step_that_is_itself_a_parent_and_cannot_be_recorded_is_503(
    parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner step running a bundle tool: the real `submit_job` cannot
    record it, cancels it, and the route answers 503."""
    windmill = CancellingWindmill([CHILD])
    monkeypatch.setattr(job_submit, "windmill_client", windmill)
    monkeypatch.setattr(child_jobs, "record_parent", _record_fails)
    response = post(
        {
            "script_path": "f/goat/tools/bundle_import",
            "args": {"user_id": str(USER), "bundle_id": BUNDLE, "folder_id": FOLDER},
        }
    )
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": "Access could not be checked"}
    assert windmill.cancelled == [CHILD]


def test_a_workflow_that_cannot_be_recorded_is_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from processes.deps.auth import get_user_id

    windmill = CancellingWindmill([PARENT])
    monkeypatch.setattr(workflows_router, "windmill_client", windmill)
    monkeypatch.setattr(child_jobs, "record_parent", _record_fails)
    monkeypatch.setattr(
        workflows_router, "_workflow_issues", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(workflows_router, "cleanup_workflow_temp", lambda **_: None)
    monkeypatch.setattr(
        "processes.services.credit_gate.assert_credits_available",
        AsyncMock(return_value=None),
    )
    app.dependency_overrides[get_user_id] = lambda: USER
    try:
        response = TestClient(app).post(
            f"/workflows/{WORKFLOW}/execute",
            json={
                "project_id": PROJECT,
                "folder_id": FOLDER,
                "nodes": [],
                "edges": [],
            },
        )
    finally:
        app.dependency_overrides.pop(get_user_id, None)
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": "The workflow could not be started, try again"}
    assert windmill.cancelled == [PARENT]


def test_a_refusal_logs_no_caller_text(
    parent: Parent,
    submitted: list[dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    caplog.set_level(logging.INFO, logger=internal.__name__)
    probe = "f/goat/tasks/purge_trash\nforged line"
    assert_refused(post({"script_path": probe, "args": buffer_args()}))
    assert "forged line" not in caplog.text
    assert "purge_trash" not in caplog.text
    assert "child=<other>" in caplog.text


def test_a_bundle_tool_that_cannot_be_recorded_is_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bundle builders are submitted by `execute_process`."""
    from processes.config import settings
    from processes.deps.auth import get_optional_user_id, get_user_id
    from processes.routers import processes as processes_router

    windmill = CancellingWindmill([PARENT])
    monkeypatch.setattr(processes_router, "windmill_client", windmill)
    monkeypatch.setattr(child_jobs, "record_parent", _record_fails)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)
    app.dependency_overrides[get_optional_user_id] = lambda: USER
    app.dependency_overrides[get_user_id] = lambda: USER
    try:
        response = TestClient(app).post(
            "/processes/bundle_import/execution",
            json={"inputs": {"bundle_id": BUNDLE, "folder_id": FOLDER}},
        )
    finally:
        app.dependency_overrides.pop(get_optional_user_id, None)
        app.dependency_overrides.pop(get_user_id, None)
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": "The job could not be started, try again"}
    assert windmill.cancelled == [PARENT]
