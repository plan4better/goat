"""Copies kept updated from a connection are read-only in the data API (P7).

A layer copied from a connection whose schedule is not Off is rewritten by
its next refresh, so an edit made here would be lost without a word: every
write route refuses it with a 409 naming the connection, through
``get_write_authorized_metadata``. The body is the one processes answers for
Update dataset on such a copy (``processes.routers.refresh``), and the web
matches on it, so the two must not drift. A copy whose schedule is Off stays
editable.
"""

from __future__ import annotations

from fastapi import HTTPException

from geoapi.services.layer_service import layer_service

#: Core's schema; tests point it at a scratch schema.
SCHEMA = "customer"

#: ``detail.code`` of the 409, shared with processes.
KEPT_UPDATED = "kept_updated"


async def kept_updated_by(layer_id: str) -> tuple[str | None, str | None] | None:
    """The connection entry (id, name) a layer is kept updated from, or None
    for a layer that is no copy or whose schedule is Off.

    A WFS feature type's copy hangs on a child connection; the entry it names
    is the parent, the connection the user saved. A copy whose connection was
    purged keeps its schedule and answers ``(None, None)``. One indexed
    lookup; refuses nothing while the app has no pool yet.

    The predicate is the raw column on purpose, in step with processes'
    Update dataset refusal and the dispatcher's claims: a broken stored
    schedule (never writable through an API) still refuses edits.
    """
    if not layer_service._pool:
        return None
    row = await layer_service.fetchrow(
        "SELECT e.id AS connection_id, e.name AS connection_name "
        f'FROM "{SCHEMA}".connection_layer cl '
        f'LEFT JOIN "{SCHEMA}".connection c ON c.id = cl.connection_id '
        f'LEFT JOIN "{SCHEMA}".connection e ON e.id = COALESCE(c.parent_id, c.id) '
        "WHERE cl.layer_id = $1::uuid AND cl.schedule_freq <> 'off'",
        layer_id,
    )
    if row is None:
        return None
    entry = row["connection_id"]
    return (str(entry) if entry is not None else None, row["connection_name"])


async def refuse_if_kept_updated(layer_id: str) -> None:
    """409 ``{"code": "kept_updated", "connection_id", "connection_name"}``
    for a copy kept updated from a connection."""
    entry = await kept_updated_by(layer_id)
    if entry is None:
        return
    connection_id, connection_name = entry
    raise HTTPException(
        status_code=409,
        detail={
            "code": KEPT_UPDATED,
            "connection_id": connection_id,
            "connection_name": connection_name,
        },
    )
