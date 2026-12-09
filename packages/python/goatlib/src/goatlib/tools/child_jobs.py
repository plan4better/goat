"""Starting a job from a running job, through processes.

A tools job holds no credentials of its own: it gets them from the grant
processes issues when it submits the job. So a job that starts another (a
workflow's tool steps, a bundle import's artifact build) does not start it at
Windmill itself but asks processes, presenting its own Windmill token
(``WM_TOKEN``). processes checks that this job's script may start that
child, for its own user, and that the user may use everything the child
names, as for a direct submission, then submits it with its grant.

A child the job may not start, or cannot start, fails the job: unlike a grant
that waited too long in the queue, it is no reason to skip it. Stdlib at
import; ``httpx`` loads only to send.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

#: processes' route for starting a child job.
CHILD_JOB_ROUTE = "/internal/jobs/child"


class ChildJobError(RuntimeError):
    """The child job could not be started."""


class ChildJobRefused(ChildJobError):  # noqa: N818
    """processes refused to start the child for this job."""


def submit_child_job(
    script_path: str,
    args: dict[str, Any],
    *,
    top_level: bool = False,
    timeout: float = 30.0,
    _transport: httpx.BaseTransport | None = None,
) -> str:
    """Start ``script_path`` with ``args`` as a job of this job's user; return
    its Windmill job id.

    Sent to ``PROCESSES_INTERNAL_URL`` with ``WM_TOKEN``. The child is this
    job's child in Windmill (its ``parent_job``) unless ``top_level``, which
    makes it a job of its own, as one processes starts for a person.
    ``ChildJobRefused`` for 403, ``ChildJobError`` for anything else but a
    job id; an error names the status only, never a response body.
    """
    import httpx

    processes_url = os.environ.get("PROCESSES_INTERNAL_URL")
    wm_token = os.environ.get("WM_TOKEN")
    if not processes_url:
        raise ChildJobError(
            f"PROCESSES_INTERNAL_URL is not set: {script_path} cannot be started"
        )
    if not wm_token:
        raise ChildJobError(f"WM_TOKEN is not set: {script_path} cannot be started")
    url = f"{processes_url.rstrip('/')}{CHILD_JOB_ROUTE}"
    body = {"script_path": script_path, "args": args, "top_level": top_level}
    try:
        with httpx.Client(timeout=timeout, transport=_transport) as client:
            response = client.post(
                url, json=body, headers={"Authorization": f"Bearer {wm_token}"}
            )
    except httpx.HTTPError as error:
        raise ChildJobError(
            f"Starting {script_path} failed: {type(error).__name__}"
        ) from None
    status = response.status_code
    if status == 403:
        raise ChildJobRefused(f"Starting {script_path} was refused")
    if status != 200:
        raise ChildJobError(f"Starting {script_path} failed with status {status}")
    try:
        found = response.json()
        return str(uuid.UUID(str(found["job_id"])))
    except (ValueError, KeyError, TypeError):
        raise ChildJobError(f"Starting {script_path} returned no job id") from None
