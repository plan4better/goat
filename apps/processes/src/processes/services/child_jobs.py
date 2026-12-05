"""Jobs that start jobs: which may start which, and the record of the
parents processes itself submitted.

A running job starts its children through `POST /internal/jobs/child`
(`routers/internal.py`), so processes stays the only issuer of grants. A
parent counts only when processes submitted it: `submit_job` records each
job of a script in `CHILD_JOB_PARENTS` with the user it was submitted for
(`child_job_parent`), and the route takes the parent's script and user from
that record, not from what Windmill reports of the job's arguments.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import UUID

from goatlib.tools.registry import TOOL_REGISTRY

from processes.config import settings

#: The workflow runner and the step that saves a step's result as a layer.
#: The worker tags are the ones goatlib's sync deploys them with
#: (`WindmillSyncer.sync_workflow_scripts`).
WORKFLOW_RUNNER_PATH = "f/goat/tools/workflow_runner"
WORKFLOW_RUNNER_TAG = "workflows"
FINALIZE_LAYER_PATH = "f/goat/tools/finalize_layer"
FINALIZE_LAYER_TAG = "tools"

#: The registry's tools, by Windmill path, with the worker each runs on.
_TOOL_TAGS: dict[str, str] = {
    t.windmill_path: t.worker_tag
    for t in TOOL_REGISTRY
    if t.windmill_path.startswith("f/goat/tools/")
}
#: The bundle tools that start the build of their bundle's artifacts, as a
#: job of its own (top level).
BUNDLE_BUILDERS = frozenset(
    {
        "f/goat/tools/bundle_import",
        "f/goat/tools/fetch_street_network",
        "f/goat/tools/fetch_pt_network",
        "f/goat/tools/bundle_create_filtered",
    }
)
ARTIFACT_BUILD_PATH = "f/goat/tools/bundle_artifact_rebuild"

#: Registry tools that are never a workflow step. `layer_update` refreshes
#: or replaces a layer's data: a connection copy is refreshed only through
#: the refresh routes and the dispatcher, and the generic process route
#: refuses its refresh and an upload onto a kept-updated copy. A workflow
#: that needs it gets those checks in a shared place first.
NOT_WORKFLOW_STEPS = frozenset({"f/goat/tools/layer_update"})

#: The scripts a running job may start, by the script of the job. The runner
#: starts each step's tool and the `finalize_layer` of its exports and
#: appends (no registry tool, so named here; it runs on the tools workers and
#: needs its grant like any step), always as its own children.
CHILD_JOB_PARENTS: dict[str, frozenset[str]] = {
    WORKFLOW_RUNNER_PATH: (frozenset(_TOOL_TAGS) - NOT_WORKFLOW_STEPS)
    | {FINALIZE_LAYER_PATH},
    **{parent: frozenset({ARTIFACT_BUILD_PATH}) for parent in BUNDLE_BUILDERS},
}
#: The parents whose children may be jobs of their own rather than children.
TOP_LEVEL_PARENTS = BUNDLE_BUILDERS

#: How long a parent's record lasts: longer than any job waits and runs. The
#: route also requires Windmill to report the job queued or running.
PARENT_RECORD_SECONDS = 24 * 3600
#: How long the route waits for the record of a parent that was submitted a
#: moment ago (the job can start before `submit_job` has written it).
RECORD_WAIT_SECONDS = 5.0
_RECORD_POLL_SECONDS = 0.2


def child_worker_tag(script_path: str) -> str:
    """The worker tag a child script is deployed on, and submitted with."""
    if script_path == FINALIZE_LAYER_PATH:
        return FINALIZE_LAYER_TAG
    return _TOOL_TAGS[script_path]


def _table() -> str:
    return f'"{settings.CUSTOMER_SCHEMA}".child_job_parent'


async def record_parent(
    pool: Any, job_id: str, script_path: str, user_id: UUID
) -> None:
    """Record that processes submitted ``job_id``, a job of ``script_path``,
    for ``user_id``. Expired records are deleted by the refresh dispatcher's
    housekeeping."""
    await pool.execute(
        f"INSERT INTO {_table()} (job_id, script_path, user_id, expires_at) "
        "VALUES ($1, $2, $3, now() + make_interval(secs => $4))",
        job_id,
        script_path,
        user_id,
        float(PARENT_RECORD_SECONDS),
    )


async def recorded_parent(pool: Any, job_id: str) -> tuple[str, UUID] | None:
    """The script and user processes recorded for ``job_id``, or None when it
    submitted no such parent (or its record expired). Waits up to
    ``RECORD_WAIT_SECONDS`` for a record still being written."""
    deadline = time.monotonic() + RECORD_WAIT_SECONDS
    while True:
        row = await pool.fetchrow(
            f"SELECT script_path, user_id FROM {_table()} "
            "WHERE job_id = $1 AND expires_at > now()",
            job_id,
        )
        if row is not None:
            return str(row["script_path"]), UUID(str(row["user_id"]))
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(_RECORD_POLL_SECONDS)
