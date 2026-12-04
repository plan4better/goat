"""Refreshing connection copies by hand (connectors phase 2 spec 12.3, 15).

`POST /layers/{layer_id}/refresh` is Refresh now (and Retry) of one copy,
`POST /connections/{connection_id}/refresh` Refresh all now of a
connection's copies. With the dispatcher they are the only ways a copy is
refreshed, so every refresh has a run row and a grant: the generic process
route refuses a connection refresh with a pointer here, and Update dataset
on a copy that is kept updated (P7, `kept_updated_conflict`).

A run either route starts goes on through the dispatcher's own path
(`dispatcher.start_claimed`): the owner and credit checks, the job
submitted as the layer's owner with the copy's connection, the job attached
to its run, or the run ended before a job. Refresh all now starts what fits
the dispatcher's capacity and queues the rest (`refresh_store.start_runs`),
which the next ticks start as capacity frees.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from goatlib.connections.refresh import MESSAGES, RefreshReason
from goatlib.connections.refresh_store import (
    Capacity,
    claim_of_run,
    record_skip,
    start_run,
    start_runs,
)
from pydantic import BaseModel

from processes.config import default_tz, settings
from processes.deps.auth import get_user_id
from processes.services import access, dispatcher, grants

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Refresh"])

#: The answer of the generic process route to a connection copy's refresh.
REFRESH_ROUTE_HINT = "Refresh connection copies with POST /layers/{id}/refresh"
#: `detail.code` of the 409 every refusal of an edit on a kept-updated copy
#: answers (P7), here and in geoapi.
KEPT_UPDATED = "kept_updated"
REFRESHING_ALREADY = "Refreshing already"
_NOT_FOUND = "Resource not found"


def kept_updated_conflict(
    connection_id: UUID | str | None, connection_name: str | None
) -> dict[str, Any]:
    """The 409 body of an edit refused on a kept-updated copy (P7):
    ``{"code": "kept_updated", "connection_id", "connection_name"}``, naming
    the connection entry the copy is kept updated from (a child's parent)."""
    return {
        "code": KEPT_UPDATED,
        "connection_id": str(connection_id) if connection_id is not None else None,
        "connection_name": connection_name,
    }


@dataclass(frozen=True)
class LinkedCopy:
    """A layer's ``connection_layer`` row: its schedule and the connection
    entry it was copied from (None once that connection is purged)."""

    schedule_freq: str
    connection_id: UUID | None
    connection_name: str | None


async def linked_copy(layer_id: Any) -> LinkedCopy | None:
    """The copy row of ``layer_id``, None for a layer that is no connection
    copy (or no layer id). One indexed lookup."""
    try:
        layer = UUID(str(layer_id))
    except ValueError:
        return None
    schema = settings.CUSTOMER_SCHEMA
    pool = await access.get_pool()
    row = await pool.fetchrow(
        f"SELECT cl.schedule_freq, e.id AS connection_id, e.name AS connection_name "
        f'FROM "{schema}".connection_layer cl '
        f'LEFT JOIN "{schema}".connection c ON c.id = cl.connection_id '
        f'LEFT JOIN "{schema}".connection e ON e.id = COALESCE(c.parent_id, c.id) '
        "WHERE cl.layer_id = $1",
        layer,
    )
    if row is None:
        return None
    return LinkedCopy(
        schedule_freq=row["schedule_freq"],
        connection_id=row["connection_id"],
        connection_name=row["connection_name"],
    )


async def copies_of_entry(pool: Any, entry_id: UUID) -> list[UUID]:
    """The layers copied from the connection entry ``entry_id`` (its own
    and its children's), not deleted, in layer order."""
    schema = settings.CUSTOMER_SCHEMA
    rows = await pool.fetch(
        f'SELECT cl.layer_id FROM "{schema}".connection_layer cl '
        f'JOIN "{schema}".connection c ON c.id = cl.connection_id '
        f'JOIN "{schema}".layer l ON l.id = cl.layer_id AND l.deleted_at IS NULL '
        "WHERE COALESCE(c.parent_id, c.id) = $1 "
        "ORDER BY cl.layer_id",
        entry_id,
    )
    return [row["layer_id"] for row in rows]


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)


async def refresh_copy(
    pool: Any, *, user_id: UUID, layer_id: UUID, retry: bool, now: datetime
) -> tuple[int, dict[str, Any]]:
    """Refresh now (``retry``: Retry) of one copy for ``user_id``, who must
    be able to write the layer; the answer's status and body.

    202 ``{"run_id", "job_id"}`` once its job is submitted; 200 with the
    run's outcome when it ended before a job (its owner may no longer write
    it or read the connection, or is out of credits, or the connection is
    in the trash or purged); 409 "Refreshing
    already" while a run of it is running; 503 when the job could not be
    submitted (the run ends failed); 404 for a layer that is no copy or that
    the caller cannot write."""
    refs = access.References()
    refs.add_layer(layer_id, "write")
    await access.ensure_allowed(user_id, refs)
    schema = settings.CUSTOMER_SCHEMA
    async with pool.acquire() as conn:
        try:
            run_id = await start_run(
                conn,
                schema,
                layer_id=layer_id,
                trigger="retry" if retry else "manual",
                requested_by=user_id,
                now=now,
            )
        except LookupError:
            raise _not_found() from None
        if run_id is None:
            return status.HTTP_409_CONFLICT, {"detail": REFRESHING_ALREADY}
        claim = await claim_of_run(conn, schema, run_id)
        if claim is None or claim.trashed:
            # The copy's connection was purged, or its entry is in the trash:
            # nothing to read. The run ends at once, not counted, rather than
            # waiting for recovery; the schedule stays (a restored connection
            # resumes it at its next slot).
            await record_skip(
                conn,
                schema,
                layer_id=layer_id,
                trigger="retry" if retry else "manual",
                outcome="skipped",
                reason="source_trashed",
                requested_by=user_id,
                now=now,
                default_tz=default_tz(),
                run_id=run_id,
            )
            return _ended(run_id, "skipped", "source_trashed")
    started = await dispatcher.start_claimed(pool, schema, claim, now)
    if started.job_id is not None:
        return status.HTTP_202_ACCEPTED, {
            "run_id": str(run_id),
            "job_id": started.job_id,
        }
    assert started.reason is not None
    if started.outcome == "failed":
        return status.HTTP_503_SERVICE_UNAVAILABLE, {"detail": MESSAGES[started.reason]}
    assert started.outcome is not None
    return _ended(run_id, started.outcome, started.reason)


def _ended(
    run_id: UUID, outcome: str, reason: RefreshReason
) -> tuple[int, dict[str, Any]]:
    """200 with the outcome of a run that ended before a job."""
    return status.HTTP_200_OK, {
        "run_id": str(run_id),
        "outcome": outcome,
        "reason": reason,
        "message": MESSAGES.get(reason),
    }


async def refresh_connection(
    pool: Any,
    *,
    user_id: UUID,
    connection_id: UUID,
    now: datetime,
    capacity: Capacity,
) -> dict[str, int]:
    """Refresh all now: the copies of the connection's entry that
    ``user_id`` can write, who must be able to read the connection.

    The copies that fit ``capacity`` start now as ``manual`` runs of one
    batch, each through the dispatcher's path; the rest are queued for the
    dispatcher (`refresh_store.start_runs`). Answers ``started`` (runs
    started, whatever came of each), ``queued`` and ``skipped`` (copies the
    caller cannot write). A copy with a run running is left to it and
    counted in none. 404 for a connection the caller cannot read, 503 when
    that cannot be checked."""
    try:
        entry = await grants.readable_entry(pool, connection_id, user_id)
    except grants.ConnectionNotAllowed:
        raise _not_found() from None
    except Exception:
        # As the access check answers a failure: never a pass.
        logger.exception("connection access check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Access could not be checked",
        ) from None
    copies = await copies_of_entry(pool, entry["entry_id"])
    refs = access.References()
    for layer in copies:
        refs.add_layer(layer, "write")
    denied = {row["raw_id"] for row in await access.refused_references(user_id, refs)}
    writable = [layer for layer in copies if str(layer) not in denied]
    if not writable:
        return {"started": 0, "queued": 0, "skipped": len(copies)}
    schema = settings.CUSTOMER_SCHEMA
    async with pool.acquire() as conn:
        claims, queued = await start_runs(
            conn,
            schema,
            layer_ids=writable,
            trigger="manual",
            requested_by=user_id,
            now=now,
            capacity=capacity,
        )
    for claim in claims:
        await dispatcher.start_claimed(pool, schema, claim, now)
    return {
        "started": len(claims),
        "queued": len(queued),
        "skipped": len(copies) - len(writable),
    }


class RefreshRequest(BaseModel):
    """Refresh now, or Retry of a copy that failed or is paused."""

    retry: bool = False


@router.post(
    "/layers/{layer_id}/refresh",
    summary="Refresh a connection copy now",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        200: {"description": "The run ended before a job (its outcome)"},
        404: {"description": "No copy, or not writable by the caller"},
        409: {"description": "Refreshing already"},
        503: {"description": "Could not start the refresh"},
    },
)
async def refresh_layer_route(
    layer_id: UUID,
    body: RefreshRequest | None = None,
    user_id: UUID = Depends(get_user_id),
) -> JSONResponse:
    """Refresh now (or, with ``retry``, Retry) of a copy the caller can
    write."""
    pool = await access.get_pool()
    code, content = await refresh_copy(
        pool,
        user_id=user_id,
        layer_id=layer_id,
        retry=bool(body and body.retry),
        now=datetime.now(timezone.utc),
    )
    return JSONResponse(status_code=code, content=content)


@router.post(
    "/connections/{connection_id}/refresh",
    summary="Refresh all copies of a connection now",
    status_code=status.HTTP_202_ACCEPTED,
    responses={404: {"description": "Connection not readable by the caller"}},
)
async def refresh_connection_route(
    connection_id: UUID,
    user_id: UUID = Depends(get_user_id),
) -> JSONResponse:
    """Refresh all now: the copies the caller can write; how many started,
    were queued and were skipped."""
    pool = await access.get_pool()
    counts = await refresh_connection(
        pool,
        user_id=user_id,
        connection_id=connection_id,
        now=datetime.now(timezone.utc),
        capacity=dispatcher.REFRESH_CAPACITY,
    )
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=counts)
