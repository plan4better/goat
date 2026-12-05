"""The layer access and bounds routes against a real Postgres: who may draw
a server delivered layer (organization, read, published project,
``allow_public``), the layer state the access route records, and the extent
the bounds route stores once.

Runs in the ``goat_unittest`` database only, in a scratch schema holding the
columns of core's tables the connection store reads (``customer`` does not
exist there), created inside each test's transaction and gone with its
rollback. Core's ``can()`` is replaced by a stand-in over a grants table
(an editor grant reads and writes, a viewer grant reads), so these tests
prove how the routes combine organization, read, ``allow_public`` and the
published state through the store's SQL, not core's rule itself.

Requires Postgres (local compose stack) with the repository's ``.env`` in the
environment. Run with:
``uv run pytest apps/geoapi/tests/integration/test_gateway_access_sql.py -m integration``
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import Request
from goatlib.connections.inspect import Described, for_storage, inspect_step
from goatlib.connections.model import FetchedDocument, ServiceDescription
from goatlib.secrets import SecretBox
from pydantic import SecretStr

from geoapi.config import settings
from geoapi.deps.auth import get_optional_user_id
from geoapi.main import app
from geoapi.routers import gateway
from geoapi.services import gateway_state
from geoapi.services.connection_store import ConnectionRecord, ConnectionStore
from geoapi.services.layer_service import LayerService

pytestmark = pytest.mark.integration

DATABASE = "goat_unittest"
SCRATCH = f"geoapi_gateway_access_{os.getpid()}"
BOX = SecretBox([Fernet.generate_key().decode()])
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
ADDRESS = "https://geo.example.org/geobasis/wms_nw_dop"
BBOX = (5.8, 50.3, 9.5, 52.6)

ORG = uuid.UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
OTHER_ORG = uuid.UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b11")
OWNER = uuid.UUID("11111111-1111-1111-1111-111111111111")
MEMBER = uuid.UUID("22222222-2222-2222-2222-222222222222")
STRANGER = uuid.UUID("33333333-3333-3333-3333-333333333333")
OUTSIDER = uuid.UUID("44444444-4444-4444-4444-444444444444")
LAYER = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f6")
OTHER_LAYER = uuid.UUID("8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f7")
CONN = uuid.UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")

WMS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Orthophotos</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/geobasis/wms_nw_dop?"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Orthophotos NRW</Title>
      <CRS>EPSG:3857</CRS>
      <EX_GeographicBoundingBox><westBoundLongitude>5.8</westBoundLongitude><eastBoundLongitude>9.5</eastBoundLongitude><southBoundLatitude>50.3</southBoundLatitude><northBoundLatitude>52.6</northBoundLatitude></EX_GeographicBoundingBox>
      <Layer><Name>nw_dop_rgb</Name><Title>DOP colour</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""

_DDL = f"""
CREATE SCHEMA {SCRATCH};
CREATE TABLE {SCRATCH}."user" (id uuid PRIMARY KEY, organization_id uuid);
CREATE TABLE {SCRATCH}.team (id uuid PRIMARY KEY, organization_id uuid);
CREATE TABLE {SCRATCH}.space (
    id uuid PRIMARY KEY, kind text NOT NULL, user_id uuid, team_id uuid,
    organization_id uuid
);
CREATE TABLE {SCRATCH}.layer (
    id uuid PRIMARY KEY,
    deleted_at timestamptz,
    user_id uuid,
    extent geometry(MultiPolygon, 4326),
    updated_at timestamptz NOT NULL DEFAULT '2026-01-01T00:00:00Z'
);
CREATE TABLE {SCRATCH}.connection (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    delivery text NOT NULL,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    allow_public boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'unknown',
    status_detail text,
    checked_at timestamptz,
    failing_since timestamptz,
    space_id uuid REFERENCES {SCRATCH}.space (id),
    updated_at timestamptz NOT NULL DEFAULT '2026-01-01T00:00:00Z',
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
    state text NOT NULL DEFAULT 'ok',
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCRATCH}.project_public (id uuid PRIMARY KEY, config jsonb NOT NULL);
CREATE TABLE {SCRATCH}.layer_grant (
    layer_id uuid NOT NULL, user_id uuid NOT NULL, role text NOT NULL
);
-- A stand-in for core's rule: an editor grant reads and writes the layer, a
-- viewer grant reads it.
CREATE FUNCTION {SCRATCH}.can(
    resource_type_input text, resource_id_input uuid, user_id_input uuid,
    action text
) RETURNS boolean LANGUAGE sql AS $$
    SELECT resource_type_input = 'layer' AND EXISTS (
        SELECT 1 FROM {SCRATCH}.layer_grant g
        WHERE g.layer_id = resource_id_input AND g.user_id = user_id_input
          AND (action = 'read' OR g.role = 'editor')
    )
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


def _description() -> ServiceDescription:
    documents: dict[str, FetchedDocument] = {}
    for _ in range(4):
        step = inspect_step(ADDRESS, kind="wms", documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            wfs = "SERVICE=WFS" in url.upper()
            documents[url] = (
                FetchedDocument(url=url, status=404)
                if wfs
                else FetchedDocument(url=url, status=200, body=WMS_CAPS)
            )
    raise AssertionError("the engine kept asking")


class FakeCache:
    """The service as our server reads it, without a fetch."""

    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []

    async def get(self, connection: ConnectionRecord) -> ServiceDescription:
        self.calls.append(connection.id)
        return _description()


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
def store(conn: asyncpg.Connection) -> ConnectionStore:
    service = LayerService()
    service._pool = _SingleConnectionPool(conn)  # type: ignore[assignment]
    return ConnectionStore(service, schema=SCRATCH, secret_box=lambda: BOX)


@pytest.fixture()
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(gateway_state, "description_cache", fake)
    return fake


async def _optional_user_from_header(request: Request) -> uuid.UUID | None:
    value = request.headers.get("X-Test-User")
    return uuid.UUID(value) if value else None


@pytest_asyncio.fixture()
async def client(
    store: ConnectionStore, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr(gateway, "connection_store", store)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    overrides: dict[Any, Any] = app.dependency_overrides
    monkeypatch.setitem(overrides, get_optional_user_id, _optional_user_from_header)
    gateway._fetching.clear()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    gateway._fetching.clear()


async def _world(
    conn: asyncpg.Connection,
    *,
    allow_public: bool = False,
    published: bool = False,
    delivery: str = "server",
    described: bool = False,
) -> None:
    """A team space of ORG holding a connection and its layer; the owner
    holds an editor grant on the layer, a member and a user of another
    organization a viewer grant, a colleague of the same organization none."""
    team = uuid.uuid4()
    space = uuid.uuid4()
    await conn.execute(
        f"INSERT INTO {SCRATCH}.team (id, organization_id) VALUES ($1, $2)", team, ORG
    )
    await conn.execute(
        f"INSERT INTO {SCRATCH}.space (id, kind, team_id) VALUES ($1, 'team', $2)",
        space,
        team,
    )
    for user, organization in (
        (OWNER, ORG),
        (MEMBER, ORG),
        (STRANGER, ORG),
        (OUTSIDER, OTHER_ORG),
    ):
        await conn.execute(
            f'INSERT INTO {SCRATCH}."user" (id, organization_id) VALUES ($1, $2)',
            user,
            organization,
        )
    description = (
        for_storage(_description(), secrets=[]).model_dump_json() if described else None
    )
    await conn.execute(
        f"""
        INSERT INTO {SCRATCH}.connection
            (id, name, kind, url, delivery, allow_public, space_id,
             service_description, described_at)
        VALUES ($1, 'Orthophotos', 'wms', $2, $3, $4, $5, $6::jsonb,
                CASE WHEN $6::jsonb IS NULL THEN NULL ELSE now() END)
        """,
        CONN,
        ADDRESS,
        delivery,
        allow_public,
        space,
        description,
    )
    await conn.execute(f"INSERT INTO {SCRATCH}.layer (id) VALUES ($1)", LAYER)
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection_layer (layer_id, connection_id, resource) "
        "VALUES ($1, $2, $3::jsonb)",
        LAYER,
        CONN,
        json.dumps({"layers": ["nw_dop_rgb"]}),
    )
    for user, role in ((OWNER, "editor"), (MEMBER, "viewer"), (OUTSIDER, "viewer")):
        await conn.execute(
            f"INSERT INTO {SCRATCH}.layer_grant (layer_id, user_id, role) "
            "VALUES ($1, $2, $3)",
            LAYER,
            user,
            role,
        )
    if published:
        await conn.execute(
            f"INSERT INTO {SCRATCH}.project_public (id, config) VALUES ($1, $2::jsonb)",
            uuid.uuid4(),
            json.dumps({"layers": [{"layer_id": str(LAYER)}, {"layer_id": "x"}]}),
        )


async def _row(conn: asyncpg.Connection, query: str, *args: Any) -> asyncpg.Record:
    row = await conn.fetchrow(query, *args)
    assert row is not None
    return row


def _headers(user: uuid.UUID | None) -> dict[str, str]:
    return {"X-Test-User": str(user)} if user else {}


# ENFORCE_READ_AUTHZ stays at its default (off): the access rule does not
# depend on it.
@pytest.mark.parametrize("published", [False, True])
@pytest.mark.parametrize("allow_public", [False, True])
@pytest.mark.parametrize(
    ("caller", "always"),
    [
        (OWNER, True),
        (MEMBER, True),
        (STRANGER, False),
        (None, False),
        (OUTSIDER, False),
    ],
)
async def test_access_matrix(
    conn: asyncpg.Connection,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caller: uuid.UUID | None,
    always: bool,
    allow_public: bool,
    published: bool,
) -> None:
    monkeypatch.setattr(settings, "ENFORCE_READ_AUTHZ", False)
    await _world(conn, allow_public=allow_public, published=published)
    r = await client.get(f"/layers/{LAYER}/access", headers=_headers(caller))
    if always or (published and allow_public):
        assert r.status_code == 200, r.text
        assert r.json()["tiles"].startswith(f"/layers/{LAYER}/proxy/tiles/")
    else:
        assert r.status_code == 403
        assert r.json() == {"detail": "not_shared_for_public_use"}


async def test_access_marks_a_layer_offered_again(
    conn: asyncpg.Connection, client: httpx.AsyncClient
) -> None:
    """A layer marked no_longer_offered while its connection was browser
    delivered keeps that state when the connection switches to server
    delivery (core cannot tell without the description); the first access
    that resolves the layer marks it ok."""
    await _world(conn)
    await conn.execute(
        f"UPDATE {SCRATCH}.connection_layer SET state = 'no_longer_offered' "
        "WHERE layer_id = $1",
        LAYER,
    )
    r = await client.get(f"/layers/{LAYER}/access", headers=_headers(MEMBER))
    assert r.status_code == 200, r.text
    state = await conn.fetchval(
        f"SELECT state FROM {SCRATCH}.connection_layer WHERE layer_id = $1", LAYER
    )
    assert state == "ok"


async def test_store_predicates(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    await _world(conn, published=True)
    layer = str(LAYER)
    assert await store.can_layer(layer, OWNER, "write")
    assert not await store.can_layer(layer, MEMBER, "write")
    assert await store.can_layer(layer, MEMBER, "read")
    assert not await store.can_layer(layer, None, "read")
    assert await store.in_published_project(layer)
    assert not await store.in_published_project(str(OTHER_LAYER))
    assert not await store.layer_has_extent(layer)


async def test_store_layer_extent_never_overwrites(
    conn: asyncpg.Connection, store: ConnectionStore
) -> None:
    await conn.execute(f"INSERT INTO {SCRATCH}.layer (id) VALUES ($1)", LAYER)
    await conn.execute(
        f"INSERT INTO {SCRATCH}.layer (id, extent) "
        "VALUES ($1, ST_Multi(ST_MakeEnvelope(0, 0, 1, 1, 4326)))",
        OTHER_LAYER,
    )
    before = await _row(
        conn,
        f"SELECT extent::text AS extent, updated_at FROM {SCRATCH}.layer WHERE id = $1",
        OTHER_LAYER,
    )

    assert not await store.store_layer_extent(str(OTHER_LAYER), BBOX)
    after = await _row(
        conn,
        f"SELECT extent::text AS extent, updated_at FROM {SCRATCH}.layer WHERE id = $1",
        OTHER_LAYER,
    )
    assert after["extent"] == before["extent"]
    assert after["updated_at"] == before["updated_at"]

    assert await store.store_layer_extent(str(LAYER), BBOX)
    assert await store.layer_has_extent(str(LAYER))
    assert not await store.store_layer_extent(str(LAYER), (0.0, 0.0, 1.0, 1.0))
    row = await _row(
        conn,
        f"""
        SELECT ST_Equals(extent, ST_Multi(ST_MakeEnvelope($2, $3, $4, $5, 4326)))
                   AS equal,
               GeometryType(extent) AS type, ST_SRID(extent) AS srid, updated_at
        FROM {SCRATCH}.layer WHERE id = $1
        """,
        LAYER,
        *BBOX,
    )
    assert row["equal"]
    assert (row["type"], row["srid"]) == ("MULTIPOLYGON", 4326)
    assert row["updated_at"] == before["updated_at"]


async def test_bounds_of_old_layer_zoom_and_store(
    conn: asyncpg.Connection, client: httpx.AsyncClient, cache: FakeCache
) -> None:
    """A browser delivered connection layer with no extent and a stored
    description: the bbox comes from the stored description, no read of the
    service, and is stored as the layer's extent without moving
    ``updated_at``; the next call answers 404."""
    await _world(conn, delivery="browser", described=True)
    before = await conn.fetchval(
        f"SELECT updated_at FROM {SCRATCH}.layer WHERE id = $1", LAYER
    )
    r = await client.post(f"/layers/{LAYER}/bounds", json={}, headers=_headers(MEMBER))
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "described", "bbox": list(BBOX), "need": []}
    assert cache.calls == []
    row = await _row(
        conn,
        f"""
        SELECT ST_Equals(extent, ST_Multi(ST_MakeEnvelope($2, $3, $4, $5, 4326)))
                   AS equal, updated_at
        FROM {SCRATCH}.layer WHERE id = $1
        """,
        LAYER,
        *BBOX,
    )
    assert row["equal"]
    assert row["updated_at"] == before
    r = await client.post(f"/layers/{LAYER}/bounds", json={}, headers=_headers(MEMBER))
    assert r.status_code == 404


async def test_bounds_access(
    conn: asyncpg.Connection, client: httpx.AsyncClient
) -> None:
    await _world(conn)
    r = await client.post(
        f"/layers/{LAYER}/bounds", json={}, headers=_headers(OUTSIDER)
    )
    assert r.status_code == 403
    r = await client.post(
        f"/layers/{LAYER}/bounds", json={}, headers=_headers(STRANGER)
    )
    assert r.status_code == 403
    # Published, without allow_public: anyone may ask.
    await conn.execute(
        f"INSERT INTO {SCRATCH}.project_public (id, config) VALUES ($1, $2::jsonb)",
        uuid.uuid4(),
        json.dumps({"layers": [{"layer_id": str(LAYER)}]}),
    )
    r = await client.post(f"/layers/{LAYER}/bounds", json={}, headers=_headers(None))
    assert r.status_code == 200
    body: dict[str, Any] = r.json()
    assert body["bbox"] == list(BBOX)
