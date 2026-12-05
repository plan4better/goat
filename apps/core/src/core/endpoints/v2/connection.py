"""Saved connections: create, read, list, rename, fix the address, share,
trash, pins, recent use and the status a browser reports (connections spec
sections 6 to 8, D18).

Every route asks `crud_connection.get_readable` for the rank it needs (D13):
read to open, pin, mark used, count usage and report a status; write to
rename, change the address, sign-in or delivery and list what its layers show
of the service; share to share it, list or remove its grants and set "Can be
shown in published projects"; delete (the space owner or admin) to move it to
the trash. "Apply to all" needs read on the connection and changes only the
copies the caller may write. The Keep updated tab and the refresh log need
read and show only the copies, and their runs, the caller can read. The
sign-in never comes back, and nothing here logs a request body.

A service of an OGC services entry (spec 7.2) has its entry's access. Reading
it answers its entry; what belongs to the entry (sharing, renaming,
publishing, the trash, the sign-in and the address) answers 409 with
`{"code": "entry_only" | "entry_sign_in", "entry_id"}` on the service, so the
web can send the person to the entry. Its status report, usage and layers
stay its own.
"""

import math
import time
from collections import deque
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, status
from pydantic import UUID4

from core.core.authz import Action
from core.crud import crud_keep_updated
from core.crud.crud_connection import connection as crud_connection
from core.crud.crud_connection import refuse_on_service
from core.db.models.connection import Connection
from core.db.session import AsyncSession, session_manager
from core.deps.auth import auth_z
from core.endpoints.deps import get_db, get_user_id
from core.schemas.connection import (
    NO_CONTROL_CHARACTERS_PATTERN,
    URL_MAX_LENGTH,
    ConnectionApply,
    ConnectionApplyResult,
    ConnectionCreate,
    ConnectionGrantsResponse,
    ConnectionKind,
    ConnectionLayerResource,
    ConnectionList,
    ConnectionPin,
    ConnectionRead,
    ConnectionShareCreate,
    ConnectionStatusReport,
    ConnectionUpdate,
    ConnectionUsage,
    GranteeType,
)
from core.schemas.keep_updated import (
    KeptUpdatedRead,
    RefreshBatch,
    ScheduleApplyIn,
    ScheduleApplyResult,
)

router = APIRouter()

_ID = Path(..., description="The connection's ID")
#: The 422 of a default schedule sent for a service of an OGC services entry.
CHILD_DEFAULT_SCHEDULE = (
    "The default schedule belongs to the OGC services entry this service is part "
    "of: set it on the entry."
)

# Status reports per user and connection, per pod, in a sliding window, as
# geoapi counts its inspect requests: any reader of a shared browser delivered
# connection may report, and the limit keeps one from rewriting the status
# everyone sees in a loop.
STATUS_REPORTS_PER_MINUTE = 20
_WINDOW_SECONDS = 60.0
_MAX_TRACKED = 10_000

# (user id, connection id) -> the times of their reports in the window.
# Insertion order doubles as eviction order; an entry moves to the end on use.
_reports: dict[tuple[UUID, UUID], deque[float]] = {}


def _clock() -> float:
    return time.monotonic()


def _take_report_slot(user_id: UUID, connection_id: UUID) -> None:
    """Counts a status report; 429 with ``Retry-After`` when the user made
    ``STATUS_REPORTS_PER_MINUTE`` of them on the connection in the window."""
    now = _clock()
    key = (user_id, connection_id)
    calls = _reports.pop(key, None)
    if calls is None:
        calls = deque()
        if len(_reports) >= _MAX_TRACKED:
            _reports.pop(next(iter(_reports)))
    _reports[key] = calls
    while calls and now - calls[0] >= _WINDOW_SECONDS:
        calls.popleft()
    if len(calls) >= STATUS_REPORTS_PER_MINUTE:
        wait = max(1, math.ceil(calls[0] + _WINDOW_SECONDS - now))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many status reports, try again shortly",
            headers={"Retry-After": str(wait)},
        )
    calls.append(now)


@router.post(
    "",
    summary="Create a connection",
    response_model=ConnectionRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(auth_z)],
)
async def create_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_in: ConnectionCreate = Body(...),
) -> ConnectionRead:
    """Save a connection in a space the caller may write, in that space's
    `home` folder. A sign-in is encrypted before the row is written and makes
    the connection server delivered."""
    row = await crud_connection.create(
        async_session, user_id=user_id, obj_in=connection_in
    )
    assert row.id is not None
    return await crud_connection.read(async_session, row.id, user_id)


@router.get(
    "",
    summary="List the connections the caller can use",
    response_model=ConnectionList,
    dependencies=[Depends(auth_z)],
)
async def list_connections(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    scope: Literal["all", "mine", "shared"] = Query(
        "all",
        description="mine: in the caller's own spaces; shared: reached only "
        "through a share",
    ),
    search: str | None = Query(
        None,
        max_length=255,
        pattern=NO_CONTROL_CHARACTERS_PATTERN,
        description="Part of the name, type or address",
    ),
    url: str | None = Query(
        None,
        max_length=URL_MAX_LENGTH,
        description="Only connections whose normalised address equals this "
        "one's, key parameters left out on both sides: send it without its key",
    ),
    kind: ConnectionKind | None = Query(None),
) -> ConnectionList:
    rows = await crud_connection.list_for_user(
        async_session,
        user_id=user_id,
        scope=scope,
        search=search,
        url=url,
        kind=kind,
    )
    items = await crud_connection.to_reads(async_session, rows)
    failing = sum(1 for item in items if item.status in ("failed", "needs_sign_in"))
    return ConnectionList(items=items, failing=failing)


@router.get(
    "/{connection_id}",
    summary="Read a connection",
    response_model=ConnectionRead,
    dependencies=[Depends(auth_z)],
)
async def read_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> ConnectionRead:
    await crud_connection.get_readable(async_session, connection_id, user_id, "read")
    return await crud_connection.read(async_session, connection_id, user_id)


@router.patch(
    "/{connection_id}",
    summary="Rename a connection or allow it in published projects",
    response_model=ConnectionRead,
    dependencies=[Depends(auth_z)],
)
async def update_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    connection_in: ConnectionUpdate = Body(...),
) -> ConnectionRead:
    """The name and the default schedule need write, `allow_public` needs
    share. The address and the sign-in change only through apply; keys for
    them here are ignored. A `default_schedule` of null gives back the
    connector's default."""
    changes = {
        field: value
        for field, value in connection_in.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if "default_schedule" in connection_in.model_fields_set:
        default = connection_in.default_schedule
        changes["default_schedule"] = default.model_dump() if default else None
    needed: list[Action] = []
    if "name" in changes or "default_schedule" in changes:
        needed.append("write")
    if "allow_public" in changes:
        needed.append("share")
    row = None
    for action in needed or ["read"]:
        row = await crud_connection.get_readable(
            async_session, connection_id, user_id, action
        )
    assert row is not None
    if "default_schedule" in changes and row.parent_id is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=CHILD_DEFAULT_SCHEDULE,
        )
    if changes:
        refuse_on_service(row)
        await crud_connection.update(async_session, row, changes)
    return await crud_connection.read(async_session, connection_id, user_id)


@router.post(
    "/{connection_id}/apply",
    summary="Change a connection's address, sign-in or delivery",
    response_model=ConnectionApplyResult,
    dependencies=[Depends(auth_z)],
)
async def apply_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    connection_in: ConnectionApply = Body(...),
) -> ConnectionApplyResult:
    """Needs write. Fixing an address (D18): the connection and every layer
    drawn from it change in one transaction. A browser delivered connection
    takes every live layer's new template (from `GET .../layers` and the
    resolve route); a server delivered one takes none. A secret left out
    keeps the stored sign-in, but not for a new host. `allow_public` stays
    with PATCH. On a service of an OGC services entry, 409 `entry_sign_in`
    with the entry's id: one sign-in serves the whole server; saving it on
    the entry un-pauses the paused copies of all its services."""
    await crud_connection.get_readable(async_session, connection_id, user_id, "write")
    outcome = await crud_connection.apply(connection_id, connection_in)
    return ConnectionApplyResult(
        connection=await crud_connection.read(async_session, connection_id, user_id),
        updated=outcome.updated,
        no_longer_offered=outcome.no_longer_offered,
    )


async def _readable_entry(
    async_session: AsyncSession, connection_id: UUID, user_id: UUID
) -> Connection:
    """The entry whose copies the connection's Keep updated covers: the
    connection, or the OGC services entry it is a service of. 404 unless the
    caller can read it."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "read"
    )
    if row.parent_id is None:
        return row
    return await crud_connection.get_readable(
        async_session, row.parent_id, user_id, "read"
    )


@router.get(
    "/{connection_id}/kept-updated",
    summary="The copies of a connection that are kept updated",
    response_model=KeptUpdatedRead,
    dependencies=[Depends(auth_z)],
)
async def read_kept_updated(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> KeptUpdatedRead:
    """The Keep updated tab: needs read. Every copy of the entry (for an OGC
    services child, the parent's) the caller can read, with `can_write` for
    the ones whose schedule they may change; the banner and the tab's count
    over those rows; the entry's default schedule and its connector's."""
    entry = await _readable_entry(async_session, connection_id, user_id)
    assert entry.id is not None
    return await crud_keep_updated.kept_updated(
        async_session, entry.id, entry.kind, entry.default_schedule, user_id
    )


@router.get(
    "/{connection_id}/refreshes",
    summary="The last refreshes of a connection's copies",
    response_model=list[RefreshBatch],
    dependencies=[Depends(auth_z)],
)
async def list_refreshes(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    limit: int = Query(20, ge=1, le=100, description="How many batches"),
) -> list[RefreshBatch]:
    """The Last refreshes log: needs read. The entry's newest batches (for an
    OGC services child, the parent's), newest first, each with its runs of
    layers the caller can read; a batch of only other runs is left out."""
    entry = await _readable_entry(async_session, connection_id, user_id)
    assert entry.id is not None
    return await crud_keep_updated.refreshes(
        async_session, entry.id, user_id, limit=limit
    )


@router.post(
    "/{connection_id}/schedule/apply",
    summary="Give a connection's default schedule to all its copies",
    response_model=ScheduleApplyResult,
    dependencies=[Depends(auth_z)],
)
async def apply_connection_schedule(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    apply_in: ScheduleApplyIn = Body(...),
) -> ScheduleApplyResult:
    """The "Apply to all" of the Keep updated tab: needs read on the
    connection, and acts on each copy
    of its entry (for an OGC services child, the parent's) the caller may
    write. The default is the entry's `default_schedule`, else its
    connector's, in the zone `tz` (None: the deployment's). Copies with edits
    since their last good read are left out unless `confirm_replace_edits`,
    since the schedule turning on would replace them."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "read"
    )
    entry = row
    if row.parent_id is not None:
        entry = await crud_connection.get_readable(
            async_session, row.parent_id, user_id, "read"
        )
    assert entry.id is not None
    default = crud_keep_updated.entry_default(
        entry.id, entry.kind, entry.default_schedule
    )
    schedule = default.schedule(apply_in.tz)

    applied = skipped = with_edits = 0
    async with session_manager.transaction() as conn:
        copies = await crud_keep_updated.copies_of_entry(
            conn, entry.id, user_id=user_id, lock=True
        )
        now = await crud_keep_updated.database_now(conn)
        for copy in copies:
            if not copy.can_write:
                skipped += 1
            elif (
                crud_keep_updated.asks_before(copy, schedule)
                and not apply_in.confirm_replace_edits
            ):
                with_edits += 1
            else:
                await crud_keep_updated.set_schedule(conn, copy, schedule, now=now)
                applied += 1
    return ScheduleApplyResult(applied=applied, skipped=skipped, with_edits=with_edits)


@router.get(
    "/{connection_id}/layers",
    summary="What each layer of a connection shows of its service",
    response_model=list[ConnectionLayerResource],
    dependencies=[Depends(auth_z)],
)
async def list_connection_layers(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> list[ConnectionLayerResource]:
    """Needs write: the editors' input for fixing the address of a browser
    delivered connection. Every live layer drawn from it (from its services,
    for an OGC services entry), also layers the caller cannot read, with
    the service resource only: no layer name, address or data."""
    await crud_connection.get_readable(async_session, connection_id, user_id, "write")
    return await crud_connection.layer_resources(async_session, connection_id)


@router.delete(
    "/{connection_id}",
    summary="Move a connection to the trash",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth_z)],
)
async def delete_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> None:
    """Only the space's owner or admin; its layers show "Source missing"
    until it is restored. An OGC services entry takes its services with it."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "delete"
    )
    refuse_on_service(row)
    await crud_connection.soft_delete(async_session, connection_id)


@router.get(
    "/{connection_id}/usage",
    summary="How many layers and projects use a connection",
    response_model=ConnectionUsage,
    dependencies=[Depends(auth_z)],
)
async def connection_usage(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> ConnectionUsage:
    await crud_connection.get_readable(async_session, connection_id, user_id, "read")
    return await crud_connection.usage(async_session, connection_id)


@router.put(
    "/{connection_id}/pin",
    summary="Pin or unpin a connection for the caller",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth_z)],
)
async def pin_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    pin: ConnectionPin = Body(...),
) -> None:
    await crud_connection.get_readable(async_session, connection_id, user_id, "read")
    await crud_connection.set_pinned(async_session, connection_id, user_id, pin.pinned)


@router.post(
    "/{connection_id}/used",
    summary="Note that the caller used a connection",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth_z)],
)
async def mark_connection_used(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> None:
    """Opened its view or added layers from it: the rail's Recent."""
    await crud_connection.get_readable(async_session, connection_id, user_id, "read")
    await crud_connection.touch_used(async_session, connection_id, user_id)


@router.post(
    "/{connection_id}/status",
    summary="Report whether a browser delivered service answered",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth_z)],
)
async def report_connection_status(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    report: ConnectionStatusReport = Body(...),
) -> None:
    """Only the browser knows whether a service it requests itself answers.
    A server delivered connection's status is the gateway's to set (409).
    A service of an OGC services entry is delivered as its entry is. Each
    user's reports on a connection are limited (429)."""
    await crud_connection.get_readable(async_session, connection_id, user_id, "read")
    entry = await crud_connection.entry_of(async_session, connection_id)
    if entry.delivery != "browser":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a connection the browser loads directly takes a "
            "status report",
        )
    _take_report_slot(user_id, connection_id)
    await crud_connection.set_status(async_session, connection_id, report)


@router.post(
    "/{connection_id}/share",
    summary="Share a connection with a person, a team or the organization",
    response_model=ConnectionGrantsResponse,
    dependencies=[Depends(auth_z)],
)
async def share_connection(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    payload: ConnectionShareCreate = Body(...),
) -> ConnectionGrantsResponse:
    """Give a grantee viewer or editor; a second grant for the same grantee
    replaces its role. Needs share (editor). The grantee must be in the
    caller's organization (403). Answers with every grant."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "share"
    )
    refuse_on_service(row)
    await crud_connection.set_grant(
        async_session, connection_id, granted_by=user_id, obj_in=payload
    )
    return await crud_connection.grants(async_session, connection_id)


@router.get(
    "/{connection_id}/share",
    summary="List who a connection is shared with",
    response_model=ConnectionGrantsResponse,
    dependencies=[Depends(auth_z)],
)
async def list_connection_grants(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
) -> ConnectionGrantsResponse:
    """Needs share, as the bundle and template grant lists do. Every reader
    still sees who a connection is shared with in `ConnectionRead.shared_with`,
    as for every item; this is the list the share dialog edits."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "share"
    )
    refuse_on_service(row)
    return await crud_connection.grants(async_session, connection_id)


@router.delete(
    "/{connection_id}/share/{grantee_type}/{grantee_id}",
    summary="Remove a grant from a connection",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth_z)],
)
async def delete_connection_grant(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    connection_id: UUID = _ID,
    grantee_type: GranteeType = Path(..., description="user, team or organization"),
    grantee_id: UUID = Path(..., description="The grantee's ID"),
) -> None:
    """Needs share; 404 when the grantee has no grant on the connection."""
    row = await crud_connection.get_readable(
        async_session, connection_id, user_id, "share"
    )
    refuse_on_service(row)
    await crud_connection.delete_grant(
        async_session, connection_id, grantee_type, grantee_id
    )
