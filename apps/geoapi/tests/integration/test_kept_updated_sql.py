"""The lookup behind the read-only rule for kept-updated copies (P7) against a
real Postgres: which layers count as kept updated, and which connection the
409 names.

Runs in the ``goat_unittest`` database only, in a scratch schema holding the
columns of core's ``connection`` and ``connection_layer`` the lookup reads
(``customer`` does not exist there), created inside the test's transaction
and gone with its rollback.

Requires Postgres (local compose stack) with the repository's ``.env`` in the
environment. Run with:
``uv run pytest apps/geoapi/tests/integration/test_kept_updated_sql.py -m integration``
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator

import asyncpg
import pytest
import pytest_asyncio

from geoapi.config import settings
from geoapi.services import kept_updated
from geoapi.services.layer_service import LayerService

pytestmark = pytest.mark.integration

DATABASE = "goat_unittest"
SCRATCH = f"geoapi_kept_updated_{os.getpid()}"

ENTRY = uuid.UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")
CHILD = uuid.UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a02")
PLAIN = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f1")
OFF = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f2")
DAILY = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f3")
WFS_CHILD = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f4")
PURGED = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f5")

_DDL = f"""
CREATE SCHEMA {SCRATCH};
CREATE TABLE {SCRATCH}.layer (id uuid PRIMARY KEY);
CREATE TABLE {SCRATCH}.connection (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    parent_id uuid REFERENCES {SCRATCH}.connection (id)
);
CREATE TABLE {SCRATCH}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCRATCH}.layer (id),
    connection_id uuid REFERENCES {SCRATCH}.connection (id),
    schedule_freq text NOT NULL DEFAULT 'off'
);
"""


class _SingleConnectionPool:
    """One transaction-bound connection behind the pool API LayerService
    uses, so every statement stays inside the rollback."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    def acquire(self) -> "_SingleConnectionPool":
        return self

    async def __aenter__(self) -> asyncpg.Connection:
        return self._conn

    async def __aexit__(self, *exc_info: object) -> None:
        return None


@pytest_asyncio.fixture()
async def conn() -> AsyncGenerator[asyncpg.Connection, None]:
    try:
        connection = await asyncpg.connect(
            host=settings.POSTGRES_SERVER,
            port=settings.POSTGRES_PORT,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            database=DATABASE,
            timeout=5,
        )
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres not reachable: {exc}")
    transaction = connection.transaction()
    await transaction.start()
    try:
        await connection.execute(_DDL)
        yield connection
    finally:
        await transaction.rollback()
        await connection.close()


@pytest_asyncio.fixture()
async def world(
    conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> asyncpg.Connection:
    """A WFS connection entry with one child (a feature type), and a copy of
    each kind: Off, daily from the entry, weekly from the child, and daily
    with its connection purged; plus a layer that is no copy."""
    service = LayerService()
    service._pool = _SingleConnectionPool(conn)  # type: ignore[assignment]
    monkeypatch.setattr(kept_updated, "layer_service", service)
    monkeypatch.setattr(kept_updated, "SCHEMA", SCRATCH)

    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection (id, name) VALUES ($1, 'Geodaten Stadt')",
        ENTRY,
    )
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection (id, name, parent_id) "
        "VALUES ($1, 'Baeume', $2)",
        CHILD,
        ENTRY,
    )
    for layer in (PLAIN, OFF, DAILY, WFS_CHILD, PURGED):
        await conn.execute(f"INSERT INTO {SCRATCH}.layer (id) VALUES ($1)", layer)
    for layer, connection, freq in (
        (OFF, ENTRY, "off"),
        (DAILY, ENTRY, "daily"),
        (WFS_CHILD, CHILD, "weekly"),
        (PURGED, None, "daily"),
    ):
        await conn.execute(
            f"INSERT INTO {SCRATCH}.connection_layer "
            "(layer_id, connection_id, schedule_freq) VALUES ($1, $2, $3)",
            layer,
            connection,
            freq,
        )
    return conn


async def test_a_layer_that_is_no_copy_is_not_kept_updated(world) -> None:
    assert await kept_updated.kept_updated_by(PLAIN.hex) is None


async def test_a_copy_whose_schedule_is_off_is_not_kept_updated(world) -> None:
    assert await kept_updated.kept_updated_by(OFF.hex) is None


async def test_a_scheduled_copy_names_its_connection(world) -> None:
    assert await kept_updated.kept_updated_by(DAILY.hex) == (
        str(ENTRY),
        "Geodaten Stadt",
    )


async def test_a_wfs_childs_copy_names_the_parent_entry(world) -> None:
    """A feature type's copy hangs on the child connection; the user knows
    the entry, so the 409 names the parent."""
    assert await kept_updated.kept_updated_by(str(WFS_CHILD)) == (
        str(ENTRY),
        "Geodaten Stadt",
    )


async def test_a_scheduled_copy_of_a_purged_connection_is_still_kept_updated(
    world,
) -> None:
    assert await kept_updated.kept_updated_by(PURGED.hex) == (None, None)


async def test_the_refusal_carries_the_shared_409_body(world) -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await kept_updated.refuse_if_kept_updated(WFS_CHILD.hex)
    assert exc.value.status_code == 409
    assert exc.value.detail == {
        "code": "kept_updated",
        "connection_id": str(ENTRY),
        "connection_name": "Geodaten Stadt",
    }
    await kept_updated.refuse_if_kept_updated(OFF.hex)
