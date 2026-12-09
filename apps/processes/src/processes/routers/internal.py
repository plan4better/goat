"""Routes for Windmill jobs, not for users (spec 9.4).

A job authenticates with its own Windmill job token (`WM_TOKEN`) in the
`Authorization` header; nothing here reads a user's token. The ingress of
every deployment leaves `/internal/` out, but the routes do not rely on it:
the token binding, the single use and the expiry protect them on their own.
No request or response body, and no token, is ever logged.
"""

from __future__ import annotations

import base64
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from processes.services import access, child_jobs, grants
from processes.services.access import (
    empty_copy_of_template,
    ensure_allowed,
    ensure_empty_copy_of_template,
    tool_references,
)
from processes.services.child_jobs import (
    CHILD_JOB_PARENTS,
    TOP_LEVEL_PARENTS,
    child_worker_tag,
)
from processes.services.job_submit import (
    ParentRecordError,
    StorageScopeRefused,
    connection_input,
    submit_job,
    tool_of,
)
from processes.services.windmill_client import WindmillError, windmill_client

logger = logging.getLogger(__name__)

#: Caller-sent identity a child never carries (as `execute_process`).
_DROPPED_ARGS = frozenset({"_triggered_by_email", "triggered_by_email"})
#: Every script a job may start, so a log line names only known paths.
_KNOWN_CHILDREN = frozenset().union(*CHILD_JOB_PARENTS.values())


router = APIRouter(prefix="/internal", include_in_schema=False)


def bearer_token(authorization: str | None) -> str | None:
    """The token of an `Authorization: Bearer <token>` header, else None."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


def _refused() -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Not allowed"})


@router.post("/grants/{grant_id}/redeem")
async def redeem_grant(
    grant_id: UUID,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """The grant's ciphertext for the job it was issued for, once: 200
    `{"ciphertext": <base64>}`; 403 for a token that is no job token of the
    grant's job (the grant stays); 404 for no grant (redeemed, never
    issued, or deleted after it expired); 410 `{"reason": "expired"}` for
    an expired one, which is deleted."""
    token = bearer_token(authorization)
    if token is None:
        logger.info("grant.redeem refused grant=%s reason=no_token", grant_id)
        return _refused()
    pool = await access.get_pool()
    try:
        ciphertext = await grants.redeem(pool, grant_id, token)
    except grants.GrantBindingError:
        logger.info("grant.redeem refused grant=%s reason=binding", grant_id)
        return _refused()
    except grants.GrantNotFound:
        logger.info("grant.redeem gone grant=%s", grant_id)
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    except grants.GrantExpiredError:
        logger.info("grant.redeem expired grant=%s", grant_id)
        return JSONResponse(status_code=410, content={"reason": "expired"})
    logger.info("grant.redeem ok grant=%s", grant_id)
    return JSONResponse(
        status_code=200,
        content={"ciphertext": base64.b64encode(ciphertext).decode("ascii")},
    )


class ChildJobRequest(BaseModel):
    """The child a running job asks processes to start."""

    model_config = ConfigDict(extra="forbid")

    script_path: str
    args: dict[str, Any]
    top_level: bool = False


def _user_of(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"detail": "Access could not be checked"}
    )


def _child_refused(parent_id: str, script_path: str, reason: str) -> JSONResponse:
    # The caller's path only when it is one GOAT knows: no caller text in logs.
    shown = script_path if script_path in _KNOWN_CHILDREN else "<other>"
    logger.info(
        "child job refused parent=%s child=%s reason=%s", parent_id, shown, reason
    )
    return _refused()


@router.post("/jobs/child")
async def start_child_job(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """Start a child of the running job whose token is presented: 200
    `{"job_id": <id>}`.

    The parent is the queued or running job of the token, and must be one
    processes submitted itself: its script and user come from processes'
    record (`child_jobs.recorded_parent`), never from the arguments Windmill
    reports, and Windmill must report it as a job of that deployed script
    (`job_kind` script: a preview job names any `script_path` it likes).
    The parent's script must be allowed to start this child
    (`CHILD_JOB_PARENTS`), and only a bundle builder's child may be a job of
    its own (`top_level`). The child runs for the recorded user
    (`args.user_id` must name the same), who must be allowed everything it
    names, as for a direct submission (`execute_process`); then `submit_job`
    submits it with its grant. 403 "Not allowed" for every refusal; 422 for
    a body that is no request, once the token is a job's; 503 when access
    or the parent record cannot be checked or a child that is itself a
    parent cannot be recorded, 500 when the child cannot be submitted.
    """
    token = bearer_token(authorization)
    if token is None:
        logger.info("child job refused reason=no_token")
        return _refused()
    parent = await windmill_client.queued_job_of_token(token)
    if parent is None:
        logger.info("child job refused reason=binding")
        return _refused()
    parent_id = str(parent["id"])
    try:
        child = ChildJobRequest.model_validate_json(await request.body())
    except ValidationError:
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})
    script_path = child.script_path

    try:
        recorded = await child_jobs.recorded_parent(await access.get_pool(), parent_id)
    except Exception as error:  # noqa: BLE001
        logger.error("child job: parent record unreadable: %s", type(error).__name__)
        return _unavailable()
    if recorded is None:
        return _child_refused(parent_id, script_path, "unrecorded")
    parent_script, user_id = recorded
    if parent.get("job_kind") != "script" or parent.get("script_path") != parent_script:
        return _child_refused(parent_id, script_path, "parent")
    if script_path not in CHILD_JOB_PARENTS.get(parent_script, frozenset()):
        return _child_refused(parent_id, script_path, "child")
    if child.top_level and parent_script not in TOP_LEVEL_PARENTS:
        return _child_refused(parent_id, script_path, "top_level")
    if _user_of(child.args.get("user_id")) != user_id:
        return _child_refused(parent_id, script_path, "user")

    tool = tool_of(script_path)
    args = {
        **{k: v for k, v in child.args.items() if k not in _DROPPED_ARGS},
        "user_id": str(user_id),
    }
    try:
        await ensure_allowed(
            user_id, tool_references(tool, args, user_id, from_runner=True)
        )
        empty_copy = empty_copy_of_template(tool, args)
        if empty_copy:
            await ensure_empty_copy_of_template(*empty_copy)
    except HTTPException as error:
        if error.status_code >= 500:
            return _unavailable()
        return _child_refused(parent_id, script_path, "access")

    try:
        job_id = await submit_job(
            script_path,
            args,
            user_id=user_id,
            worker_tag=child_worker_tag(script_path),
            connection_id=connection_input(args),
            parent_job=None if child.top_level else parent_id,
        )
    except (StorageScopeRefused, grants.ConnectionNotAllowed):
        return _child_refused(parent_id, script_path, "grant")
    except ParentRecordError:
        return _unavailable()
    except (grants.GrantIssueError, WindmillError) as error:
        logger.error(
            "child job not started parent=%s child=%s: %s",
            parent_id,
            script_path,
            type(error).__name__,
        )
        return JSONResponse(
            status_code=500, content={"detail": "The job could not be started"}
        )
    logger.info(
        "child job started parent=%s child=%s job=%s", parent_id, script_path, job_id
    )
    return JSONResponse(status_code=200, content={"job_id": job_id})
