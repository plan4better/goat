"""Where a WFS copy's address and sign-in come from, and the one pipeline both
sources run through.

A saved connection is read from ``customer.connection`` (an OGC service's
child through its parent) and its sign-in taken from the job's grant, never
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from goatlib import grants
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
from goatlib.grants import (
    DbLogin,
    GrantBundle,
    GrantMissing,
    GrantRefused,
    SignIn,
)
from goatlib.tools.base import ToolSettings

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"
ADDRESS = "https://geo.example.org/geobasis/wfs_alkis"
HOST = "geo.example.org"
CAPABILITIES = (FIXTURES / "wfs-2.0.0.xml").read_bytes()
PASSWORD = "s3cr3t-pa55"
DATABASE = "goat_unittest"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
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
    parent_id uuid REFERENCES {SCRATCH}.connection (id) ON DELETE CASCADE,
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
    config: dict[str, Any] | None = None,
    deleted: bool = False,
    parent_id: str | None = None,
    address: str = ADDRESS,
) -> str:
    connection_id = uuid.uuid4()
    # The stored secret is never read in a job: a placeholder that is no
    # token at all proves it.
    secret = "not-a-token" if auth_kind != "none" else None
    await conn.execute(
        f"INSERT INTO {SCRATCH}.connection "
        "(id, parent_id, kind, url, config, auth_kind, secret_encrypted, "
        "deleted_at) "
        "VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, CASE WHEN $8 THEN now() END)",
        connection_id,
        uuid.UUID(parent_id) if parent_id else None,
        kind,
        address,
        json.dumps(config or {}),
        auth_kind,
        secret,
        deleted,
    )
    return str(connection_id)


def grant_for(
    monkeypatch: pytest.MonkeyPatch, connection_id: str | None, signin: SignIn | None
) -> None:
    """The job holds a redeemed grant for ``connection_id``."""
    monkeypatch.setattr(
        grants,
        "_entered",
        GrantBundle(
            connection_id=connection_id,
            signin=signin,
            db=DbLogin(user="goat_job_x", password="pw", valid_until=NOW),
            storage=None,
        ),
    )


@pytest.fixture(autouse=True)
def no_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grants, "_entered", None)


@pytest.fixture
def no_decryption(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is decrypted in a job: building a SecretBox fails the test."""
    import goatlib.secrets

    class Refused:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("a job decrypted a stored sign-in")

        @classmethod
        def from_keys(cls, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("a job decrypted a stored sign-in")

    monkeypatch.setattr(goatlib.secrets, "SecretBox", Refused)


#: Sealed as processes seals it: to the entry's host, https only.
SEAL: dict[str, Any] = {"hosts": (HOST,), "https_only": True}
BASIC = SignIn(auth_kind="basic", username="reader", password=PASSWORD, **SEAL)


@pytest.mark.integration
async def test_source_signin_from_grant(
    monkeypatch: pytest.MonkeyPatch, no_decryption: None
) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic")
        grant_for(monkeypatch, cid, BASIC)
        source = await load_connection_source(
            conn, SCRATCH, cid, settings(connection_private_hosts="wfs.example.org")
        )
    assert source.address == ADDRESS
    assert source.auth == UpstreamAuth(
        "basic", HOST, username="reader", password=PASSWORD, https_only=True
    )
    # The password, and the credentials as the Authorization header carries them.
    assert source.secrets == [
        PASSWORD,
        base64.b64encode(f"reader:{PASSWORD}".encode()).decode(),
    ]
    assert source.private_hosts == frozenset({"wfs.example.org"})


@pytest.mark.integration
async def test_load_source_with_a_key_in_a_header(
    monkeypatch: pytest.MonkeyPatch, no_decryption: None
) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(
            conn,
            auth_kind="api_key",
            config={"api_key_in": "header", "api_key_name": "X-Key"},
        )
        grant_for(monkeypatch, cid, SignIn(auth_kind="api_key", key="k-123456", **SEAL))
        source = await load_connection_source(conn, SCRATCH, cid, settings())
    # Where the key goes is the connection's stored placement.
    assert source.auth == UpstreamAuth(
        "api_key",
        HOST,
        key="k-123456",
        key_in="header",
        key_name="X-Key",
        https_only=True,
    )
    assert source.secrets == ["k-123456"]


@pytest.mark.integration
async def test_load_source_without_sign_in(no_decryption: None) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn)
        # No grant is needed to read a connection without a sign-in.
        source = await load_connection_source(conn, SCRATCH, cid, settings())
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
async def test_load_source_without_a_grant_refused() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic")
        with pytest.raises(GrantMissing):
            await load_connection_source(conn, SCRATCH, cid, settings())


@pytest.mark.integration
async def test_load_source_with_a_grant_for_another_connection_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic")
        other = await add_connection(conn, auth_kind="basic")
        grant_for(monkeypatch, other, BASIC)
        with pytest.raises(GrantRefused, match="another connection"):
            await load_connection_source(conn, SCRATCH, cid, settings())


@pytest.mark.integration
@pytest.mark.parametrize(
    "signin",
    [None, SignIn(auth_kind="api_key", key="k-1", **SEAL)],
    ids=["grant without a sign-in", "another kind of sign-in"],
)
async def test_load_source_sign_in_not_in_the_grant(
    monkeypatch: pytest.MonkeyPatch, signin: SignIn | None
) -> None:
    """The copy would otherwise run unsigned, or with the wrong sign-in."""
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic")
        grant_for(monkeypatch, cid, signin)
        with pytest.raises(ValueError) as refused:
            await load_connection_source(conn, SCRATCH, cid, settings())
    assert str(refused.value) == "The connection's sign-in cannot be read"


@pytest.mark.integration
async def test_load_source_of_another_kind_refused() -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, kind="wms")
        with pytest.raises(ValueError, match="Only a WFS connection"):
            await load_connection_source(conn, SCRATCH, cid, settings())


# An OGC service's child resolves its sign-in, key placement and trash
# state through its parent (spec 7.2); its own columns are never read.

CHILD_ADDRESS = "https://geo.example.org/geobasis/ows?SERVICE=WFS"


async def ogc_entry(
    conn: asyncpg.Connection, *, auth_kind: str, config: dict[str, Any]
) -> tuple[str, str]:
    parent = await add_connection(conn, kind="ogc", auth_kind=auth_kind, config=config)
    # The child's own columns say otherwise: none of them may be read.
    child = await add_connection(
        conn,
        kind="wfs",
        parent_id=parent,
        address=CHILD_ADDRESS,
        auth_kind="none",
        config={"api_key_in": "query", "api_key_name": "child-name"},
    )
    return parent, child


@pytest.mark.integration
async def test_child_source_uses_parent_signin(
    monkeypatch: pytest.MonkeyPatch, no_decryption: None
) -> None:
    async with scratch_db() as conn:
        _, child = await ogc_entry(
            conn,
            auth_kind="api_key",
            config={"api_key_in": "header", "api_key_name": "X-Key"},
        )
        grant_for(monkeypatch, child, SignIn(auth_kind="api_key", key="k-777", **SEAL))
        source = await load_connection_source(conn, SCRATCH, child, settings())
    assert source.address == CHILD_ADDRESS
    assert source.auth == UpstreamAuth(
        "api_key",
        HOST,
        key="k-777",
        key_in="header",
        key_name="X-Key",
        https_only=True,
    )


@pytest.mark.integration
async def test_child_source_with_a_grant_for_its_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grant may name the entry (the parent): its sign-in is the one
    every child uses."""
    async with scratch_db() as conn:
        parent, child = await ogc_entry(conn, auth_kind="basic", config={})
        grant_for(monkeypatch, parent, BASIC)
        source = await load_connection_source(conn, SCRATCH, child, settings())
        other_parent, _ = await ogc_entry(conn, auth_kind="basic", config={})
        grant_for(monkeypatch, other_parent, BASIC)
        with pytest.raises(GrantRefused):
            await load_connection_source(conn, SCRATCH, child, settings())
    assert source.auth == UpstreamAuth(
        "basic", HOST, username="reader", password=PASSWORD, https_only=True
    )


@pytest.mark.integration
async def test_child_of_a_trashed_parent_refused() -> None:
    async with scratch_db() as conn:
        _, child = await ogc_entry(conn, auth_kind="none", config={})
        await conn.execute(
            f"UPDATE {SCRATCH}.connection SET deleted_at = now() "
            "WHERE id = (SELECT parent_id FROM "
            f"{SCRATCH}.connection WHERE id = $1)",
            uuid.UUID(child),
        )
        with pytest.raises(ValueError, match="^Connection not found$"):
            await load_connection_source(conn, SCRATCH, child, settings())


@pytest.mark.integration
async def test_the_parent_itself_is_no_wfs() -> None:
    async with scratch_db() as conn:
        parent, _ = await ogc_entry(conn, auth_kind="none", config={})
        with pytest.raises(ValueError, match="Only a WFS connection"):
            await load_connection_source(conn, SCRATCH, parent, settings())


# The grant seals the hosts a sign-in may go to (spec 9.4): a connection
# whose address names another host, or plain http under an https seal, is
# refused before any request, whatever its row says.


@pytest.mark.integration
@pytest.mark.parametrize(
    "address",
    [
        "https://elsewhere.example.org/wfs",
        "https://geo.example.org.elsewhere.example.org/wfs",
        "https://reader@elsewhere.example.org/wfs",
    ],
)
async def test_source_on_a_host_outside_the_seal_refused(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic", address=address)
        grant_for(monkeypatch, cid, BASIC)
        with pytest.raises(GrantRefused) as refused:
            await load_connection_source(conn, SCRATCH, cid, settings())
    assert str(refused.value) == "The grant is for another host"


@pytest.mark.integration
async def test_source_over_http_under_an_https_seal_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A downgrade: the seal says https, the address is http, even to a host
    the administrator lists for plain http."""
    async with scratch_db() as conn:
        cid = await add_connection(
            conn, auth_kind="basic", address="http://geo.example.org/wfs"
        )
        grant_for(monkeypatch, cid, BASIC)
        with pytest.raises(GrantRefused) as refused:
            await load_connection_source(
                conn, SCRATCH, cid, settings(connection_private_hosts=HOST)
            )
    assert str(refused.value) == ("The grant's sign-in may not be sent over plain http")


@pytest.mark.integration
async def test_http_child_under_an_https_entry_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The child's host is sealed, its scheme is not: the message says so."""
    async with scratch_db() as conn:
        parent = await add_connection(conn, kind="ogc", auth_kind="basic")
        child = await add_connection(
            conn, kind="wfs", parent_id=parent, address="http://geo.example.org/ows"
        )
        grant_for(monkeypatch, parent, BASIC)
        with pytest.raises(GrantRefused) as refused:
            await load_connection_source(conn, SCRATCH, child, settings())
    assert str(refused.value) == ("The grant's sign-in may not be sent over plain http")


@pytest.mark.integration
async def test_source_over_http_under_an_http_seal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sign-in saved for an http address on a listed host stays usable."""
    async with scratch_db() as conn:
        cid = await add_connection(
            conn, auth_kind="basic", address="http://geo.example.org/wfs"
        )
        signin = BASIC.model_copy(update={"https_only": False})
        grant_for(monkeypatch, cid, signin)
        source = await load_connection_source(
            conn, SCRATCH, cid, settings(connection_private_hosts=HOST)
        )
    assert source.auth.https_only is False


@pytest.mark.integration
async def test_child_on_an_offer_host_in_the_seal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child on a host the parent's offers name: processes sealed that
    host into the grant, so the child's address passes."""
    async with scratch_db() as conn:
        parent = await add_connection(conn, kind="ogc", auth_kind="basic")
        child = await add_connection(
            conn,
            kind="wfs",
            parent_id=parent,
            address="https://features.example.org/ows",
        )
        signin = BASIC.model_copy(update={"hosts": ("features.example.org",)})
        grant_for(monkeypatch, child, signin)
        source = await load_connection_source(conn, SCRATCH, child, settings())
        grant_for(monkeypatch, child, BASIC)
        with pytest.raises(GrantRefused, match="another host"):
            await load_connection_source(conn, SCRATCH, child, settings())
    assert source.auth.host == "features.example.org"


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
async def test_load_layer_source_reads_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with scratch_db() as conn:
        cid = await add_connection(conn, auth_kind="basic")
        grant_for(monkeypatch, cid, BASIC)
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


async def test_load_description_stops_mid_round_past_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goatlib.connections.inspect import NeedDocuments

    asked = [f"{ADDRESS}?REQUEST=GetCapabilities&n={n}" for n in range(3)]
    monkeypatch.setattr(
        source_module, "inspect_step", lambda *a, **k: NeedDocuments(urls=asked)
    )
    monkeypatch.setattr(source_module, "INSPECT_MAX_BYTES", 1)
    upstream = Upstream()
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    try:
        with pytest.raises(ServiceRefused) as refused:
            await load_description(client, basic_source())
    finally:
        await client.aclose()
    assert refused.value.reason == "document_refused"
    # The first document passed the budget: the rest of the round was not read.
    assert len(upstream.requests) == 1
