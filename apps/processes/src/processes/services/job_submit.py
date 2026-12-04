"""Submitting a Windmill job, with its grant when it runs on the tools workers.

Every job processes starts goes through `submit_job`. A job for the
`tools` workers (every registry tool on that tag, and the workflow's
`finalize_layer` step) gets a single-use grant (`grants.py`): its database
login, its storage credentials and, when it reads a saved connection, that
connection's sign-in. The job's arguments carry only `_grant_id` and
`_grant_key`. Jobs for the other workers (`print`, `workflows`) keep the
static credentials those workers hold in 2a and get no grant.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from goatlib.grants import SignIn

from processes.config import settings
from processes.services import access, child_jobs, grants
from processes.services.job_logins import JobCredentials
from processes.services.storage_scopes import StorageScope, storage_scope_for
from processes.services.windmill_client import WindmillClient, windmill_client

logger = logging.getLogger(__name__)

#: The worker tag whose jobs get a grant.
GRANTED_TAG = "tools"
#: The job arguments a grant travels in; never taken from a caller.
GRANT_ARGS = frozenset({"_grant_id", "_grant_key"})


class ParentRecordError(Exception):
    """A job that may start children could not be recorded as a parent
    (`child_jobs`); it was cancelled. The caller answers 503."""


class StorageScopeRefused(Exception):  # noqa: N818
    """The job's arguments name storage outside what the user may touch (an
    upload of another user's). The caller answers 403 and submits nothing."""


def tool_of(script_path: str) -> str:
    """The tool a Windmill script path runs (`f/goat/tools/buffer` ->
    `buffer`)."""
    return script_path.rstrip("/").rsplit("/", 1)[-1]


def connection_input(inputs: dict[str, Any]) -> UUID | None:
    """The saved connection a run names (`connection_id`, which the access
    check already let through), whose sign-in its grant carries."""
    value = inputs.get("connection_id")
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except ValueError:
        return None


async def _grant_pool() -> Any:
    """The pool grants are stored with (processes' own database pool)."""
    return await access.get_pool()


async def linked_connection(pool: Any, tool: str, args: dict[str, Any]) -> UUID | None:
    """The connection a run reads that its arguments do not name: a
    `layer_update` that refreshes a WFS copy reads the connection its layer
    is linked to (`connection_layer`)."""
    if tool != "layer_update" or not args.get("refresh_wfs"):
        return None
    try:
        layer_id = UUID(str(args.get("layer_id")))
    except ValueError:
        return None
    found = await pool.fetchval(
        f'SELECT connection_id FROM "{settings.CUSTOMER_SCHEMA}".connection_layer '
        "WHERE layer_id = $1",
        layer_id,
    )
    return found if isinstance(found, UUID) else None


async def submit_job(
    script_path: str,
    args: dict[str, Any],
    *,
    user_id: UUID,
    worker_tag: str,
    connection_id: UUID | None = None,
    signin: SignIn | None = None,
    storage: StorageScope | None = None,
    parent_job: str | None = None,
    windmill: WindmillClient | None = None,
) -> str:
    """Submits ``script_path`` with ``args`` for ``user_id`` and returns the
    Windmill job id.

    For ``worker_tag == "tools"``: a grant with a database login, storage
    credentials for ``storage`` (else the scope of the tool and arguments,
    ``storage_scope_for``) and the sign-in of ``connection_id`` (else of the
    connection the run reads, ``linked_connection``), or ``signin``; its id
    and key join the arguments, and the job id is written to it once
    submitted. A submission that fails deletes the grant and drops its
    login. A job of a script that may start children is recorded with
    ``user_id`` (``child_jobs.record_parent``); without the record it is
    cancelled (``ParentRecordError``). ``StorageScopeRefused`` for storage outside the user's;
    ``grants.ConnectionNotAllowed`` for a connection the user may not read.
    Grant arguments a caller sent are dropped, for every tag.
    """
    client = windmill or windmill_client
    job_args = {key: value for key, value in args.items() if key not in GRANT_ARGS}
    if worker_tag != GRANTED_TAG:
        job_id = await client.run_script_async(
            script_path=script_path, args=job_args, parent_job=parent_job
        )
        await _record_parent(client, job_id, script_path, user_id)
        return job_id

    tool = tool_of(script_path)
    if storage is None:
        try:
            storage = storage_scope_for(tool, job_args, user_id)
        except ValueError:
            raise StorageScopeRefused() from None
    pool = await _grant_pool()
    if connection_id is None and signin is None:
        connection_id = await linked_connection(pool, tool, job_args)
    issued = await grants.issue_grant(
        pool,
        connection_id=connection_id,
        signin=signin,
        credentials=JobCredentials(db=True, storage=storage),
        user_id=user_id,
    )
    job_args["_grant_id"] = str(issued.grant_id)
    job_args["_grant_key"] = issued.key
    try:
        job_id = await client.run_script_async(
            script_path=script_path, args=job_args, parent_job=parent_job
        )
    except BaseException:
        await grants.discard_grant(pool, issued)
        raise
    try:
        await grants.attach_job(pool, issued.grant_id, job_id)
    except BaseException:
        # Without its job id the grant can never be redeemed: the job would
        # only fail later. Stop it now and say so.
        logger.error("The grant of job %s could not be bound to it", job_id)
        await grants.discard_grant(pool, issued)
        try:
            await client.cancel_job(job_id, "Its credentials could not be issued")
        except Exception as error:  # noqa: BLE001
            logger.error("Job %s could not be cancelled: %s", job_id, error)
        raise
    await _record_parent(client, job_id, script_path, user_id, pool, issued)
    return job_id


async def _record_parent(
    client: WindmillClient,
    job_id: str,
    script_path: str,
    user_id: UUID,
    pool: Any = None,
    issued: grants.IssuedGrant | None = None,
) -> None:
    """Record a job that may start children (`child_jobs`). A job whose
    record cannot be written is cancelled, since none of its children would
    be started, and its grant deleted with its login, as when it cannot be
    bound; ``ParentRecordError`` then."""
    if script_path not in child_jobs.CHILD_JOB_PARENTS:
        return
    try:
        pool = pool if pool is not None else await _grant_pool()
        await child_jobs.record_parent(pool, job_id, script_path, user_id)
    except BaseException as failure:
        logger.error("Job %s could not be recorded as a parent", job_id)
        if issued is not None:
            await grants.discard_grant(pool, issued)
        try:
            await client.cancel_job(job_id, "It could not be recorded")
        except Exception as error:  # noqa: BLE001
            logger.error("Job %s could not be cancelled: %s", job_id, error)
        if isinstance(failure, Exception):
            raise ParentRecordError() from failure
        raise
