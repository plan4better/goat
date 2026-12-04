"""Which Windmill job a job token (WM_TOKEN) was issued for.

Runs against a real Windmill (the stack's, from WINDMILL_URL/WINDMILL_TOKEN):
two preview flows each run one Python step that hands its own WM_TOKEN to
the test through the flow's user state, then sleeps. The token never goes
to the job log or to the test output.

This pins the token format `WindmillClient.job_of_token` relies on (`jwt_`
plus a JWT whose signed `job_id` claim names the job, checked through
`/users/whoami`): a Windmill upgrade that changes it fails here.

`goat-stack run` does not export WINDMILL_*, so export the repository's
`.env` first:
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_windmill_job_token.py -m integration -v
On a busy shared worker the token hand-over (60 s at most) can time out.
"""

import asyncio
import base64
import json
import os
import uuid

import httpx
import pytest

from processes.config import settings
from processes.services.windmill_client import windmill_client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("WINDMILL_URL"),
        reason="needs a Windmill: export WINDMILL_URL and WINDMILL_TOKEN",
    ),
]

TOKEN_KEY = "wm_token"

STEP_CODE = f"""
import os
import time

import wmill


def main():
    wmill.set_flow_user_state("{TOKEN_KEY}", os.environ["WM_TOKEN"])
    time.sleep(45)
    return "done"
"""


async def _start_flow() -> str:
    """Start a preview flow whose single step publishes its WM_TOKEN."""
    flow = {
        "value": {
            "modules": [
                {
                    "id": "a",
                    "value": {
                        "type": "rawscript",
                        "language": "python3",
                        "content": STEP_CODE,
                        "input_transforms": {},
                    },
                }
            ]
        },
        "args": {},
    }
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            f"{settings.WINDMILL_URL}/api/w/{settings.WINDMILL_WORKSPACE}"
            "/jobs/run/preview_flow",
            headers={"Authorization": f"Bearer {settings.WINDMILL_TOKEN}"},
            json=flow,
        )
    response.raise_for_status()
    return response.text.strip('"')


async def _token_of_running_step(flow_id: str) -> tuple[str, str]:
    """Wait until the flow's step published its token; return it and the step's job id."""
    for _ in range(120):
        token = await windmill_client.get_flow_user_state(flow_id, TOKEN_KEY)
        if token:
            flow = await windmill_client.get_job_status(flow_id)
            step_id = flow["flow_status"]["modules"][0]["job"]
            return token, step_id
        await asyncio.sleep(0.5)
    raise TimeoutError(f"flow {flow_id} did not publish its step's token")


async def _cancel(job_id: str) -> None:
    try:
        await windmill_client.cancel_job(job_id, "test_windmill_job_token done")
    except Exception:
        pass


async def _wait_for_none(token: str) -> str | None:
    """job_of_token once the job has stopped (cancel takes a moment to land)."""
    job_id = await windmill_client.job_of_token(token)
    for _ in range(40):
        if job_id is None:
            return None
        await asyncio.sleep(0.5)
        job_id = await windmill_client.job_of_token(token)
    return job_id


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _with_claims(token: str, **changes: object) -> str:
    """``token`` with its claims changed and its signature kept."""
    header, payload, signature = token[len("jwt_") :].split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims.update(changes)
    return f"jwt_{header}.{_b64(json.dumps(claims).encode())}.{signature}"


def _with_signature_changed(token: str) -> str:
    head, _, signature = token.rpartition(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    return f"{head}.{flipped}"


def _unsigned(token: str, **changes: object) -> str:
    """``token``'s claims (changed) under `alg: none`, without a signature."""
    _, payload, _ = _with_claims(token, **changes)[len("jwt_") :].split(".")
    header = _b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    return f"jwt_{header}.{payload}."


async def test_job_of_token_names_the_job_the_token_was_issued_for() -> None:
    # One default worker runs one step at a time: B's step starts once A's
    # flow is cancelled, so each assertion below sees its own job running.
    flow_a = await _start_flow()
    flow_b = await _start_flow()
    try:
        token_a, job_a = await _token_of_running_step(flow_a)

        assert await windmill_client.job_of_token(token_a) == job_a
        assert await windmill_client.job_of_token(settings.WINDMILL_TOKEN) is None

        await _cancel(flow_a)
        token_b, job_b = await _token_of_running_step(flow_b)

        assert job_b != job_a
        assert await windmill_client.job_of_token(token_b) == job_b
        # A's token, still valid for days, names no job once A ended, while
        # B runs: no token maps to another running job.
        assert await _wait_for_none(token_a) is None

        # Forged: A's token claiming B's job, B's token with its signature
        # changed, and B's claims unsigned. Each names B's running job; the
        # signature check through whoami refuses all three.
        assert (
            await windmill_client.job_of_token(_with_claims(token_a, job_id=job_b))
            is None
        )
        assert (
            await windmill_client.job_of_token(_with_signature_changed(token_b)) is None
        )
        assert await windmill_client.job_of_token(_unsigned(token_b)) is None
        assert await windmill_client.job_of_token(token_b[len("jwt_") :]) is None
        # B's token is still good: the refusals above are the forgeries'.
        assert await windmill_client.job_of_token(token_b) == job_b
    finally:
        await _cancel(flow_a)
        await _cancel(flow_b)


SCRIPT_CODE = """
import base64
import json
import os
import time


def main():
    # The job id the token's claims name; never the token itself.
    payload = os.environ["WM_TOKEN"][len("jwt_") :].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    time.sleep(8)
    return claims["job_id"]
"""


async def test_a_script_jobs_token_names_the_id_submission_returned() -> None:
    """A plain script job (as processes submits tools), not a flow step:
    the id the run route answers, which `attach_job` stores, is the job id
    the job's own token claims, and the job reads as queued or running
    while it runs."""
    base = f"{settings.WINDMILL_URL}/api/w/{settings.WINDMILL_WORKSPACE}"
    headers = {"Authorization": f"Bearer {settings.WINDMILL_TOKEN}"}
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            f"{base}/jobs/run/preview",
            headers=headers,
            json={"content": SCRIPT_CODE, "language": "python3", "args": {}},
        )
        response.raise_for_status()
        submitted = response.text
        try:
            running = None
            for _ in range(120):
                job = (
                    await http.get(f"{base}/jobs_u/get/{submitted}", headers=headers)
                ).json()
                if job.get("type") == "QueuedJob" and job.get("running"):
                    running = job
                    break
                await asyncio.sleep(0.5)
            assert running is not None, "the job never ran"
            assert running["canceled"] is False
            for _ in range(120):
                job = (
                    await http.get(f"{base}/jobs_u/get/{submitted}", headers=headers)
                ).json()
                if job.get("type") == "CompletedJob":
                    break
                await asyncio.sleep(0.5)
        finally:
            await _cancel(submitted)
    assert job.get("success") is True, job.get("result")
    # As text: run_script_async hands response.text to attach_job as is.
    assert job["result"] == submitted
    assert job["result"] == str(uuid.UUID(submitted))


async def test_only_a_deployed_scripts_job_reads_as_a_script_job() -> None:
    """The child-job route trusts a parent's `script_path` only for
    `job_kind == "script"`: a preview job names any path it likes. A job of
    a deployed script (run by path) reads as `script`, with that path and
    the arguments it was started with; a preview claiming the same path
    reads as `preview`. The probe script lives only for this test."""
    base = f"{settings.WINDMILL_URL}/api/w/{settings.WINDMILL_WORKSPACE}"
    headers = {"Authorization": f"Bearer {settings.WINDMILL_TOKEN}"}
    path = f"f/goat/child_probe_{uuid.uuid4().hex[:12]}"
    code = "import time\n\n\ndef main(user_id: str):\n    time.sleep(6)\n    return 1\n"
    args = {"user_id": str(uuid.uuid4())}

    async def running(http: httpx.AsyncClient, job_id: str) -> dict:
        for _ in range(120):
            job = (
                await http.get(f"{base}/jobs_u/get/{job_id}", headers=headers)
            ).json()
            if job.get("type") == "QueuedJob" and job.get("running"):
                return job
            await asyncio.sleep(0.5)
        raise AssertionError("the job never ran")

    async with httpx.AsyncClient(timeout=30) as http:
        created = await http.post(
            f"{base}/scripts/create",
            headers=headers,
            json={
                "path": path,
                "content": code,
                "summary": "child probe",
                "description": "",
                "language": "python3",
            },
        )
        created.raise_for_status()
        started: list[str] = []
        try:
            for _ in range(120):
                by_path = await http.post(
                    f"{base}/jobs/run/p/{path}", headers=headers, json=args
                )
                if by_path.status_code == 201:
                    break
                await asyncio.sleep(0.5)  # the script's lock is still building
            by_path.raise_for_status()
            started.append(by_path.text)
            preview = await http.post(
                f"{base}/jobs/run/preview",
                headers=headers,
                json={
                    "content": code,
                    "language": "python3",
                    "path": path,
                    "args": args,
                },
            )
            preview.raise_for_status()
            started.append(preview.text)

            script_job = await running(http, by_path.text)
            preview_job = await running(http, preview.text)
        finally:
            for job_id in started:
                await _cancel(job_id)
            await http.post(f"{base}/scripts/delete/p/{path}", headers=headers)
    assert script_job["job_kind"] == "script"
    assert script_job["script_path"] == path
    assert script_job["args"] == args
    assert preview_job["job_kind"] == "preview"
    assert preview_job["script_path"] == path
