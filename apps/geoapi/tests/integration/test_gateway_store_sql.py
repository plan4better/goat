"""The connections gateway's store against a real Postgres: what it reads of
``connection`` and ``connection_layer``, and what it writes back (status,
layer state, the stored service description) without moving ``updated_at``.

Runs in the ``goat_unittest`` database only, in a scratch schema holding the
columns of core's tables the store reads (``customer`` does not exist
there). The schema is created inside each test's transaction and goes with
its rollback, so nothing is left behind.

Requires Postgres (local compose stack) with the repository's ``.env`` in the
environment. Run with:
``uv run pytest apps/geoapi/tests/integration/test_gateway_store_sql.py -m integration``
"""

from __future__ import annotations

import base64
import logging
import os
import uuid
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from goatlib.connections.fetch import TILE_LIMITS, UpstreamClient, UpstreamError
from goatlib.connections.inspect import Described, inspect_step
from goatlib.connections.model import (
    NO_LONGER_OFFERED_BY_THE_SERVER,
    FetchedDocument,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.resources import WmsResource
from goatlib.secrets import SecretBox

from geoapi.config import settings
from geoapi.services.connection_store import (
    FAILURES_TO_FAIL,
    REACHED_WRITE_INTERVAL_SECONDS,
    ConnectionRecord,
    ConnectionStore,
)
from geoapi.services.description_cache import DescriptionCache, fetch_description
from geoapi.services.layer_service import LayerService

pytestmark = pytest.mark.integration

DATABASE = "goat_unittest"
SCRATCH = f"geoapi_gateway_store_{os.getpid()}"
BOX = SecretBox([Fernet.generate_key().decode()])
ADDRESS = "https://geo.example.org/geobasis/wms"

_DDL = f"""
CREATE SCHEMA {SCRATCH};
CREATE TABLE {SCRATCH}."user" (id uuid PRIMARY KEY, organization_id uuid);
CREATE TABLE {SCRATCH}.team (id uuid PRIMARY KEY, organization_id uuid);
CREATE TABLE {SCRATCH}.space (
    id uuid PRIMARY KEY, kind text NOT NULL, user_id uuid, team_id uuid,
    organization_id uuid
);
CREATE TABLE {SCRATCH}.layer (
    id uuid PRIMARY KEY, deleted_at timestamptz, user_id uuid
);
CREATE TABLE {SCRATCH}.connection (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    description text,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    delivery text NOT NULL,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    secret_hint jsonb,
    allow_public boolean NOT NULL DEFAULT false,
    restricted boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'unknown',
    status_detail text,
    checked_at timestamptz,
    failing_since timestamptz,
    gallery_id text,
    user_id uuid,
    space_id uuid REFERENCES {SCRATCH}.space (id),
    folder_id uuid,
    updated_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    service_description jsonb,
    described_at timestamptz,
    parent_id uuid REFERENCES {SCRATCH}.connection (id),
    reached_at timestamptz
);
CREATE TABLE {SCRATCH}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCRATCH}.layer (id),
    connection_id uuid REFERENCES {SCRATCH}.connection (id),
    resource jsonb NOT NULL,
    legend_urls text[],
    styles jsonb,
    state text NOT NULL DEFAULT 'ok',
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- A stand-in for core's rule: readers of connections are signed in.
CREATE FUNCTION {SCRATCH}.can(
    resource_type_input text, resource_id_input uuid, user_id_input uuid,
    action text
) RETURNS boolean LANGUAGE sql AS $$
    SELECT resource_type_input = 'connection' AND user_id_input IS NOT NULL
        AND action = 'read'
        AND EXISTS (SELECT 1 FROM {SCRATCH}.connection WHERE id = resource_id_input)
$$;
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


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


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


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def store(conn: asyncpg.Connection, clock: Clock) -> ConnectionStore:
    service = LayerService()
    service._pool = _SingleConnectionPool(conn)  # type: ignore[assignment]
    return ConnectionStore(service, schema=SCRATCH, secret_box=lambda: BOX, clock=clock)


async def _space(
    conn: asyncpg.Connection,
    *,
    team_org: uuid.UUID | None = None,
    user_org: uuid.UUID | None = None,
) -> uuid.UUID:
    team_id = user_id = None
    if team_org is not None:
        team_id = uuid.uuid4()
        await conn.execute(
            f"INSERT INTO {SCRATCH}.team (id, organization_id) VALUES ($1, $2)",
            team_id,
            team_org,
        )
    if user_org is not None:
        user_id = uuid.uuid4()
        await conn.execute(
            f'INSERT INTO {SCRATCH}."user" (id, organization_id) VALUES ($1, $2)',
            user_id,
            user_org,
        )
    space_id = uuid.uuid4()
    await conn.execute(
        f"INSERT INTO {SCRATCH}.space (id, kind, user_id, team_id) "
        "VALUES ($1, $2, $3, $4)",
        space_id,
        "team" if team_id else "personal",
        user_id,
        team_id,
    )
    return space_id


async def _connection(
    conn: asyncpg.Connection,
    *,
    space_id: uuid.UUID | None = None,
    url: str = ADDRESS,
    kind: str = "wms",
    delivery: str = "server",
    auth_kind: str = "none",
    secret: dict[str, str] | None = None,
    config: str = "{}",
    status: str = "unknown",
    updated_at: str | None = None,
    deleted: bool = False,
    parent_id: uuid.UUID | None = None,
    allow_public: bool = False,
) -> uuid.UUID:
    connection_id = uuid.uuid4()
    await conn.execute(
        f"""
        INSERT INTO {SCRATCH}.connection
            (id, name, kind, url, config, delivery, auth_kind, secret_encrypted,
             status, space_id, updated_at, deleted_at, parent_id, allow_public)
        VALUES ($1, 'Test', $2, $3, $4::jsonb, $5, $6, $7, $8, $9,
                COALESCE($10::text::timestamptz, now()),
                CASE WHEN $11 THEN now() END, $12, $13)
        """,
        connection_id,
        kind,
        url,
        config,
        delivery,
        auth_kind,
        BOX.encrypt(secret) if secret is not None else None,
        status,
        space_id,
        updated_at,
        deleted,
        parent_id,
        allow_public,
    )
    return connection_id


async def _layer(
    conn: asyncpg.Connection,
    connection_id: uuid.UUID | None,
    *,
    resource: str = '{"layers": ["nw_dop_rgb"]}',
    state: str = "ok",
    deleted: bool = False,
    owner: uuid.UUID | None = None,
) -> uuid.UUID:
    layer_id = uuid.uuid4()
    await conn.execute(
        f"INSERT INTO {SCRATCH}.layer (id, deleted_at, user_id) "
        "VALUES ($1, CASE WHEN $2 THEN now() END, $3)",
        layer_id,
        deleted,
        owner,
    )
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection_layer "
        "(layer_id, connection_id, resource, state, updated_at) "
        "VALUES ($1, $2, $3::jsonb, $4, '2026-01-01T00:00:00Z')",
        layer_id,
        connection_id,
        resource,
        state,
    )
    return layer_id


async def _row(conn: asyncpg.Connection, connection_id: uuid.UUID) -> Any:
    return await conn.fetchrow(
        f"SELECT *, updated_at::text AS updated_text, "
        "service_description::text AS description_text "
        f"FROM {SCRATCH}.connection WHERE id = $1",
        connection_id,
    )


# --- reads -----------------------------------------------------------------


async def test_store_reads_org_of_team_space(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    team_org, user_org = uuid.uuid4(), uuid.uuid4()
    team_connection = await _connection(
        conn,
        space_id=await _space(conn, team_org=team_org),
        updated_at="2026-03-04T05:06:07.891234Z",
        status="ok",
        config='{"version": "1.3.0"}',
    )
    record = await store.connection(team_connection)
    assert record is not None
    assert record.organization_id == team_org
    assert record.id == team_connection
    assert (record.kind, record.url, record.delivery) == ("wms", ADDRESS, "server")
    assert (record.status, record.allow_public, record.deleted) == ("ok", False, False)
    assert record.config == {"version": "1.3.0"}
    # updated_at in epoch milliseconds, rounded down.
    assert record.version == 1772600767891
    assert record.auth.kind == "none"

    personal = await _connection(conn, space_id=await _space(conn, user_org=user_org))
    record = await store.connection(personal)
    assert record is not None
    assert record.organization_id == user_org

    gallery = await _connection(conn)
    record = await store.connection(gallery)
    assert record is not None
    assert record.organization_id is None

    deleted = await _connection(conn, deleted=True)
    record = await store.connection(deleted)
    assert record is not None and record.deleted
    assert await store.connection(uuid.uuid4()) is None


async def test_store_decrypts_secret(
    conn: asyncpg.Connection,
    store: ConnectionStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    basic = await _connection(
        conn,
        auth_kind="basic",
        secret={"username": "reader", "password": "pw-s3cr3t"},
    )
    record = await store.connection(basic)
    assert record is not None
    assert record.auth.kind == "basic"
    assert record.auth.host == "geo.example.org"
    assert (record.auth.username, record.auth.password) == ("reader", "pw-s3cr3t")
    # The password, and the header value a basic sign-in is sent as.
    assert record.auth.secrets() == [
        "pw-s3cr3t",
        base64.b64encode(b"reader:pw-s3cr3t").decode(),
    ]
    assert "pw-s3cr3t" not in repr(record)

    header_key = await _connection(
        conn,
        url="https://{s}.tile.example.org/{z}/{x}/{y}.png",
        kind="xyz",
        auth_kind="api_key",
        secret={"key": "K1-secret"},
        config='{"api_key_in": "header", "api_key_name": "X-Key"}',
    )
    record = await store.connection(header_key)
    assert record is not None
    assert record.auth.kind == "api_key"
    assert record.auth.host == "a.tile.example.org"
    assert (record.auth.key, record.auth.key_in, record.auth.key_name) == (
        "K1-secret",
        "header",
        "X-Key",
    )

    query_key = await _connection(
        conn, auth_kind="api_key", secret={"key": "K2-secret"}
    )
    record = await store.connection(query_key)
    assert record is not None
    assert (record.auth.key_in, record.auth.key_name) == ("query", "apikey")

    # A token the configured keys cannot open signs nothing.
    foreign = SecretBox([Fernet.generate_key().decode()]).encrypt(
        {"username": "reader", "password": "pw-other"}
    )
    unreadable = await _connection(conn, auth_kind="basic")
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET secret_encrypted = $2 WHERE id = $1",
        unreadable,
        foreign,
    )
    with caplog.at_level(logging.WARNING):
        record = await store.connection(unreadable)
    assert record is not None
    assert record.auth.kind == "none"
    assert record.auth.secrets() == []
    assert str(unreadable) in caplog.text
    assert foreign not in caplog.text


async def test_store_layer_reads_connection_layer_resource(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    connection_id = await _connection(conn, status="ok")
    layer_id = await _layer(
        conn,
        connection_id,
        resource='{"layers": ["nw_dop_rgb"], "styles": ["night"]}',
        state="no_longer_offered",
    )
    layer = await store.layer(layer_id.hex)
    assert layer is not None
    assert layer.layer_id == str(layer_id)
    assert layer.resource == WmsResource(layers=["nw_dop_rgb"], styles=["night"])
    assert layer.state == "no_longer_offered"
    assert layer.deleted is False
    assert layer.connection.id == connection_id
    assert layer.connection.url == ADDRESS
    assert (layer.owner_id, layer.owner_organization_id) == (None, None)

    # The owner and their organization, whom the layer's traffic is charged
    # to: not the connection's organization.
    owner_org = uuid.uuid4()
    owner = uuid.uuid4()
    await conn.execute(
        f'INSERT INTO {SCRATCH}."user" (id, organization_id) VALUES ($1, $2)',
        owner,
        owner_org,
    )
    owned = await store.layer(str(await _layer(conn, connection_id, owner=owner)))
    assert owned is not None
    assert (owned.owner_id, owned.owner_organization_id) == (owner, owner_org)
    assert owned.connection.organization_id is None

    deleted = await _layer(conn, connection_id, deleted=True)
    found = await store.layer(str(deleted))
    assert found is not None and found.deleted

    # A layer whose connection is gone (purged) draws nothing.
    assert await store.layer(str(await _layer(conn, None))) is None
    # A resource that no longer validates draws nothing either.
    assert (
        await store.layer(str(await _layer(conn, connection_id, resource="{}"))) is None
    )
    assert await store.layer(str(uuid.uuid4())) is None
    assert await store.layer("not-a-layer-id") is None


async def test_fresh_bypasses_cache(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    connection_id = await _connection(conn)
    layer_id = await _layer(conn, connection_id)
    assert (await store.connection(connection_id)).url == ADDRESS  # type: ignore[union-attr]
    assert (await store.layer(str(layer_id))).connection.url == ADDRESS  # type: ignore[union-attr]

    moved = "https://geo.example.org/moved/wms"
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET url = $2 WHERE id = $1", connection_id, moved
    )
    assert (await store.connection(connection_id)).url == ADDRESS  # type: ignore[union-attr]
    assert (await store.connection(connection_id, fresh=True)).url == moved  # type: ignore[union-attr]
    # fresh refilled the cache.
    assert (await store.connection(connection_id)).url == moved  # type: ignore[union-attr]

    assert (await store.layer(str(layer_id))).connection.url == ADDRESS  # type: ignore[union-attr]
    assert (await store.layer(str(layer_id), fresh=True)).connection.url == moved  # type: ignore[union-attr]
    assert (await store.layer(str(layer_id))).connection.url == moved  # type: ignore[union-attr]

    # Entries live 60 s.
    again = "https://geo.example.org/again/wms"
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET url = $2 WHERE id = $1", connection_id, again
    )
    clock.t += 59
    assert (await store.connection(connection_id)).url == moved  # type: ignore[union-attr]
    clock.t += 2
    assert (await store.connection(connection_id)).url == again  # type: ignore[union-attr]


async def test_can_asks_the_one_rule(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    connection_id = await _connection(conn)
    user_id = uuid.uuid4()
    assert await store.can(connection_id, user_id, "read") is True
    assert await store.can(connection_id, user_id, "write") is False
    assert await store.can(connection_id, None, "read") is False


async def test_user_organization(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    org = uuid.uuid4()
    user_id = uuid.uuid4()
    await conn.execute(
        f'INSERT INTO {SCRATCH}."user" (id, organization_id) VALUES ($1, $2)',
        user_id,
        org,
    )
    assert await store.user_organization(user_id) == org
    assert await store.user_organization(uuid.uuid4()) is None


# --- status ----------------------------------------------------------------


SIGN_IN = {"username": "reader", "password": "pw-s3cr3t"}


async def test_refused_capabilities_set_needs_sign_in_once(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    connection_id = await _connection(
        conn, status="ok", auth_kind="basic", secret=SIGN_IN
    )
    before = (await _row(conn, connection_id))["updated_text"]
    await store.report(
        connection_id,
        outcome="upstream_error",
        upstream_status=401,
        capabilities=True,
    )
    row = await _row(conn, connection_id)
    assert row["status"] == "needs_sign_in"
    assert row["status_detail"] == "The server answers 401 Unauthorized"
    assert row["checked_at"] is not None
    assert row["updated_text"] == before

    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET checked_at = NULL WHERE id = $1",
        connection_id,
    )
    clock.t += 61
    await store.report(
        connection_id,
        outcome="upstream_error",
        upstream_status=403,
        capabilities=True,
    )
    row = await _row(conn, connection_id)
    assert row["status"] == "needs_sign_in"
    assert row["checked_at"] is None

    browser = await _connection(
        conn, delivery="browser", auth_kind="basic", secret=SIGN_IN
    )
    await store.report(
        browser, outcome="upstream_error", upstream_status=401, capabilities=True
    )
    assert (await _row(conn, browser))["status"] == "unknown"


async def test_refused_capabilities_of_an_unreadable_sign_in_need_it_again(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    """A sign-in the keys cannot open signs nothing, so the service refuses:
    the row's sign-in kind decides, not the empty one the gateway sends."""
    connection_id = await _connection(conn, status="ok", auth_kind="basic")
    record = await store.connection(connection_id)
    assert record is not None and record.auth.kind == "none"
    await store.report(
        connection_id,
        outcome="upstream_error",
        upstream_status=401,
        capabilities=True,
    )
    assert (await _row(conn, connection_id))["status"] == "needs_sign_in"


async def test_refused_capabilities_without_a_sign_in_count_as_failures(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    """There is no sign-in to ask for: the refusal is a failure like any
    other."""
    connection_id = await _connection(conn, status="ok")
    for _ in range(FAILURES_TO_FAIL - 1):
        await store.report(
            connection_id,
            outcome="upstream_error",
            upstream_status=401,
            capabilities=True,
        )
    assert (await _row(conn, connection_id))["status"] == "ok"
    await store.report(
        connection_id,
        outcome="upstream_error",
        upstream_status=401,
        capabilities=True,
    )
    row = await _row(conn, connection_id)
    assert (row["status"], row["status_detail"]) == (
        "failed",
        "The server answers 401 Unauthorized",
    )


@pytest.mark.parametrize("upstream_status", [401, 403])
async def test_refused_tiles_count_as_failures(
    conn: asyncpg.Connection, store: ConnectionStore, upstream_status: int
) -> None:
    """Many tile servers refuse a single tile or legend (a missing object in
    a bucket, a tile outside the pyramid): that never says the sign-in is
    wrong, only a run of them says the connection fails."""
    connection_id = await _connection(
        conn, status="ok", auth_kind="basic", secret=SIGN_IN
    )
    for _ in range(FAILURES_TO_FAIL - 1):
        await store.report(
            connection_id, outcome="upstream_error", upstream_status=upstream_status
        )
    assert (await _row(conn, connection_id))["status"] == "ok"
    await store.report(
        connection_id, outcome="upstream_error", upstream_status=upstream_status
    )
    assert (await _row(conn, connection_id))["status"] == "failed"


async def test_a_readable_service_clears_needs_sign_in(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    connection_id = await _connection(
        conn, status="needs_sign_in", auth_kind="basic", secret=SIGN_IN
    )
    await store.report(
        connection_id, outcome="ok", upstream_status=200, capabilities=True
    )
    row = await _row(conn, connection_id)
    assert (row["status"], row["status_detail"]) == ("ok", None)


async def test_report_failed_after_three_failures(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    connection_id = await _connection(conn, status="ok")
    for _ in range(2):
        await store.report(connection_id, outcome="upstream_error", upstream_status=404)
    assert (await _row(conn, connection_id))["status"] == "ok"
    await store.report(connection_id, outcome="upstream_error", upstream_status=404)
    row = await _row(conn, connection_id)
    assert row["status"] == "failed"
    assert row["status_detail"] == "The server answers 404 Not found"
    assert row["failing_since"] is not None

    # One write per connection per 60 s: the success waits for the window.
    await store.report(connection_id, outcome="ok", upstream_status=200)
    assert (await _row(conn, connection_id))["status"] == "failed"
    clock.t += 61
    await store.report(connection_id, outcome="ok", upstream_status=200)
    row = await _row(conn, connection_id)
    assert (row["status"], row["failing_since"], row["status_detail"]) == (
        "ok",
        None,
        None,
    )

    silent = await _connection(conn, status="ok")
    # A busy service is no failure, and a success between breaks the row.
    await store.report(silent, outcome="timeout", upstream_status=None)
    await store.report(silent, outcome="upstream_error", upstream_status=503)
    await store.report(silent, outcome="refused", upstream_status=None)
    await store.report(silent, outcome="ok", upstream_status=200)
    await store.report(silent, outcome="timeout", upstream_status=None)
    assert (await _row(conn, silent))["status"] == "ok"
    await store.report(silent, outcome="timeout", upstream_status=None)
    await store.report(silent, outcome="refused", upstream_status=None)
    row = await _row(conn, silent)
    assert (row["status"], row["status_detail"]) == (
        "failed",
        "The server does not answer",
    )


async def test_record_layer_state_once_and_never_over_source_missing(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    connection_id = await _connection(conn)
    layer_id = await _layer(conn, connection_id)

    async def state(layer: uuid.UUID) -> tuple[str, str]:
        row = await conn.fetchrow(
            f"SELECT state, updated_at::text AS updated FROM {SCRATCH}.connection_layer "
            "WHERE layer_id = $1",
            layer,
        )
        assert row is not None
        return row["state"], row["updated"]

    _, first_updated = await state(layer_id)
    await store.record_layer_state(str(layer_id), "no_longer_offered")
    got, updated = await state(layer_id)
    assert got == "no_longer_offered"
    assert updated != first_updated

    # A changed state is sent at once.
    await store.record_layer_state(str(layer_id), "ok")
    assert (await state(layer_id))[0] == "ok"

    # The same state again waits for the window.
    await conn.execute(
        f"UPDATE {SCRATCH}.connection_layer SET state = 'no_longer_offered' "
        "WHERE layer_id = $1",
        layer_id,
    )
    await store.record_layer_state(str(layer_id), "ok")
    assert (await state(layer_id))[0] == "no_longer_offered"
    clock.t += 61
    await store.record_layer_state(layer_id.hex, "ok")
    assert (await state(layer_id))[0] == "ok"

    missing = await _layer(conn, connection_id, state="source_missing")
    await store.record_layer_state(str(missing), "ok")
    assert (await state(missing))[0] == "source_missing"

    unlinked = await _layer(conn, None)
    await store.record_layer_state(str(unlinked), "no_longer_offered")
    assert (await state(unlinked))[0] == "ok"


async def test_the_gateway_leaves_a_service_no_longer_offered(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    """A service its server no longer offers may still answer at its old
    address; a good tile neither clears "No longer offered by the server"
    nor sets its layers back: only an apply on its entry does."""
    connection_id = await _connection(conn, status="failed")
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET status_detail = $2 WHERE id = $1",
        connection_id,
        NO_LONGER_OFFERED_BY_THE_SERVER,
    )
    layer_id = await _layer(conn, connection_id, state="no_longer_offered")

    await store.report(connection_id, outcome="ok", upstream_status=200)
    await store.record_layer_state(str(layer_id), "ok")

    row = await _row(conn, connection_id)
    assert (row["status"], row["status_detail"]) == (
        "failed",
        NO_LONGER_OFFERED_BY_THE_SERVER,
    )
    state = await conn.fetchval(
        f"SELECT state FROM {SCRATCH}.connection_layer WHERE layer_id = $1", layer_id
    )
    assert state == "no_longer_offered"


# --- stored description ----------------------------------------------------

_CAPS_ECHOING_SECRETS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Orthophotos</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/geobasis/wms?apikey=K1&amp;"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Orthophotos NRW</Title>
      <CRS>EPSG:3857</CRS>
      <Layer>
        <Name>nw_dop_rgb</Name>
        <Title>DOP colour</Title>
        <Abstract>Ask the operator, password pw-s3cr3t.</Abstract>
        <Style><Name>default</Name><Title>Default</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend.png?apikey=K1"/></LegendURL></Style>
      </Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""


def _described(caps: bytes) -> ServiceDescription:
    documents: dict[str, FetchedDocument] = {}
    while True:
        step = inspect_step(ADDRESS, kind="wms", documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            status = 404 if documents else 200
            documents[url] = FetchedDocument(
                url=url, status=status, body=caps if status == 200 else None
            )


async def test_stored_description_has_no_secret(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    connection_id = await _connection(
        conn,
        auth_kind="basic",
        secret={"username": "reader", "password": "pw-s3cr3t"},
    )
    record = await store.connection(connection_id)
    assert record is not None
    description = _described(_CAPS_ECHOING_SECRETS)
    # The read itself carries both: the stored form must drop them.
    assert "K1" in description.model_dump_json()
    assert "pw-s3cr3t" in description.model_dump_json()

    assert await store.store_description(record, description) is True
    text = (await _row(conn, connection_id))["description_text"]
    assert "K1" not in text
    assert "pw-s3cr3t" not in text
    assert "apikey=" not in text

    stored = await store.stored_description(connection_id)
    assert stored is not None
    assert stored.current is True
    assert stored.version == record.version
    assert stored.description.title == "Orthophotos"
    assert [layer.name for layer in stored.description.layers] == ["nw_dop_rgb"]
    assert "K1" not in stored.description.model_dump_json()


async def test_store_description_keeps_updated_at_and_skips_stale_version(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    connection_id = await _connection(conn, updated_at="2026-01-01T00:00:00.123456Z")
    record = await store.connection(connection_id)
    assert record is not None
    before = await _row(conn, connection_id)
    description = _described(_CAPS_ECHOING_SECRETS)
    assert await store.store_description(record, description) is True
    after = await _row(conn, connection_id)
    assert after["updated_text"] == before["updated_text"]
    assert after["described_at"] is not None
    assert (after["status"], after["checked_at"]) == (before["status"], None)

    stale = replace(record, version=record.version - 1)
    other = description.model_copy(update={"title": "Read before the change"})
    assert await store.store_description(stale, other) is False
    unchanged = await _row(conn, connection_id)
    assert unchanged["description_text"] == after["description_text"]
    assert unchanged["described_at"] == after["described_at"]

    deleted = await _connection(conn, deleted=True)
    deleted_record = await store.connection(deleted)
    assert deleted_record is not None
    assert await store.store_description(deleted_record, description) is False


async def test_cache_skips_description_stored_for_newer_version(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    old_address = "https://geo.example.org/old/wms"
    new_address = "https://geo.example.org/new/wms"
    connection_id = await _connection(
        conn, url=old_address, updated_at="2026-01-01T00:00:00Z"
    )
    old = await store.connection(connection_id)
    assert old is not None
    # An address change, then another pod reads the new address with the new
    # row and stores it.
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET url = $2, "
        "updated_at = now() - interval '1 second' WHERE id = $1",
        connection_id,
        new_address,
    )
    new = await store.connection(connection_id, fresh=True)
    assert new is not None and new.version > old.version
    read_new = _described(_CAPS_ECHOING_SECRETS).model_copy(
        update={"title": "read from the new address"}
    )
    assert await store.store_description(new, read_new) is True

    fetched: list[int] = []

    async def fetch(record: ConnectionRecord) -> ServiceDescription:
        fetched.append(record.version)
        return read_new.model_copy(update={"title": f"read for {record.url}"})

    cache = DescriptionCache(
        fetch=fetch,
        load_stored=store.stored_description,
        store=store.store_description,
    )
    # This pod still holds the old record: it reads, and its store is refused.
    got = await cache.get(old)
    assert got.title == f"read for {old_address}"
    assert fetched == [old.version]
    # The new record takes the stored description without a read.
    assert (await cache.get(new)).title == "read from the new address"
    assert fetched == [old.version]


async def test_stored_description_none_or_not_current(
    conn: asyncpg.Connection,
    store: ConnectionStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    empty = await _connection(conn)
    assert await store.stored_description(empty) is None

    broken = await _connection(conn)
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET service_description = "
        """'{"kind": "pw-in-column"}'::jsonb, described_at = now() WHERE id = $1""",
        broken,
    )
    with caplog.at_level(logging.WARNING):
        assert await store.stored_description(broken) is None
    assert str(broken) in caplog.text
    assert "pw-in-column" not in caplog.text

    record = await store.connection(empty)
    assert record is not None
    assert await store.store_description(record, _described(_CAPS_ECHOING_SECRETS))
    # An address change after the read: updated_at moves past described_at.
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET described_at = now() - interval '1 hour' "
        "WHERE id = $1",
        empty,
    )
    stored = await store.stored_description(empty)
    assert stored is not None and stored.current is False

    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET deleted_at = now() WHERE id = $1", empty
    )
    assert await store.stored_description(empty) is None


# --- services of an OGC services entry -------------------------------------

ENTRY_ADDRESS = "https://geo.example.org/geoserver/ows"
WFS_OFFER = "https://geo.example.org/geoserver/wfs"


async def _entry_with_child(
    conn: asyncpg.Connection,
    *,
    kind: str = "wfs",
    child_url: str = WFS_OFFER,
    entry_updated_at: str | None = "2026-02-01T00:00:00Z",
    child_updated_at: str | None = "2026-01-01T00:00:00Z",
) -> tuple[uuid.UUID, uuid.UUID]:
    """An OGC services entry with a basic sign-in, delivered through GOAT,
    shown in published projects, and one service of ``kind``. The child row
    holds none of that (as ``connection_child`` makes it: no sign-in, the
    defaults of every column core reads through the entry)."""
    org = uuid.uuid4()
    entry = await _connection(
        conn,
        space_id=await _space(conn, team_org=org),
        url=ENTRY_ADDRESS,
        kind="ogc",
        auth_kind="basic",
        secret=SIGN_IN,
        config='{"api_key_in": "header", "offers": []}',
        updated_at=entry_updated_at,
        allow_public=True,
    )
    child = await _connection(
        conn,
        url=child_url,
        kind=kind,
        delivery="browser",
        status="ok",
        updated_at=child_updated_at,
        parent_id=entry,
    )
    return entry, child


async def test_child_reads_its_entry_sign_in(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    entry, child = await _entry_with_child(conn)
    record = await store.connection(child)
    assert record is not None
    # Its own id, kind, address and status.
    assert (record.id, record.kind, record.url, record.status) == (
        child,
        "wfs",
        WFS_OFFER,
        "ok",
    )
    # The entry's sign-in, delivery, "shown in published projects", trash
    # state and organization.
    assert record.auth.kind == "basic"
    assert (record.auth.username, record.auth.password) == ("reader", "pw-s3cr3t")
    assert record.auth.host == "geo.example.org"
    assert (record.auth_kind, record.delivery, record.allow_public) == (
        "basic",
        "server",
        True,
    )
    assert record.deleted is False
    assert record.organization_id is not None
    assert record.entry_id == entry
    # The newer of both rows' updated_at: the entry's.
    assert record.version == 1769904000000

    layer_id = await _layer(conn, child, resource='{"type_name": "stadt:gebaeude"}')
    layer = await store.layer(str(layer_id))
    assert layer is not None
    assert layer.connection.auth.password == "pw-s3cr3t"
    assert layer.connection.version == record.version
    assert layer.connection.entry_id == entry

    # A standalone connection is its own entry.
    standalone = await store.connection(entry)
    assert standalone is not None and standalone.entry_id == entry


async def test_entry_sign_in_change_moves_child_version(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    entry, child = await _entry_with_child(conn)
    before = await store.connection(child)
    assert before is not None
    assert await store.store_description(before, _described(_CAPS_ECHOING_SECRETS))
    stored = await store.stored_description(child)
    assert stored is not None and stored.current
    assert stored.version == before.version
    # Read after both rows last changed (now() is the transaction's time).
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET described_at = '2026-03-01Z' WHERE id = $1",
        child,
    )
    assert (await store.stored_description(child)).current  # type: ignore[union-attr]

    # A sign-in saved on the entry: core moves the entry's updated_at only.
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET secret_encrypted = $2, "
        "updated_at = now() WHERE id = $1",
        entry,
        BOX.encrypt({"username": "reader", "password": "pw-new"}),
    )
    after = await store.connection(child, fresh=True)
    assert after is not None
    assert after.version > before.version
    assert after.auth.password == "pw-new"
    # The description read with the old sign-in is no longer current, its
    # version is the new one, and nothing more is stored for the old one.
    stored = await store.stored_description(child)
    assert stored is not None
    assert stored.current is False
    assert stored.version == after.version
    assert (
        await store.store_description(before, _described(_CAPS_ECHOING_SECRETS))
        is False
    )
    assert await store.store_description(after, _described(_CAPS_ECHOING_SECRETS))

    # The description cache keys by version: the old one is a miss.
    fetched: list[int] = []

    async def fetch(record: ConnectionRecord) -> ServiceDescription:
        fetched.append(record.version)
        return _described(_CAPS_ECHOING_SECRETS)

    cache = DescriptionCache(
        fetch=fetch,
        load_stored=store.stored_description,
        store=store.store_description,
    )
    await cache.get(before)
    assert fetched == [before.version]


async def test_trashed_entry_makes_child_deleted(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    entry, child = await _entry_with_child(conn)
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET status = 'failed' WHERE id = $1", child
    )
    record = await store.connection(child)
    assert record is not None
    # A stored description (written as core's own reads would find it).
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET service_description = $2::jsonb, "
        "described_at = now() WHERE id = $1",
        child,
        _described(_CAPS_ECHOING_SECRETS).model_dump_json(),
    )
    assert await store.stored_description(child) is not None
    layer_id = await _layer(conn, child, resource='{"type_name": "stadt:gebaeude"}')
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET deleted_at = now() WHERE id = $1", entry
    )

    # This pod still caches the live record (status failed, inside the
    # cache's time): the statements alone refuse to write a status or
    # reached_at for a service of a trashed entry.
    clock.t += 1
    await store.report(child, outcome="ok", upstream_status=200)
    row = await _row(conn, child)
    assert (row["status"], row["reached_at"]) == ("failed", None)
    assert (
        await store.store_description(record, _described(_CAPS_ECHOING_SECRETS))
        is False
    )

    trashed = await store.connection(child, fresh=True)
    assert trashed is not None and trashed.deleted is True
    layer = await store.layer(str(layer_id), fresh=True)
    assert layer is not None and layer.connection.deleted is True
    assert await store.stored_description(child) is None


async def test_report_of_a_child_follows_its_entry_delivery(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    """The child row's own delivery column says browser: the entry's server
    delivery decides, in the Python check and in the statement."""
    _, child = await _entry_with_child(conn)
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET status = 'unknown' WHERE id = $1", child
    )
    await store.report(child, outcome="ok", upstream_status=200)
    row = await _row(conn, child)
    assert row["status"] == "ok"
    assert row["reached_at"] is not None


async def test_reached_at_once_per_window(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    assert REACHED_WRITE_INTERVAL_SECONDS == 300
    connection_id = await _connection(
        conn, status="ok", updated_at="2026-01-01T00:00:00.123456Z"
    )
    before = await _row(conn, connection_id)
    assert before["reached_at"] is None
    # Two good tiles: the first writes reached_at, the second (inside the
    # window) writes nothing.
    await store.report(connection_id, outcome="ok", upstream_status=200)
    first = await _row(conn, connection_id)
    assert first["reached_at"] is not None
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET reached_at = '2000-01-01Z' WHERE id = $1",
        connection_id,
    )
    clock.t += REACHED_WRITE_INTERVAL_SECONDS - 1
    await store.report(connection_id, outcome="ok", upstream_status=200)
    second = await _row(conn, connection_id)
    assert second["reached_at"].year == 2000
    # A failure writes no reached_at.
    clock.t += 2
    await store.report(connection_id, outcome="upstream_error", upstream_status=500)
    assert (await _row(conn, connection_id))["reached_at"].year == 2000
    # Past the window a good answer writes it again, and updated_at never moves.
    await store.report(connection_id, outcome="ok", upstream_status=200)
    third = await _row(conn, connection_id)
    assert third["reached_at"].year != 2000
    assert third["updated_text"] == before["updated_text"]
    assert third["status"] == "ok"


async def test_stored_read_writes_reached_at(
    conn: asyncpg.Connection, store: ConnectionStore, clock: Clock
) -> None:
    connection_id = await _connection(conn, updated_at="2026-01-01T00:00:00Z")
    record = await store.connection(connection_id)
    assert record is not None
    before = await _row(conn, connection_id)
    assert await store.store_description(record, _described(_CAPS_ECHOING_SECRETS))
    after = await _row(conn, connection_id)
    assert after["reached_at"] is not None
    assert after["updated_text"] == before["updated_text"]
    # Inside the window a second read writes no reached_at.
    await conn.execute(
        f"UPDATE {SCRATCH}.connection SET reached_at = '2000-01-01Z' WHERE id = $1",
        connection_id,
    )
    await store.report(connection_id, outcome="ok", upstream_status=200)
    assert await store.store_description(record, _described(_CAPS_ECHOING_SECRETS))
    assert (await _row(conn, connection_id))["reached_at"].year == 2000
    # A refused store writes none either.
    stale = replace(record, version=record.version - 1)
    clock.t += REACHED_WRITE_INTERVAL_SECONDS + 1
    assert (
        await store.store_description(stale, _described(_CAPS_ECHOING_SECRETS)) is False
    )
    assert (await _row(conn, connection_id))["reached_at"].year == 2000


class _Recorder:
    """An upstream double that records each request's Authorization and
    answers 404."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(404, content=b"<html>no</html>")


async def _requests_of(record: ConnectionRecord) -> list[tuple[str, str | None]]:
    """What a tile or legend request (``client.get`` with the record's
    sign-in, as the proxies send it) and a description read
    (``fetch_description``, as the description cache, the access and
    preview routes read) of the record send."""
    recorder = _Recorder()
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(recorder)
    )
    try:
        with pytest.raises(UpstreamError):
            await client.get(
                record.url,
                auth=record.auth,
                limits=TILE_LIMITS,
                connection_id=record.id,
            )
        with pytest.raises(ServiceRefused):
            await fetch_description(record, client)
    finally:
        await client.aclose()
    return recorder.seen


async def test_child_on_another_host_is_sent_unsigned(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    """The entry moved to a new host and its server no longer offers the
    service: the child keeps its old address. The entry's sign-in is the
    new host's and never goes there."""
    _, child = await _entry_with_child(
        conn, child_url="https://old.example.net/geoserver/wfs"
    )
    record = await store.connection(child)
    assert record is not None
    assert record.auth.kind == "basic"
    assert record.auth.host == "geo.example.org"
    seen = await _requests_of(record)
    assert seen
    assert {host for host, _ in seen} == {"old.example.net"}
    assert all(authorization is None for _, authorization in seen)
    layer_id = await _layer(conn, child, resource='{"type_name": "stadt:gebaeude"}')
    layer = await store.layer(str(layer_id))
    assert layer is not None and layer.connection.auth.host == "geo.example.org"


async def test_child_on_the_entry_host_is_signed(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    _, child = await _entry_with_child(conn)
    record = await store.connection(child)
    assert record is not None
    seen = await _requests_of(record)
    expected = "Basic " + base64.b64encode(b"reader:pw-s3cr3t").decode()
    assert seen
    assert all(
        (host, authorization) == ("geo.example.org", expected)
        for host, authorization in seen
    )
