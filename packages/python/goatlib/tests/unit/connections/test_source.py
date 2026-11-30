"""Where a WFS copy's address and sign-in come from, and the one pipeline both
sources run through.

A saved connection is read from ``customer.connection`` and its sign-in
decrypted in the worker; an address an old client sends as ``wfs_url`` is
used as it is, without a sign-in. Either way the copy reads the service with
our own client (the guard, the sign-in, the limits) and copies with
``copy_wfs_layer``.

The database tests run in the ``goat_unittest`` database only, in a scratch
schema holding the columns of core's tables these functions read; the schema
is created inside the test's transaction and goes with its rollback. They
skip when Postgres is not reachable with the ``POSTGRES_*`` environment.
"""

import base64
import importlib.util
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from cryptography.fernet import Fernet
from goatlib.connections import source as source_module
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.model import ServiceRefused
from goatlib.connections.resources import WfsResource
from goatlib.connections.source import (
    ConnectionSource,
    load_connection_source,
    load_description,
    load_layer_source,
    run_wfs_copy,
    source_from_address,
)
from goatlib.secrets import SecretBox
from goatlib.tools.base import ToolSettings

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"
ADDRESS = "https://geo.example.org/geobasis/wfs_alkis"
HOST = "geo.example.org"
CAPABILITIES = (FIXTURES / "wfs-2.0.0.xml").read_bytes()
KEY = Fernet.generate_key().decode()
# A key that opens nothing stored with KEY; fixed, so every test worker
# collects the same test ids.
OTHER_KEY = "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE="
PASSWORD = "s3cr3t-pa55"
DATABASE = "goat_unittest"
SCRATCH = f"goatlib_wfs_source_{os.getpid()}"


def settings(**update: Any) -> ToolSettings:
    values: dict[str, Any] = {
        "postgres_server": "localhost",
        "postgres_port": 5432,
        "postgres_user": "user",
        "postgres_password": "password",
        "postgres_db": "goat",
        "ducklake_postgres_uri": "postgresql://localhost/goat",
        "ducklake_catalog_schema": "ducklake",
        "ducklake_data_dir": "/tmp/ducklake",
        "connection_secrets_key": KEY,
        **update,
    }
    return ToolSettings(**values)


def query(request: httpx.Request) -> dict[str, str]:
    return {name.upper(): value for name, value in request.url.params.multi_items()}


class Upstream:
    """The WFS of ``wfs-2.0.0.xml`` on a MockTransport: its capabilities
    (``capabilities_status`` other than 200 answers that status), and
    GetFeature as JSON pages of ``total`` points; every request recorded."""

    def __init__(self, total: int = 3, capabilities_status: int = 200) -> None:
        self.total = total
        self.capabilities_status = capabilities_status
        self.requests: list[httpx.Request] = []

    def requested(self, request_name: str) -> list[dict[str, str]]:
        return [
            q
            for q in map(query, self.requests)
            if q.get("REQUEST", "").lower() == request_name.lower()
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        q = query(request)
        if q.get("REQUEST") == "GetCapabilities":
            if self.capabilities_status != 200:
                return httpx.Response(self.capabilities_status)
            return httpx.Response(
                200, headers={"Content-Type": "text/xml"}, content=CAPABILITIES
            )
        assert q["REQUEST"] == "GetFeature"
        start = int(q.get("STARTINDEX", "0"))
        count = int(q.get("COUNT") or self.total)
        features = [
            {
                "type": "Feature",
                "id": f"Flurstueck.{i}",
                "geometry": {
                    "type": "Point",
                    "coordinates": [7.0 + i * 1e-4, 51.0 + i * 1e-4],
                },
                "properties": {"nr": i},
            }
            for i in range(start, min(start + count, self.total))
        ]
        body = {
            "type": "FeatureCollection",
            "features": features,
            "numberMatched": self.total,
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=json.dumps(body).encode(),
        )


def on_mock_transport(
    monkeypatch: pytest.MonkeyPatch, upstream: Upstream
) -> list[UpstreamClient]:
    """Every client a run builds answers from ``upstream``; the clients built
    are returned, so a test can see they were closed."""
    built: list[UpstreamClient] = []

    def client(private_hosts: frozenset[str]) -> UpstreamClient:
        made = UpstreamClient(
            private_hosts=private_hosts, _transport=httpx.MockTransport(upstream)
        )
        built.append(made)
        return made

    monkeypatch.setattr(source_module, "_upstream_client", client)
    return built


def basic_source() -> ConnectionSource:
    auth = UpstreamAuth("basic", HOST, username="reader", password=PASSWORD)
    return ConnectionSource(
        address=ADDRESS,
        auth=auth,
        private_hosts=frozenset(),
        secrets=auth.secrets(),
    )


# The address an old client sends


def test_source_from_address_has_no_sign_in() -> None:
    s = source_from_address("https://geo.example.org/wfs?SERVICE=WFS", settings())
    assert s.auth.kind == "none"
    assert s.secrets == []
    assert s.address == "https://geo.example.org/wfs?SERVICE=WFS"
    assert s.auth.host == HOST


def test_source_from_address_reads_only_the_connection_private_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The raster list names GOAT's own object store: never joined in."""
    monkeypatch.setenv("RASTER_PRIVATE_HOSTS", "store.example.org")
    monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", "env.example.org")
    s = source_from_address(
        ADDRESS, settings(connection_private_hosts="WFS.Intranet.example.org.")
    )
    assert s.private_hosts == frozenset({"wfs.intranet.example.org"})


def test_a_source_does_not_show_its_secrets() -> None:
    assert PASSWORD not in repr(basic_source())


# The one pipeline


async def test_run_wfs_copy_unknown_type_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    upstream = Upstream()
    built = on_mock_transport(monkeypatch, upstream)
    with pytest.raises(ValueError, match="The service no longer offers ave:Nope"):
        await run_wfs_copy(basic_source(), "ave:Nope", tmp_path)
    assert upstream.requested("GetFeature") == []
    assert [client._client.is_closed for client in built] == [True]


async def test_run_wfs_copy_with_a_sign_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    upstream = Upstream(total=3)
    built = on_mock_transport(monkeypatch, upstream)

    first = await run_wfs_copy(basic_source(), "ave:Flurstueck", tmp_path)
    second = await run_wfs_copy(basic_source(), "ave:Flurstueck", tmp_path)

    assert first.route == "json"
    assert first.metadata.feature_count == 3
    assert first.resource == WfsResource(
        type_name="ave:Flurstueck", srs="urn:ogc:def:crs:EPSG::25832"
    )
    # Each run copies into a fresh directory of its own below the work dir.
    assert first.parquet.parent != second.parquet.parent
    assert first.parquet.is_relative_to(tmp_path)
    assert second.parquet.is_relative_to(tmp_path)
    # The capabilities and every page carry the sign-in; one client per run,
    # closed when it ends.
    assert {query(r)["REQUEST"] for r in upstream.requests} == {
        "GetCapabilities",
        "GetFeature",
    }
    assert all(
        r.headers["Authorization"].startswith("Basic ") for r in upstream.requests
    )
    assert [client._client.is_closed for client in built] == [True, True]


async def test_run_wfs_copy_takes_the_first_feature_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    result = await run_wfs_copy(
        source_from_address(ADDRESS, settings()), None, tmp_path
    )
    assert {q["TYPENAMES"] for q in upstream.requested("GetFeature")} == {
        "ave:Flurstueck"
    }
    assert result.resource.type_name == "ave:Flurstueck"


@pytest.mark.parametrize(
    "address",
    [
        "https://[fd00::1/wfs?apikey=k-123456",
        "ftp://geo.example.org/wfs?apikey=k-123456",
        "not an address",
    ],
    ids=["unclosed bracket", "not http", "no address"],
)
async def test_an_unreadable_address_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    with pytest.raises(ServiceRefused) as refused:
        await run_wfs_copy(source_from_address(address, settings()), None, tmp_path)
    assert refused.value.reason == "invalid"
    assert "k-123456" not in str(refused.value)
    assert upstream.requests == []


async def test_load_description_maps_upstream_errors() -> None:
    upstream = Upstream(capabilities_status=401)
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    try:
        with pytest.raises(ServiceRefused) as refused:
            await load_description(client, basic_source())
    finally:
        await client.aclose()
    assert refused.value.reason == "refused_sign_in"
    assert refused.value.upstream_status == 401
    assert upstream.requested("GetCapabilities") != []


async def test_load_description_reads_the_wfs_capabilities() -> None:
    upstream = Upstream()
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    try:
        description = await load_description(client, basic_source())
    finally:
        await client.aclose()
    assert description.kind == "wfs"
    assert [layer.name for layer in description.layers] == [
        "ave:Flurstueck",
        "ave:GebaeudeBauwerk",
    ]
    [capabilities] = upstream.requested("GetCapabilities")
    assert capabilities["SERVICE"] == "WFS"


def test_old_wfs_modules_gone() -> None:
    """The GDAL WFS reader is gone. Once its folder is deleted the parent
    package is gone too and ``find_spec`` raises for it; a checkout that
    keeps a stale ``__pycache__`` folder there still finds no module."""

    def spec(name: str) -> object:
        try:
            return importlib.util.find_spec(name)
        except ModuleNotFoundError:
            return None

    assert spec("goatlib.io.remote_source.wfs") is None
    assert spec("goatlib.io.remote_source.wfs_reader") is None


# Saved connections, read from the database

_DDL = f"""
CREATE SCHEMA {SCRATCH};
CREATE TABLE {SCRATCH}.connection (
    id uuid PRIMARY KEY,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    deleted_at timestamptz
);
CREATE TABLE {SCRATCH}.connection_layer (
    layer_id uuid PRIMARY KEY,
    connection_id uuid REFERENCES {SCRATCH}.connection (id) ON DELETE SET NULL,
    resource jsonb NOT NULL,
    state text NOT NULL DEFAULT 'ok'
);
"""


@asynccontextmanager
async def scratch_db() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await asyncpg.connect(
            host=os.getenv("POSTGRES_SERVER", "localhost"),
            port=int(os.getenv("POSTGRES_PORT", "5432")),
            user=os.getenv("POSTGRES_USER", "postgres"),
            password=os.getenv("POSTGRES_PASSWORD", "postgres"),
            database=DATABASE,
            timeout=5,
        )
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres not reachable: {exc}")
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute(_DDL)
        yield conn
    finally:
        await transaction.rollback()
        await conn.close()


async def add_connection(
    conn: asyncpg.Connection,
    *,
    kind: str = "wfs",
    auth_kind: str = "none",
    secret: dict[str, str] | None = None,
    config: dict[str, Any] | None = None,
    deleted: bool = False,
    key: str = KEY,
) -> str:
    connection_id = uuid.uuid4()
    token = SecretBox([key]).encrypt(secret) if secret is not None else None
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection "
        "(id, kind, url, config, auth_kind, secret_encrypted, deleted_at) "
        "VALUES ($1, $2, $3, $4::jsonb, $5, $6, "
        "CASE WHEN $7 THEN now() END)",
        connection_id,
        kind,
        ADDRESS,
        json.dumps(config or {}),
        auth_kind,
        token,
        deleted,
    )
    return str(connection_id)


@pytest.mark.integration
async def test_load_source_with_basic_sign_in() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(
            conn,
            auth_kind="basic",
            secret={"username": "reader", "password": PASSWORD},
        )
        source = await load_connection_source(
            conn, SCRATCH, cid, settings(connection_private_hosts="wfs.example.org")
        )
    assert source.address == ADDRESS
    assert source.auth == UpstreamAuth(
        "basic", HOST, username="reader", password=PASSWORD
    )
    # The password, and the credentials as the Authorization header carries them.
    assert source.secrets == [
        PASSWORD,
        base64.b64encode(f"reader:{PASSWORD}".encode()).decode(),
    ]
    assert source.private_hosts == frozenset({"wfs.example.org"})


@pytest.mark.integration
async def test_load_source_with_a_key_in_a_header() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(
            conn,
            auth_kind="api_key",
            secret={"key": "k-123456"},
            config={"api_key_in": "header", "api_key_name": "X-Key"},
        )
        source = await load_connection_source(conn, SCRATCH, cid, settings())
    assert source.auth == UpstreamAuth(
        "api_key", HOST, key="k-123456", key_in="header", key_name="X-Key"
    )
    assert source.secrets == ["k-123456"]


@pytest.mark.integration
async def test_load_source_without_sign_in() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn)
        # No key is needed to read a connection without a sign-in.
        source = await load_connection_source(
            conn, SCRATCH, cid, settings(connection_secrets_key="")
        )
    assert source.auth == UpstreamAuth("none", HOST)
    assert source.secrets == []


@pytest.mark.integration
async def test_load_source_trashed_refused() -> None:
    async with scratch_db() as conn:
        trashed = await add_connection(conn, deleted=True)
        with pytest.raises(ValueError, match="^Connection not found$"):
            await load_connection_source(conn, SCRATCH, trashed, settings())
        with pytest.raises(ValueError, match="^Connection not found$"):
            await load_connection_source(conn, SCRATCH, str(uuid.uuid4()), settings())
        with pytest.raises(ValueError, match="^Connection not found$"):
            await load_connection_source(conn, SCRATCH, "not-an-id", settings())


@pytest.mark.integration
@pytest.mark.parametrize(
    "configured",
    [OTHER_KEY, "", "not a fernet key"],
    ids=["another key", "no key", "not a key"],
)
async def test_load_source_unreadable_sign_in(configured: str) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(
            conn,
            auth_kind="basic",
            secret={"username": "reader", "password": PASSWORD},
        )
        with pytest.raises(ValueError) as refused:
            await load_connection_source(
                conn, SCRATCH, cid, settings(connection_secrets_key=configured)
            )
    assert str(refused.value) == "The connection's sign-in cannot be read"
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


@pytest.mark.integration
async def test_load_source_of_another_kind_refused() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, kind="wms")
        with pytest.raises(ValueError, match="Only a WFS connection"):
            await load_connection_source(conn, SCRATCH, cid, settings())


async def link(
    conn: asyncpg.Connection, connection_id: str | None, resource: object
) -> str:
    layer_id = uuid.uuid4()
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection_layer (layer_id, connection_id, resource) "
        "VALUES ($1, $2, $3::jsonb)",
        layer_id,
        uuid.UUID(connection_id) if connection_id else None,
        json.dumps(resource),
    )
    return str(layer_id)


@pytest.mark.integration
async def test_load_layer_source_reads_the_link() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(
            conn,
            auth_kind="basic",
            secret={"username": "reader", "password": PASSWORD},
        )
        layer_id = await link(
            conn,
            cid,
            {"type_name": "ave:GebaeudeBauwerk", "srs": "urn:ogc:def:crs:EPSG::25832"},
        )
        found = await load_layer_source(conn, SCRATCH, layer_id, settings())
        unlinked = await load_layer_source(conn, SCRATCH, str(uuid.uuid4()), settings())
    assert found is not None
    source, type_name = found
    assert (source.address, source.auth.kind, type_name) == (
        ADDRESS,
        "basic",
        "ave:GebaeudeBauwerk",
    )
    assert unlinked is None


@pytest.mark.integration
async def test_load_layer_source_without_its_connection_refused() -> None:
    async with scratch_db() as conn:
        purged = await link(conn, None, {"type_name": "ave:Flurstueck"})
        cid = await add_connection(conn, deleted=True)
        trashed = await link(conn, cid, {"type_name": "ave:Flurstueck"})
        for layer_id in (purged, trashed):
            with pytest.raises(ValueError, match="^Connection not found$"):
                await load_layer_source(conn, SCRATCH, layer_id, settings())


@pytest.mark.integration
async def test_load_layer_source_with_an_unreadable_resource() -> None:
    """The error names no stored value."""
    async with scratch_db() as conn:
        cid = await add_connection(conn)
        layer_id = await link(conn, cid, {"layers": ["secret-looking-value"]})
        with pytest.raises(ValueError) as refused:
            await load_layer_source(conn, SCRATCH, layer_id, settings())
    assert str(refused.value) == "The layer's link to its connection cannot be read"
