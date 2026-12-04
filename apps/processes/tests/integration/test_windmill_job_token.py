"""Which Windmill job a job token (WM_TOKEN) was issued for.

Runs against a real Windmill (the stack's, from WINDMILL_URL/WINDMILL_TOKEN):
two preview flows each run one Python step that hands its own WM_TOKEN to
the test through the flow's user state, then sleeps. The token never goes
to the job log or to the test output.
"""

import asyncio
import os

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
    # No Windmill 1.751 route returns the job a token was issued for, so
    # WindmillClient has no job_of_token. raises= keeps any other failure
    # (Windmill down, token hand-over broken) a real failure.
    pytest.mark.xfail(
        strict=True,
        raises=AttributeError,
        reason="no token binding in Windmill 1.751",
    ),
]

TOKEN_KEY = "wm_token"

STEP_CODE = f"""
import os
import time

import wmill


def main():
    wmill.set_flow_user_state("{TOKEN_KEY}", os.environ["WM_TOKEN"])
    time.sleep(20)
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
        assert await _wait_for_none(token_a) is None
    finally:
        await _cancel(flow_a)
        await _cancel(flow_b)
