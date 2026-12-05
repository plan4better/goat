"""A job starts its child through processes, never at Windmill directly.

`submit_child_job` posts to processes' `/internal/jobs/child` with the job's
own `WM_TOKEN`; processes checks the child as a direct submission and
issues its grant. A child the job may not start fails the job: that is a
real failure, not a grant that waited too long in the queue.
"""

import inspect
import json
import re
from pathlib import Path
from typing import Any

import goatlib
import httpx
import pytest
from goatlib.bundles import runner as bundle_runner
from goatlib.grants import GrantError
from goatlib.tools import workflow_runner
from goatlib.tools.child_jobs import ChildJobError, ChildJobRefused, submit_child_job

pytestmark = pytest.mark.unit

PROCESSES = "http://processes.example.org"
TOKEN = "jwt_eyJhbGciOiJIUzI1NiJ9.eyJqb2JfaWQiOiJ4In0.c2lnbmF0dXJl"
CHILD = "01a23229-0000-0000-0000-000000000001"
SOURCE = Path(goatlib.__file__).parent


class Processes:
    """processes' child route: records each request, answers `status`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: Any = {"job_id": CHILD}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)

    @property
    def sent(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> Processes:
    fake = Processes()
    real = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real(**{**kwargs, "transport": httpx.MockTransport(fake)})

    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setenv("PROCESSES_INTERNAL_URL", f"{PROCESSES}/")
    monkeypatch.setenv("WM_TOKEN", TOKEN)
    return fake


class NoWindmill:
    """`wmill` with its submissions forbidden and every job completed."""

    def __init__(self) -> None:
        self.polled: list[str] = []

    def run_script_async(self, *args: Any, **kwargs: Any) -> str:
        raise AssertionError("a child was started at Windmill directly")

    def get_job_status(self, job_id: str) -> str:
        self.polled.append(job_id)
        return "COMPLETED"

    def get_result(self, job_id: str, *args: Any) -> dict[str, Any]:
        return {"layer_id": "l1"}

    def Windmill(self) -> Any:  # noqa: N802
        raise AssertionError("a child was started at Windmill directly")


def test_runner_submits_through_processes(
    processes: Processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    windmill = NoWindmill()
    monkeypatch.setattr(workflow_runner, "wmill", windmill)
    inputs = {"user_id": "u", "input_layer_id": "l0", "distances": [100]}

    job_id, result = workflow_runner.run_tool_node("n1", "buffer", inputs)

    [request] = processes.requests
    assert str(request.url) == f"{PROCESSES}/internal/jobs/child"
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert processes.sent == [
        {"script_path": "f/goat/tools/buffer", "args": inputs, "top_level": False}
    ]
    # The runner waits for the child at Windmill as before.
    assert job_id == CHILD
    assert windmill.polled == [CHILD]
    assert result["job_id"] == CHILD


def test_runner_starts_finalize_layer_through_processes(
    processes: Processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_runner, "wmill", NoWindmill())
    workflow_runner.run_tool_node("x1", "finalize_layer", {"user_id": "u"})
    assert processes.sent[0]["script_path"] == "f/goat/tools/finalize_layer"


def test_artifact_build_is_top_level(
    processes: Processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wmill

    monkeypatch.setattr(wmill, "Windmill", NoWindmill().Windmill)

    job_id = bundle_runner._queue_artifact_build(bundle_id="b", user_id="u")

    assert job_id == CHILD
    assert processes.sent == [
        {
            "script_path": "f/goat/tools/bundle_artifact_rebuild",
            "args": {"user_id": "u", "bundle_id": "b"},
            "top_level": True,
        }
    ]


def test_refused_child_fails_the_job(processes: Processes) -> None:
    processes.status = 403
    processes.body = {"detail": "Not allowed"}
    with pytest.raises(ChildJobRefused) as raised:
        submit_child_job("f/goat/tools/buffer", {"user_id": "u"})
    # Not a grant error: the generated script skips only those as queue_wait.
    assert not isinstance(raised.value, GrantError)
    assert isinstance(raised.value, ChildJobError)


@pytest.mark.parametrize("status", [401, 404, 422, 500, 502, 503])
def test_other_answers_fail_the_job_naming_only_the_status(
    processes: Processes, status: int
) -> None:
    processes.status = status
    processes.body = {"detail": "secret-looking body"}
    with pytest.raises(ChildJobError) as raised:
        submit_child_job("f/goat/tools/buffer", {"user_id": "u"})
    assert str(status) in str(raised.value)
    assert "secret-looking" not in str(raised.value)
    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    "body",
    [{}, {"job_id": None}, {"job_id": "../../jobs/cancel"}, ["x"], "text"],
)
def test_answer_without_a_job_id_fails_the_job(processes: Processes, body: Any) -> None:
    processes.body = body
    with pytest.raises(ChildJobError):
        submit_child_job("f/goat/tools/buffer", {"user_id": "u"})


def test_the_job_id_comes_back_canonical(processes: Processes) -> None:
    processes.body = {"job_id": CHILD.upper()}
    assert submit_child_job("f/goat/tools/buffer", {"user_id": "u"}) == CHILD


@pytest.mark.parametrize("missing", ["PROCESSES_INTERNAL_URL", "WM_TOKEN"])
def test_without_its_settings_nothing_is_sent(
    processes: Processes, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv(missing, "")
    with pytest.raises(ChildJobError) as raised:
        submit_child_job("f/goat/tools/buffer", {"user_id": "u"})
    assert missing in str(raised.value)
    assert processes.requests == []


def test_unreachable_processes_fails_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setenv("PROCESSES_INTERNAL_URL", PROCESSES)
    monkeypatch.setenv("WM_TOKEN", TOKEN)
    with pytest.raises(ChildJobError) as raised:
        submit_child_job(
            "f/goat/tools/buffer",
            {"user_id": "u"},
            _transport=httpx.MockTransport(unreachable),
        )
    assert "ConnectError" in str(raised.value)


def test_a_refused_step_fails_the_runner_step(
    processes: Processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_runner, "wmill", NoWindmill())
    processes.status = 403
    with pytest.raises(ChildJobRefused):
        workflow_runner.run_tool_node("n1", "buffer", {"user_id": "u"})


#: How a job would start another at Windmill itself: the wmill client's run
#: calls and Windmill's run routes.
SUBMISSION = re.compile(
    r"wmill\.run_|run_script|jobs/run|run_wait_result|run_flow|/run/p/|/run/h/"
    r"|run_preview"
)


def test_nothing_in_goatlib_submits_at_windmill_directly() -> None:
    """Every job a goatlib job starts goes through `submit_child_job`: no
    source file of goatlib names a way to start one at Windmill."""
    found = [
        f"{path.relative_to(SOURCE)}:{number}: {line.strip()}"
        for path in sorted(SOURCE.rglob("*.py"))
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if SUBMISSION.search(line)
    ]
    assert found == []
    # Both sites that start jobs do it through processes.
    for function in (
        workflow_runner.run_tool_node,
        bundle_runner._queue_artifact_build,
    ):
        assert "submit_child_job(" in inspect.getsource(function)
