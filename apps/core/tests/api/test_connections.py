"""Saved connections in core: create, read, list, rename, trash, pins, recent
use and the status a browser reports (connections spec sections 6 to 8).

The sign-in is typed once and never comes back: no response, no 422 and no
log line carries the password, the key or its SecretBox token. The address
and sign-in rules live in one function (`prepare_source`), which an address
change runs again.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.organization import Organization
from core.db.models.space import Space, SpaceDefaultRole, SpaceKind
from core.db.models.team import Team
from core.db.models.user import User
from core.db.seed_roles import RESOURCES_PERMISSIONS
from core.endpoints.v2 import connection as connection_routes
from core.main import request_validation_exception_handler
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from goatlib.secrets import SecretBox
from httpx import AsyncClient
from jose import jwt
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection
from tests.unit.test_route_authorization_inventory import ROUTES as APP_ROUTES

# The authorization fixtures (seeded roles, users, teams, spaces, real
# tokens), made visible to pytest in this module.
authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
make_team = authz_fixtures.make_team
make_space = authz_fixtures.make_space
auth_on = authz_fixtures.auth_on

API = settings.API_V2_STR
URL = f"{API}/connection"
S = settings.SCHEMA
PASSWORD = "pw-s3cr3t"

#: The routes this file covers, exactly as seeded (seed_roles.RESOURCES_PERMISSIONS).
ROUTES_HERE = {
    ("POST", "connection"),
    ("GET", "connection"),
    ("GET", "connection/{connection_id}"),
    ("PATCH", "connection/{connection_id}"),
    ("DELETE", "connection/{connection_id}"),
    ("GET", "connection/{connection_id}/usage"),
    ("PUT", "connection/{connection_id}/pin"),
    ("POST", "connection/{connection_id}/used"),
    ("POST", "connection/{connection_id}/status"),
}


@pytest.fixture(autouse=True)
def secrets_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """A fresh Fernet key for every test, and no private hosts."""
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(key))
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "")
    return key


@pytest.fixture
async def space_id(db_session: AsyncSession, fixture_create_user: UUID) -> UUID:
    """The default user's personal space (its home folder comes with the user)."""
    space = await crud_space.ensure_personal(db_session, fixture_create_user)
    assert space.id is not None
    return space.id


def _host() -> str:
    """A host of its own per test: rows of earlier tests never match."""
    return f"geo-{uuid4().hex[:8]}.example.org"


def _body(space_id: UUID, **overrides: Any) -> dict[str, Any]:
    return {
        "name": "Geodata",
        "kind": "wms",
        "url": f"https://{_host()}/wms",
        "space_id": str(space_id),
        "delivery": "browser",
        **overrides,
    }


def _basic(space_id: UUID, **overrides: Any) -> dict[str, Any]:
    return _body(
        space_id,
        auth_kind="basic",
        secret={"username": "ann", "password": PASSWORD},
        **overrides,
    )


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


async def _row(db: AsyncSession, connection_id: str | UUID) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection WHERE id = :id"),
            {"id": connection_id},
        )
    ).one()


async def _home(db: AsyncSession, space_id: UUID) -> UUID | None:
    return (
        await db.execute(
            text(
                f"SELECT id FROM {S}.folder WHERE space_id = :s AND parent_id IS NULL "
                "AND name = 'home' AND deleted_at IS NULL"
            ),
            {"s": space_id},
        )
    ).scalar_one_or_none()


async def _give_org_role(db: AsyncSession, user_id: UUID, role_id: UUID) -> None:
    await db.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": user_id, "r": role_id},
    )


async def _org_space(db: AsyncSession, org: Organization) -> UUID:
    space_id: UUID = (
        await db.execute(
            text(
                f"SELECT id FROM {S}.space WHERE kind = 'organization' "
                "AND organization_id = :o"
            ),
            {"o": org.id},
        )
    ).scalar_one()
    return space_id


# --- create ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_basic_hides_secret(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID, secrets_key: str
) -> None:
    r = await client.post(URL, json=_basic(space_id))
    assert r.status_code == 201, r.text
    assert r.json()["delivery"] == "server"
    assert r.json()["secret_hint"] == {"username": "ann"}
    assert PASSWORD not in r.text and "secret_encrypted" not in r.text

    row = await _row(db_session, r.json()["id"])
    assert SecretBox([secrets_key]).decrypt(row.secret_encrypted) == {
        "username": "ann",
        "password": PASSWORD,
    }
    assert row.space_id == space_id
    assert row.folder_id == await _home(db_session, space_id)
    assert row.status == "unknown"


#: Each sign-in kind: what is sent at create, and what a later apply sends instead.
SIGN_INS = {
    "basic": (
        {"username": "ann", "password": PASSWORD},
        {"username": "ann", "password": "pw-n3w-s3cr3t"},
    ),
    "api_key": ({"key": "k-s3cr3t-5678"}, {"key": "k-n3w-s3cr3t-9012"}),
}


@pytest.mark.parametrize("auth_kind", sorted(SIGN_INS))
@pytest.mark.asyncio
async def test_every_route_never_returns_secret(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID, auth_kind: str
) -> None:
    """Every route that answers about a connection, for each sign-in kind:
    no answer carries the secret typed at create or at an apply, nor the
    stored token. The status report of a server delivered connection is
    refused, and its refusal is checked too."""
    first, second = SIGN_INS[auth_kind]
    created = await client.post(
        URL, json=_body(space_id, auth_kind=auth_kind, secret=first)
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    token = (await _row(db_session, cid)).secret_encrypted
    assert token

    responses = [
        (created, 201),
        (await client.get(f"{URL}/{cid}"), 200),
        (await client.get(URL), 200),
        (
            await client.get(URL, params={"kind": "wms", "url": created.json()["url"]}),
            200,
        ),
        (await client.patch(f"{URL}/{cid}", json={"name": "Renamed"}), 200),
        (await client.get(f"{URL}/{cid}/usage"), 200),
        (await client.get(f"{URL}/{cid}/layers"), 200),
        (await client.get(f"{URL}/{cid}/share"), 200),
        (await client.put(f"{URL}/{cid}/pin", json={"pinned": True}), 204),
        (await client.post(f"{URL}/{cid}/used"), 204),
        (await client.post(f"{URL}/{cid}/status", json={"status": "ok"}), 409),
    ]
    feed = await client.get(f"{API}/content", params={"space_id": str(space_id)})
    assert cid in {item["id"] for item in feed.json()["items"]}, feed.text
    responses.append((feed, 200))
    applied = await client.post(
        f"{URL}/{cid}/apply", json={"auth_kind": auth_kind, "secret": second}
    )
    responses.append((applied, 200))
    new_token = (await _row(db_session, cid)).secret_encrypted
    assert new_token and new_token != token
    responses.append((await client.delete(f"{URL}/{cid}"), 204))
    trash = await client.get(f"{API}/content/trash", params={"space_id": str(space_id)})
    assert cid in {item["id"] for item in trash.json()}, trash.text
    responses.append((trash, 200))

    secrets = [*first.values(), *second.values(), token, new_token]
    for response, expected in responses:
        assert response.status_code == expected, response.text
        for secret in secrets:
            if secret != "ann":
                assert secret not in response.text, response.request.url
        assert "secret_encrypted" not in response.text


@pytest.mark.asyncio
async def test_reads_never_carry_the_stored_description(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID
) -> None:
    created = await client.post(URL, json=_body(space_id))
    cid = created.json()["id"]
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET service_description = CAST(:d AS jsonb), "
            "described_at = now() WHERE id = :id"
        ),
        {"d": '{"title": "stored-marker", "layers": []}', "id": cid},
    )
    await db_session.commit()

    for response in (
        await client.get(f"{URL}/{cid}"),
        await client.get(URL),
        await client.patch(f"{URL}/{cid}", json={"name": "Renamed"}),
    ):
        assert response.status_code == 200, response.text
        assert "stored-marker" not in response.text
        assert "service_description" not in response.text
    read = (await client.get(f"{URL}/{cid}")).json()
    assert read["described_at"] is not None


@pytest.mark.asyncio
async def test_viewer_has_no_hint(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """In the organization's space (viewer default) a member reads the
    connection without `secret_hint`; the space's admin sees it."""
    org = await make_org()
    admin, member = await make_user(org.id), await make_user(org.id)
    await _give_org_role(db_session, admin.id, roles["organization-owner"])
    space_id = await _org_space(db_session, org)
    home = await crud_space.ensure_root_folder(db_session, space_id)
    cid = await insert_connection(
        db_session,
        space_id,
        home,
        admin.id,
        auth_kind="basic",
        delivery="server",
        secret_encrypted="token",
        secret_hint={"username": "ann"},
    )
    await db_session.commit()

    as_member = await client.get(f"{URL}/{cid}", headers=_as(member.id))
    assert as_member.status_code == 200, as_member.text
    assert as_member.json()["my_role"] == "viewer"
    assert as_member.json()["secret_hint"] is None
    listed = await client.get(URL, headers=_as(member.id))
    [item] = [i for i in listed.json()["items"] if i["id"] == str(cid)]
    assert item["secret_hint"] is None

    as_admin = await client.get(f"{URL}/{cid}", headers=_as(admin.id))
    assert as_admin.json()["my_role"] == "owner"
    assert as_admin.json()["secret_hint"] == {"username": "ann"}


@pytest.mark.asyncio
async def test_api_key_query_param_stripped(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID, secrets_key: str
) -> None:
    template = f"https://t-{uuid4().hex[:8]}.example.org/{{z}}/{{x}}/{{y}}.png"
    r = await client.post(
        URL,
        json=_body(
            space_id,
            kind="xyz",
            url=f"{template}?apikey=k-secret-1234&x=1",
            auth_kind="api_key",
            secret={"key": "k-secret-1234"},
        ),
    )
    assert r.status_code == 201, r.text
    assert r.json()["url"] == f"{template}?x=1"
    assert r.json()["secret_hint"] == {"key_last4": "1234"}
    assert r.json()["delivery"] == "server"
    assert "k-secret-1234" not in r.text
    row = await _row(db_session, r.json()["id"])
    assert row.url == f"{template}?x=1"
    assert SecretBox([secrets_key]).decrypt(row.secret_encrypted) == {
        "key": "k-secret-1234"
    }


@pytest.mark.asyncio
async def test_short_key_gets_no_last_four(client: AsyncClient, space_id: UUID) -> None:
    """For a key this short the last four characters are most of it."""
    r = await client.post(
        URL,
        json=_body(space_id, auth_kind="api_key", secret={"key": "k-zq9w"}),
    )
    assert r.status_code == 201, r.text
    assert r.json()["secret_hint"] == {}
    assert "zq9w" not in r.text


@pytest.mark.parametrize("name", ["", " ", "api key", "x" * 65, "k=v", "a\u00e9"])
@pytest.mark.asyncio
async def test_key_parameter_name_must_be_a_token(
    client: AsyncClient, space_id: UUID, name: str
) -> None:
    """The name a key travels under, as a query parameter or a header, is an
    HTTP token of 1 to 64 characters (an empty one would strip empty
    segments from the address)."""
    r = await client.post(
        URL,
        json=_body(
            space_id,
            url=f"https://{_host()}/wms?a=1&&=x",
            auth_kind="api_key",
            secret={"key": "k-secret-1234"},
            config={"api_key_in": "query", "api_key_name": name},
        ),
    )
    assert r.status_code == 422, r.text
    assert "k-secret-1234" not in r.text


@pytest.mark.asyncio
async def test_config_is_bounded(client: AsyncClient, space_id: UUID) -> None:
    r = await client.post(URL, json=_body(space_id, config={"notes": "n" * 5000}))
    assert r.status_code == 422, r.text
    assert "nnnn" not in r.text
    small = await client.post(
        URL, json=_body(space_id, config={"version": "1.3.0", "layer_count": 3})
    )
    assert small.status_code == 201, small.text


#: A control character in each typed value that reaches the database. Postgres
#: refuses NUL, and its error would quote the bound values (address, token).
CONTROL_CHARACTER_BODIES: dict[str, dict[str, Any]] = {
    "name": {"name": "Geo\u0000marker"},
    "url": {"url": "https://geo.example.org/wms?a=\u0000marker"},
    "username": {
        "auth_kind": "basic",
        "secret": {"username": "ann\u0000marker", "password": PASSWORD},
    },
    "password": {
        "auth_kind": "basic",
        "secret": {"username": "ann", "password": "pw\u0000marker"},
    },
    "key": {"auth_kind": "api_key", "secret": {"key": "k-secret\u0000marker"}},
    "api_key_name": {
        "auth_kind": "api_key",
        "secret": {"key": "k-secret-1234"},
        "config": {"api_key_name": "apikey\u0000marker"},
    },
    "config title": {"config": {"title": "Geo\u0000marker"}},
    "config extra": {"config": {"notes": ["ok", {"deep": "x\u0000marker"}]}},
    "config extra key": {"config": {"bad\u0001marker": 1}},
    "other control character": {"name": "Geo\u001bmarker"},
    "DEL": {"name": "Geo\u007fmarker"},
}


@pytest.mark.parametrize("field", list(CONTROL_CHARACTER_BODIES))
@pytest.mark.asyncio
async def test_control_characters_refused(
    client: AsyncClient, space_id: UUID, field: str
) -> None:
    r = await client.post(URL, json=_body(space_id, **CONTROL_CHARACTER_BODIES[field]))
    assert r.status_code == 422, r.text
    assert "marker" not in r.text and PASSWORD not in r.text
    assert "k-secret" not in r.text


@pytest.mark.asyncio
async def test_control_characters_refused_in_rename_status_and_search(
    client: AsyncClient, space_id: UUID
) -> None:
    cid = (await client.post(URL, json=_body(space_id))).json()["id"]
    renamed = await client.patch(f"{URL}/{cid}", json={"name": "Geo\u0000marker"})
    assert renamed.status_code == 422, renamed.text
    reported = await client.post(
        f"{URL}/{cid}/status", json={"status": "failed", "detail": "x\u0000marker"}
    )
    assert reported.status_code == 422, reported.text
    for search in ("geo\u0000marker", "geo\nmarker"):
        searched = await client.get(URL, params={"search": search})
        assert searched.status_code == 422, searched.text
        assert "marker" not in searched.text


@pytest.mark.parametrize(
    "address",
    [
        # Left inside another parameter's value, as typed.
        "https://{host}/wms?apikey=k%2Fs3cret%2B1234&state=k/s3cret+1234",
        # Percent-encoded there, upper and lower case escapes.
        "https://{host}/wms?apikey=k&next=https%3A%2F%2Fa.example.org%2F%3Fk%3Dk%2Fs3cret%2B1234",
        "https://{host}/wms?next=k%2fs3cret%2b1234",
        # In the path.
        "https://{host}/k/s3cret+1234/wms",
    ],
)
@pytest.mark.asyncio
async def test_key_left_in_the_address_refused(
    client: AsyncClient, space_id: UUID, address: str
) -> None:
    """Ruling P3: after the key parameter is stripped, the address must not
    carry the key anywhere else, raw or percent-encoded."""
    for api_key_in in ("query", "header"):
        r = await client.post(
            URL,
            json=_body(
                space_id,
                url=address.format(host=_host()),
                auth_kind="api_key",
                secret={"key": "k/s3cret+1234"},
                config={"api_key_in": api_key_in},
            ),
        )
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "Remove the key from the address"
        assert "s3cret" not in r.text


@pytest.mark.asyncio
async def test_url_kept_as_typed_and_scheme_checked(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID
) -> None:
    for bad in (
        "ftp://geo.example.org/wms",
        "https:///wms",
        "geo.example.org/wms",
        "https://geo.example.org:port-9/wms",
        "https://[::1/wms",
        "https://geo.example.org/" + "a" * 4096,
    ):
        r = await client.post(URL, json=_body(space_id, url=bad))
        assert r.status_code == 422, (bad, r.text)
        assert "port-9" not in r.text and "::1" not in r.text

    template = f"https://t-{uuid4().hex[:8]}.example.org/{{z}}/{{x}}/{{y}}.png"
    r = await client.post(URL, json=_body(space_id, kind="xyz", url=template))
    assert r.status_code == 201, r.text
    assert r.json()["url"] == template
    assert (await _row(db_session, r.json()["id"])).url == template


@pytest.mark.asyncio
async def test_http_sign_in_refused_unless_private_host(
    client: AsyncClient, space_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = _basic(space_id, url="http://geo.example.org/wms")
    r = await client.post(URL, json=body)
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "A sign-in needs an https address"

    # Style's RASTER_PRIVATE_HOSTS is never read (call 72):
    # test_connection_settings.py checks the setting itself.

    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "Geo.example.org")
    r = await client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_private_host_with_subdomain_placeholder(
    client: AsyncClient, space_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling P5: an XYZ template's `{s}` is compared as the single template
    gets it ("a"), so an allowlisted intranet host works with it too."""
    body = _basic(
        space_id, kind="xyz", url="http://{s}.tiles.example.org/{z}/{x}/{y}.png"
    )
    assert (await client.post(URL, json=body)).status_code == 400
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "a.tiles.example.org")
    r = await client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["url"] == "http://{s}.tiles.example.org/{z}/{x}/{y}.png"


@pytest.mark.asyncio
async def test_private_host_with_subdomain_list(
    client: AsyncClient, space_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `{switch:...}` list is read and compared as its first entry, the
    host the gateway requests and signs in to (`one_subdomain`), and the
    address is kept as typed."""
    url = "http://{switch:t0,t1}.tiles.example.org/{z}/{x}/{-y}.png"
    body = _basic(space_id, kind="xyz", url=url)
    assert (await client.post(URL, json=body)).status_code == 400
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "t1.tiles.example.org")
    assert (await client.post(URL, json=body)).status_code == 400
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "t0.tiles.example.org")
    r = await client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["url"] == url


@pytest.mark.asyncio
async def test_cog_with_sign_in_refused(client: AsyncClient, space_id: UUID) -> None:
    r = await client.post(
        URL, json=_basic(space_id, kind="cog", url=f"https://{_host()}/a.tif")
    )
    assert r.status_code == 400, r.text
    assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_secret_without_key_refused(
    client: AsyncClient, space_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(""))
    r = await client.post(URL, json=_basic(space_id))
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "Sign-in needs a secrets key on this server"

    # The gateway signs its URLs with a key derived from it: no server
    # delivery without it, even without a sign-in.
    r = await client.post(URL, json=_body(space_id, delivery="server"))
    assert r.status_code == 400, r.text
    # A browser delivered connection without sign-in needs no key.
    assert (await client.post(URL, json=_body(space_id))).status_code == 201


@pytest.mark.asyncio
async def test_incomplete_sign_in_refused(client: AsyncClient, space_id: UUID) -> None:
    for auth_kind, secret in (
        ("basic", None),
        ("basic", {"username": "ann"}),
        ("basic", {"username": " ", "password": PASSWORD}),
        ("api_key", None),
        ("api_key", {"key": ""}),
    ):
        r = await client.post(
            URL, json=_body(space_id, auth_kind=auth_kind, secret=secret)
        )
        assert r.status_code == 400, (auth_kind, secret, r.text)
        assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_secret_without_sign_in_refused(
    client: AsyncClient, space_id: UUID
) -> None:
    """A secret sent with `auth_kind: "none"` is refused, not dropped."""
    r = await client.post(
        URL, json=_body(space_id, secret={"username": "ann", "password": PASSWORD})
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "A secret needs a sign-in kind"
    assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_userinfo_in_url_refused(client: AsyncClient, space_id: UUID) -> None:
    r = await client.post(
        URL, json=_body(space_id, url="https://u:p@geo.example.org/wms")
    )
    assert r.status_code == 400, r.text
    assert "p@" not in r.text and "u:p" not in r.text


@pytest.mark.asyncio
async def test_missing_field_does_not_echo_password(
    client: AsyncClient, space_id: UUID
) -> None:
    """Review Focus 2: FastAPI puts the whole body into a missing-field error's
    `input`; under /connection the 422 drops `input` and `ctx`."""
    body = _basic(space_id)
    del body["kind"]
    for bad in (body, {**_basic(space_id), "name": "n" * 256}):
        r = await client.post(URL, json=bad)
        assert r.status_code == 422, r.text
        assert PASSWORD not in r.text
        for error in r.json()["detail"]:
            assert {"loc", "msg", "type"} <= set(error)
            assert "input" not in error and "ctx" not in error

    # Other routes keep FastAPI's default 422.
    other = await client.post(f"{API}/folder", json={})
    assert other.status_code == 422
    assert "input" in other.json()["detail"][0]


@pytest.mark.asyncio
async def test_validation_handler_strips_input_under_root_path() -> None:
    """Behind a proxy that mounts core under a root path, the request's path
    carries that prefix: the handler compares the path without it."""
    errors = [
        {
            "type": "missing",
            "loc": ("body", "kind"),
            "msg": "Field required",
            "input": {"password": PASSWORD},
            "ctx": {"error": PASSWORD},
        }
    ]

    def request(path: str, root_path: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": path,
                "root_path": root_path,
                "headers": [],
                "query_string": b"",
            }
        )

    for path, root_path in (
        (URL, ""),
        (f"/core{URL}", "/core"),
        (f"/core{URL}/{uuid4()}/status", "/core"),
    ):
        response = await request_validation_exception_handler(
            request(path, root_path), RequestValidationError(errors)
        )
        assert response.status_code == 422
        assert PASSWORD.encode() not in response.body
        assert b"Field required" in response.body
    # Any other route keeps FastAPI's own answer, root path or not.
    for path, root_path in ((f"{API}/folder", ""), (f"/core{API}/folder", "/core")):
        response = await request_validation_exception_handler(
            request(path, root_path), RequestValidationError(errors)
        )
        assert PASSWORD.encode() in response.body


# --- reads and lists ---------------------------------------------------------


@pytest.mark.asyncio
async def test_duplicate_lookup(client: AsyncClient, space_id: UUID) -> None:
    host = _host()
    created = await client.post(URL, json=_body(space_id, url=f"https://{host}/wms"))
    assert created.status_code == 201, created.text
    upper = host.upper()
    r = await client.get(
        URL,
        params={"kind": "wms", "url": f"HTTPS://{upper}:443/wms?SERVICE=WMS"},
    )
    assert r.status_code == 200, r.text
    assert [i["id"] for i in r.json()["items"]] == [created.json()["id"]]
    assert r.json()["items"][0]["host"] == host

    other_kind = await client.get(
        URL, params={"kind": "wfs", "url": f"https://{host}/wms"}
    )
    assert other_kind.json()["items"] == []


@pytest.mark.asyncio
async def test_duplicate_lookup_ignores_key_parameters(
    client: AsyncClient, space_id: UUID
) -> None:
    """Key parameters (goatlib's KEY_PARAM_NAMES) are left out on both sides,
    so the web can look an address up without its key and the key never
    reaches an access log."""
    host = _host()
    stored = f"https://{host}/wms?map=/maps/a.map&apikey=abc"
    created = await client.post(URL, json=_body(space_id, url=stored))
    assert created.status_code == 201, created.text
    assert created.json()["url"] == stored

    for lookup in (
        f"https://{host}/wms?map=/maps/a.map",
        f"https://{host}/wms?apikey=other&map=/maps/a.map",
        f"https://{host}/wms?map=/maps/a.map&X-Amz-Signature=s&SERVICE=WMS",
    ):
        r = await client.get(URL, params={"kind": "wms", "url": lookup})
        assert r.status_code == 200, r.text
        assert [i["id"] for i in r.json()["items"]] == [created.json()["id"]], lookup

    # Every other parameter still counts.
    other_map = await client.get(
        URL, params={"kind": "wms", "url": f"https://{host}/wms?map=/maps/b.map"}
    )
    assert other_map.json()["items"] == []


@pytest.mark.asyncio
async def test_duplicate_lookup_of_an_unreadable_address(
    client: AsyncClient, space_id: UUID
) -> None:
    await client.post(URL, json=_body(space_id))
    for address in ("https://[::1/wms", "https://geo.example.org:port/wms", "nonsense"):
        r = await client.get(URL, params={"kind": "wms", "url": address})
        assert r.status_code == 200, r.text
        assert r.json()["items"] == []


@pytest.mark.asyncio
async def test_reads_name_the_space_a_connection_lives_in(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """Every read says which space a connection lives in, so a reader can
    tell someone else's from their own: its kind and owner, the person of a
    personal space or the team's or organisation's name. The duplicate
    lookup (`url=`) finds one shared with the caller and names its owner,
    for the new connection's hint; a connection the caller cannot read is
    not listed, so nobody learns its owner."""
    org = await make_org()
    reader, owner = await make_user(org.id), await make_user(org.id)
    await db_session.execute(
        text(f'UPDATE {S}."user" SET firstname = :f, lastname = :l WHERE id = :id'),
        {"f": "Lena", "l": "Schmidt", "id": owner.id},
    )
    team = await make_team(reader, org=org)
    team_space = await make_space(SpaceKind.team, team=team)
    assert team_space.id is not None
    owner_space = await _personal_space(db_session, owner)
    url = f"https://{_host()}/wms"
    own = await insert_connection(
        db_session, await _personal_space(db_session, reader), None, reader.id, url=url
    )
    granted = await insert_connection(db_session, owner_space, None, owner.id, url=url)
    hidden = await insert_connection(db_session, owner_space, None, owner.id, url=url)
    in_team = await insert_connection(
        db_session, team_space.id, None, owner.id, url=url
    )
    in_org = await insert_connection(
        db_session, await _org_space(db_session, org), None, owner.id, url=url
    )
    gallery = await insert_connection(
        db_session, None, None, None, url=url, gallery_id=f"g-{uuid4().hex[:8]}"
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, grantee_type, "
            "grantee_id, role_id) VALUES ('connection', :r, 'organization', :o, :role)"
        ),
        {"r": granted, "o": org.id, "role": roles["connection-viewer"]},
    )
    await db_session.commit()

    r = await client.get(
        URL, params={"kind": "wms", "url": url}, headers=_as(reader.id)
    )
    assert r.status_code == 200, r.text
    assert {i["id"]: (i["space_kind"], i["space_name"]) for i in r.json()["items"]} == {
        str(own): ("personal", "Authz Test"),
        str(granted): ("personal", "Lena Schmidt"),
        str(in_team): ("team", team.name),
        str(in_org): ("organization", org.name),
    }
    assert str(hidden) not in r.text

    one = await client.get(f"{URL}/{granted}", headers=_as(reader.id))
    assert (one.json()["space_kind"], one.json()["space_name"]) == (
        "personal",
        "Lena Schmidt",
    )
    # A gallery connection has no space, so no owner.
    no_space = await client.get(f"{URL}/{gallery}", headers=_as(reader.id))
    assert no_space.status_code == 200, no_space.text
    assert (no_space.json()["space_kind"], no_space.json()["space_name"]) == (
        None,
        None,
    )
    # Someone who cannot read it learns nothing, its owner included.
    stranger = await make_user()
    await db_session.commit()
    refused = await client.get(f"{URL}/{hidden}", headers=_as(stranger.id))
    assert refused.status_code == 404
    assert "Schmidt" not in refused.text


@pytest.mark.asyncio
async def test_list_scopes_search_and_failing(
    client: AsyncClient,
    db_session: AsyncSession,
    space_id: UUID,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """`mine`: connections in the caller's own spaces; `shared`: the ones only
    a grant reaches, as the feed's "shared with me"; `failing` counts the
    listed connections that are failed or need a sign-in."""
    marker = uuid4().hex[:8]
    mine = await client.post(URL, json=_body(space_id, name=f"Mine {marker}"))
    assert mine.status_code == 201, mine.text
    await db_session.execute(
        text(f"UPDATE {S}.connection SET status = 'needs_sign_in' WHERE id = :id"),
        {"id": mine.json()["id"]},
    )

    other = await make_user()
    other_space = await _personal_space(db_session, other)
    shared_id = await insert_connection(
        db_session,
        other_space,
        None,
        other.id,
        name=f"Shared {marker}",
        status="failed",
    )
    hidden_id = await insert_connection(
        db_session, other_space, None, other.id, name=f"Hidden {marker}"
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, grantee_type, "
            "grantee_id, role_id) VALUES ('connection', :r, 'user', :u, :role)"
        ),
        {
            "r": shared_id,
            "u": settings.DEFAULT_USER_ID,
            "role": roles["connection-viewer"],
        },
    )
    await db_session.commit()

    async def ids(**params: str) -> tuple[list[str], int]:
        r = await client.get(URL, params={"search": marker, **params})
        assert r.status_code == 200, r.text
        return sorted(i["id"] for i in r.json()["items"]), r.json()["failing"]

    assert await ids() == (sorted([mine.json()["id"], str(shared_id)]), 2)
    assert await ids(scope="mine") == ([mine.json()["id"]], 1)
    assert await ids(scope="shared") == ([str(shared_id)], 1)
    assert str(hidden_id) not in (await ids())[0]
    # Search covers the address too.
    by_host = await client.get(URL, params={"search": mine.json()["host"]})
    assert [i["id"] for i in by_host.json()["items"]] == [mine.json()["id"]]


@pytest.mark.asyncio
async def test_search_takes_wildcards_literally(
    client: AsyncClient, space_id: UUID
) -> None:
    marker = uuid4().hex[:8]
    ids = {}
    for name in (f"A {marker}% x", f"B {marker}zz", f"C {marker}_y"):
        r = await client.post(URL, json=_body(space_id, name=name))
        ids[name[0]] = r.json()["id"]

    async def found(search: str) -> list[str]:
        r = await client.get(URL, params={"search": search})
        assert r.status_code == 200, r.text
        return [i["id"] for i in r.json()["items"]]

    assert await found(f"{marker}%") == [ids["A"]]
    assert await found(f"{marker}_") == [ids["C"]]
    assert sorted(await found(marker)) == sorted(ids.values())


@pytest.mark.asyncio
async def test_pin_and_used(client: AsyncClient, space_id: UUID) -> None:
    created = await client.post(URL, json=_body(space_id))
    cid = created.json()["id"]
    assert created.json()["pinned"] is False
    assert created.json()["last_used_at"] is None

    pinned = await client.put(f"{URL}/{cid}/pin", json={"pinned": True})
    assert pinned.status_code == 204, pinned.text
    listed = (await client.get(URL)).json()["items"]
    assert [i["pinned"] for i in listed if i["id"] == cid] == [True]

    used = await client.post(f"{URL}/{cid}/used")
    assert used.status_code == 204, used.text
    read = (await client.get(f"{URL}/{cid}")).json()
    assert read["last_used_at"] is not None and read["pinned"] is True

    await client.put(f"{URL}/{cid}/pin", json={"pinned": False})
    assert (await client.get(f"{URL}/{cid}")).json()["pinned"] is False


@pytest.mark.asyncio
async def test_status_report_only_browser(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID
) -> None:
    server = await client.post(URL, json=_body(space_id, delivery="server"))
    r = await client.post(
        f"{URL}/{server.json()['id']}/status", json={"status": "failed"}
    )
    assert r.status_code == 409, r.text

    browser = (await client.post(URL, json=_body(space_id))).json()["id"]
    before = (await _row(db_session, browser)).updated_at
    r = await client.post(
        f"{URL}/{browser}/status",
        json={"status": "failed", "detail": "The server answers 404 Not found"},
    )
    assert r.status_code == 204, r.text
    row = await _row(db_session, browser)
    assert row.status == "failed"
    assert row.status_detail == "The server answers 404 Not found"
    assert row.checked_at is not None and row.failing_since is not None
    # A report is not an address change: the version stays.
    assert row.updated_at == before
    failing_since = row.failing_since

    await client.post(f"{URL}/{browser}/status", json={"status": "failed"})
    assert (await _row(db_session, browser)).failing_since == failing_since
    await client.post(f"{URL}/{browser}/status", json={"status": "ok"})
    row = await _row(db_session, browser)
    assert row.status == "ok" and row.failing_since is None

    too_long = await client.post(
        f"{URL}/{browser}/status", json={"status": "failed", "detail": "x" * 301}
    )
    assert too_long.status_code == 422


@pytest.mark.asyncio
async def test_status_reports_limited_per_user_and_connection(
    client: AsyncClient, space_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader may report a shared connection's status, but not in a loop:
    beyond the limit a report answers 429, and another connection is counted
    on its own."""
    now = [1000.0]
    monkeypatch.setattr(connection_routes, "_clock", lambda: now[0])
    monkeypatch.setattr(connection_routes, "_reports", {})
    first = (await client.post(URL, json=_body(space_id))).json()["id"]
    second = (await client.post(URL, json=_body(space_id, name="Second"))).json()["id"]

    for _ in range(connection_routes.STATUS_REPORTS_PER_MINUTE):
        r = await client.post(f"{URL}/{first}/status", json={"status": "ok"})
        assert r.status_code == 204, r.text
    r = await client.post(f"{URL}/{first}/status", json={"status": "failed"})
    assert r.status_code == 429, r.text
    assert int(r.headers["Retry-After"]) >= 1
    other = await client.post(f"{URL}/{second}/status", json={"status": "ok"})
    assert other.status_code == 204, other.text

    # The window slides: a minute on, the first connection takes reports again.
    now[0] += 60
    r = await client.post(f"{URL}/{first}/status", json={"status": "ok"})
    assert r.status_code == 204, r.text


def test_status_report_limit_is_per_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_routes, "_clock", lambda: 1000.0)
    monkeypatch.setattr(connection_routes, "_reports", {})
    connection_id, ann, bob = uuid4(), uuid4(), uuid4()
    for _ in range(connection_routes.STATUS_REPORTS_PER_MINUTE):
        connection_routes._take_report_slot(ann, connection_id)
    with pytest.raises(HTTPException) as refused:
        connection_routes._take_report_slot(ann, connection_id)
    assert refused.value.status_code == 429
    connection_routes._take_report_slot(bob, connection_id)
    connection_routes._take_report_slot(ann, uuid4())


@pytest.mark.asyncio
async def test_usage(
    client: AsyncClient,
    db_session: AsyncSession,
    space_id: UUID,
    fixture_create_user: UUID,
) -> None:
    cid = (await client.post(URL, json=_body(space_id))).json()["id"]
    home = await _home(db_session, space_id)

    async def layer(deleted: bool = False) -> UUID:
        layer_id: UUID = (
            await db_session.execute(
                text(
                    f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                    "url, deleted_at, updated_at) VALUES (gen_random_uuid(), 'l', :u, :s, "
                    ":f, 'raster', 'https://example.org/wms', "
                    "CASE WHEN :d THEN now() END, now()) RETURNING id"
                ),
                {"u": fixture_create_user, "s": space_id, "f": home, "d": deleted},
            )
        ).scalar_one()
        await db_session.execute(
            text(
                f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource) "
                """VALUES (:l, :c, '{"layers": ["a"]}')"""
            ),
            {"l": layer_id, "c": cid},
        )
        return layer_id

    async def project_with(layer_id: UUID) -> None:
        project_id = (
            await db_session.execute(
                text(
                    f"INSERT INTO {S}.project (id, name, user_id, space_id, folder_id, "
                    "updated_at) VALUES (gen_random_uuid(), 'p', :u, :s, :f, now()) "
                    "RETURNING id"
                ),
                {"u": fixture_create_user, "s": space_id, "f": home},
            )
        ).scalar_one()
        await db_session.execute(
            text(
                f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", '
                "updated_at) VALUES (:l, :p, 'l', 0, now())"
            ),
            {"l": layer_id, "p": project_id},
        )

    live = await layer()
    await project_with(live)
    await project_with(live)
    await project_with(await layer(deleted=True))
    await db_session.commit()

    r = await client.get(f"{URL}/{cid}/usage")
    assert r.status_code == 200, r.text
    assert r.json() == {"layer_count": 1, "project_count": 2}


# --- update and delete ------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_changes_only_name_and_allow_public(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID, secrets_key: str
) -> None:
    """No content_space_default trigger and no CHECK guard a connection's
    space and folder: PATCH must never set them, nor the address or sign-in
    (those change only through the apply route)."""
    cid = (await client.post(URL, json=_basic(space_id))).json()["id"]
    before = await _row(db_session, cid)
    r = await client.patch(
        f"{URL}/{cid}",
        json={
            "name": "Renamed",
            "allow_public": True,
            "space_id": str(uuid4()),
            "folder_id": str(uuid4()),
            "gallery_id": "osm",
            "url": "https://other.example.org/wms",
            "kind": "wfs",
            "delivery": "browser",
            "auth_kind": "none",
            "secret": {"username": "eve", "password": "other"},
            "secret_encrypted": "forged",
            "secret_hint": {"username": "eve"},
            "status": "ok",
            "user_id": str(uuid4()),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed" and r.json()["allow_public"] is True
    after = await _row(db_session, cid)
    unchanged = (
        "space_id",
        "folder_id",
        "gallery_id",
        "url",
        "kind",
        "delivery",
        "auth_kind",
        "secret_encrypted",
        "secret_hint",
        "status",
        "user_id",
        "config",
    )
    assert {c: getattr(after, c) for c in unchanged} == {
        c: getattr(before, c) for c in unchanged
    }
    assert after.name == "Renamed" and after.allow_public is True


@pytest.mark.asyncio
async def test_rename_needs_write_and_allow_public_needs_share(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    org = await make_org()
    member = await make_user(org.id)
    space_id = await _org_space(db_session, org)
    cid = await insert_connection(db_session, space_id, None, None)
    await db_session.commit()

    for body in ({"name": "Mine now"}, {"allow_public": True}):
        r = await client.patch(f"{URL}/{cid}", json=body, headers=_as(member.id))
        assert r.status_code == 403, r.text
    row = await _row(db_session, cid)
    assert row.name == "c" and row.allow_public is False


@pytest.mark.asyncio
async def test_delete_needs_space_admin(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    org = await make_org()
    lead, editor = await make_user(org.id), await make_user(org.id)
    team = await make_team(lead, editor, org=org)
    await db_session.execute(
        text(
            f"UPDATE {S}.user_team SET role_id = :r WHERE team_id = :t AND user_id = :u"
        ),
        {"r": roles["team-owner"], "t": team.id, "u": lead.id},
    )
    space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.editor
    )
    assert space.id is not None
    cid = await insert_connection(db_session, space.id, None, editor.id)
    await db_session.commit()

    refused = await client.delete(f"{URL}/{cid}", headers=_as(editor.id))
    assert refused.status_code == 403, refused.text
    assert (await _row(db_session, cid)).deleted_at is None

    deleted = await client.delete(f"{URL}/{cid}", headers=_as(lead.id))
    assert deleted.status_code == 204, deleted.text
    assert (await _row(db_session, cid)).deleted_at is not None
    # Trashed: gone for every normal route, the admin's included.
    gone = await client.get(f"{URL}/{cid}", headers=_as(lead.id))
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_create_needs_write_on_the_space(
    client: AsyncClient,
    db_session: AsyncSession,
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    roles: dict[str, UUID],
) -> None:
    """Someone else's space answers 404 and gets no home folder from the
    attempt; a space the caller only reads answers 403."""
    stranger = await make_user()
    foreign = await _personal_space(db_session, stranger)
    org = await make_org()
    viewer = await make_user(org.id)
    org_space = await _org_space(db_session, org)
    await db_session.commit()

    r = await client.post(URL, json=_body(foreign), headers=_as(viewer.id))
    assert r.status_code == 404, r.text
    assert await _home(db_session, foreign) is None
    assert (await client.post(URL, json=_body(uuid4()))).status_code == 404

    r = await client.post(URL, json=_body(org_space), headers=_as(viewer.id))
    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_features_flag(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "ODOO_URL",
        "ODOO_DB",
        "BILLING_WEBHOOK_SECRET",
        "ODOO_SUPPORT_API_KEY",
    ):
        monkeypatch.setattr(settings, name, None)
    r = await client.get(f"{API}/users/me/features")
    assert r.status_code == 200
    assert r.json() == {"support": False, "billing": False, "connection_secrets": True}


# --- routes ------------------------------------------------------------------


@pytest.mark.unit
def test_every_connection_route_is_seeded() -> None:
    """The route inventory test matches seeded patterns by prefix, which an
    unseeded `connection/...` route would pass; this one matches exactly."""
    seeded = {
        (method, r["url_pattern"])
        for r in RESOURCES_PERMISSIONS
        for method in r["method"]
    }
    routes = {
        (method, pattern)
        for method, pattern, _ in APP_ROUTES
        if pattern == "connection" or pattern.startswith("connection/")
    }
    assert ROUTES_HERE <= routes
    assert routes <= seeded, routes - seeded


@pytest.mark.asyncio
async def test_every_route_passes_the_url_gate_with_auth_on(
    auth_on: Callable[..., dict[str, str]],
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Every route this file covers, called once by a member through the real
    authorization: none answers 401, so each one is seeded as it is routed."""
    org = await make_org()
    member = await make_user(org.id)
    await _give_org_role(db_session, member.id, roles["organization-editor"])
    space_id = await _personal_space(db_session, member)
    await db_session.commit()
    headers = auth_on(member.id)

    created = await client.post(URL, json=_body(space_id), headers=headers)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    calls = [
        ("GET", URL, None, 200),
        ("GET", f"{URL}/{cid}", None, 200),
        ("PATCH", f"{URL}/{cid}", {"name": "Renamed"}, 200),
        ("GET", f"{URL}/{cid}/usage", None, 200),
        ("PUT", f"{URL}/{cid}/pin", {"pinned": True}, 204),
        ("POST", f"{URL}/{cid}/used", None, 204),
        ("POST", f"{URL}/{cid}/status", {"status": "ok"}, 204),
        ("DELETE", f"{URL}/{cid}", None, 204),
    ]
    for method, path, json, expected in calls:
        r = await client.request(method, path, json=json, headers=headers)
        assert r.status_code == expected, (method, path, r.text)


# --- crud helpers no route of this file calls ------------------------------


@pytest.mark.asyncio
async def test_encrypt_secret(
    secrets_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.crud.crud_connection import encrypt_secret
    from core.schemas.connection import ConnectionConfig, ConnectionSecretIn
    from fastapi import HTTPException

    config = ConnectionConfig()
    box = SecretBox([secrets_key])
    token, hint = encrypt_secret(
        "basic", ConnectionSecretIn(username="ann", password=PASSWORD), config
    )
    assert token is not None and box.decrypt(token) == {
        "username": "ann",
        "password": PASSWORD,
    }
    assert hint == {"username": "ann"}

    token, hint = encrypt_secret(
        "api_key", ConnectionSecretIn(key="k-secret-1234"), config
    )
    assert token is not None and box.decrypt(token) == {"key": "k-secret-1234"}
    assert hint == {"key_last4": "1234"}

    assert encrypt_secret("none", None, config) == (None, None)
    with pytest.raises(HTTPException) as no_kind:
        encrypt_secret("none", ConnectionSecretIn(key="k-secret-1234"), config)
    assert no_kind.value.status_code == 400

    with pytest.raises(HTTPException) as incomplete:
        encrypt_secret("basic", ConnectionSecretIn(username="ann"), config)
    assert incomplete.value.status_code == 400
    with pytest.raises(HTTPException) as no_name:
        encrypt_secret(
            "api_key",
            ConnectionSecretIn(key="k-secret-1234"),
            # The schema refuses it already; a direct caller is refused too.
            ConnectionConfig.model_construct(api_key_name=""),
        )
    assert no_name.value.status_code == 400

    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(""))
    with pytest.raises(HTTPException) as no_key:
        encrypt_secret("api_key", ConnectionSecretIn(key="k-secret-1234"), config)
    assert no_key.value.status_code == 400
    assert no_key.value.detail == "Sign-in needs a secrets key on this server"


@pytest.mark.asyncio
async def test_read_of_a_vanished_row_is_404(
    db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    from core.crud.crud_connection import connection as crud_connection
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as gone:
        await crud_connection.read(db_session, uuid4(), fixture_create_user)
    assert gone.value.status_code == 404


@pytest.mark.asyncio
async def test_summaries(
    client: AsyncClient, db_session: AsyncSession, space_id: UUID
) -> None:
    from core.crud.crud_connection import connection as crud_connection

    live = (await client.post(URL, json=_body(space_id, name="Live"))).json()["id"]
    trashed = (await client.post(URL, json=_body(space_id, delivery="server"))).json()[
        "id"
    ]
    assert (await client.delete(f"{URL}/{trashed}")).status_code == 204

    summaries = await crud_connection.summaries(
        db_session, [UUID(live), UUID(trashed), uuid4()]
    )
    assert set(summaries) == {UUID(live), UUID(trashed)}
    assert summaries[UUID(live)].model_dump() == {
        "id": UUID(live),
        "name": "Live",
        "kind": "wms",
        "status": "unknown",
        "delivery": "browser",
        "allow_public": False,
        "trashed": False,
    }
    assert summaries[UUID(trashed)].trashed is True
    assert summaries[UUID(trashed)].delivery == "server"
    assert await crud_connection.summaries(db_session, []) == {}


@pytest.mark.asyncio
async def test_find_or_create_browser(
    client: AsyncClient,
    db_session: AsyncSession,
    space_id: UUID,
    fixture_create_user: UUID,
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """The compatibility path for old clients (spec 11.3): reuse a live,
    browser delivered connection without sign-in in the same space with the
    same kind and normalised address that the caller can read; else create
    one."""
    from core.crud.crud_connection import connection as crud_connection

    host = _host()
    first = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wms",
        url=f"https://{host}/wms?SERVICE=WMS&LAYERS=a",
    )
    assert first.name == f"{host} (WMS)"
    assert (first.status, first.delivery, first.auth_kind) == (
        "unknown",
        "browser",
        "none",
    )
    # The service's address, not the layer's request (spec 11.1).
    assert first.url == f"https://{host}/wms"
    assert first.space_id == space_id
    assert first.folder_id == await _home(db_session, space_id)
    assert first.user_id == fixture_create_user

    again = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wms",
        url=f"HTTPS://{host.upper()}:443/wms?request=GetMap&LAYERS=b",
    )
    assert again.id == first.id

    # Another kind, a server delivered one or a trashed one is not reused.
    as_wmts = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wmts",
        url=f"https://{host}/wms",
    )
    assert as_wmts.id != first.id and as_wmts.name == f"{host} (WMTS)"
    await db_session.execute(
        text(f"UPDATE {S}.connection SET delivery = 'server' WHERE id = :id"),
        {"id": first.id},
    )
    await db_session.commit()
    fresh = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wms",
        url=f"https://{host}/wms",
    )
    assert fresh.id != first.id
    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :id"),
        {"id": fresh.id},
    )
    await db_session.commit()
    after_trash = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wms",
        url=f"https://{host}/wms",
    )
    assert after_trash.id not in (first.id, fresh.id)

    # An XYZ template is the address itself.
    template = f"https://{host}/{{z}}/{{x}}/{{y}}.png?style=dark"
    xyz = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="xyz",
        url=template,
    )
    assert xyz.url == template

    # The space's owner reads its home folder: a new connection goes there,
    # whatever folder the layer is in.
    folder_id: UUID = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.folder (id, name, space_id, parent_id, updated_at) "
                "VALUES (gen_random_uuid(), :n, :s, :p, now()) RETURNING id"
            ),
            {
                "n": f"f-{uuid4().hex[:6]}",
                "s": space_id,
                "p": await _home(db_session, space_id),
            },
        )
    ).scalar_one()
    await db_session.commit()
    filed = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=folder_id,
        kind="cog",
        url=f"https://{host}/b.tif",
    )
    assert filed.folder_id == await _home(db_session, space_id)

    # A trashed folder, a folder of another space, and a kind an old client's
    # raster layer cannot have are refused.
    await db_session.execute(
        text(f"UPDATE {S}.folder SET deleted_at = now() WHERE id = :id"),
        {"id": folder_id},
    )
    await db_session.commit()
    with pytest.raises(ValueError):
        await crud_connection.find_or_create_browser(
            db_session,
            user_id=fixture_create_user,
            space_id=space_id,
            folder_id=folder_id,
            kind="cog",
            url=f"https://{host}/c.tif",
        )
    with pytest.raises(ValueError):
        await crud_connection.find_or_create_browser(
            db_session,
            user_id=fixture_create_user,
            space_id=space_id,
            folder_id=None,
            kind="wfs",
            url=f"https://{host}/wfs",
        )

    # A connection the caller cannot read, in another space, is not reused.
    other = await make_user()
    other_space = await _personal_space(db_session, other)
    foreign = await insert_connection(
        db_session, other_space, None, other.id, url=f"https://{host}/x"
    )
    await db_session.commit()
    mine = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wms",
        url=f"https://{host}/x",
    )
    assert mine.id != foreign and mine.space_id == space_id

    other_folder: UUID = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.folder (id, name, space_id, updated_at) "
                "VALUES (gen_random_uuid(), :n, :s, now()) RETURNING id"
            ),
            {"n": f"f-{uuid4().hex[:6]}", "s": other_space},
        )
    ).scalar_one()
    await db_session.commit()
    with pytest.raises(ValueError):
        await crud_connection.find_or_create_browser(
            db_session,
            user_id=fixture_create_user,
            space_id=space_id,
            folder_id=other_folder,
            kind="cog",
            url=f"https://{host}/a.tif",
        )

    with pytest.raises(ValueError):
        await crud_connection.find_or_create_browser(
            db_session,
            user_id=fixture_create_user,
            space_id=space_id,
            folder_id=None,
            kind="wms",
            url="https://u:p@geo.example.org/wms",
        )


@pytest.mark.asyncio
async def test_find_or_create_browser_with_a_subdomain_list(
    client: AsyncClient,
    db_session: AsyncSession,
    space_id: UUID,
    fixture_create_user: UUID,
) -> None:
    """An old client's tile template with `{switch:...}` in its host is
    linked, not taken for an address with a port: the connection keeps the
    list (host in lower case), is named after the host its tiles are
    requested from, and is reused for the same list only (another order is
    another set of subdomains to spread over, so another connection)."""
    from core.crud.crud_connection import connection as crud_connection

    host = _host()

    async def find(url: str):
        return await crud_connection.find_or_create_browser(
            db_session,
            user_id=fixture_create_user,
            space_id=space_id,
            folder_id=None,
            kind="xyz",
            url=url,
        )

    first = await find(f"https://{{switch:T0,t1}}.{host}/{{z}}/{{x}}/{{-y}}.png")
    assert first.url == f"https://{{switch:t0,t1}}.{host}/{{z}}/{{x}}/{{-y}}.png"
    assert first.name == f"t0.{host} (XYZ)"
    again = await find(
        f"https://{{switch:t0,t1}}.{host.upper()}:443/{{z}}/{{x}}/{{-y}}.png"
    )
    assert again.id == first.id
    other = await find(f"https://{{switch:t1,t0}}.{host}/{{z}}/{{x}}/{{-y}}.png")
    assert other.id != first.id
    await db_session.commit()
    read = await client.get(f"{URL}/{first.id}")
    assert read.json()["host"] == f"t0.{host}"


@pytest.mark.asyncio
async def test_find_or_create_browser_by_what_the_caller_reads(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """In a team space: a restricted connection a member cannot read is not
    reused; someone whose only access is a write grant on a sub-folder gets a
    new connection filed in that folder (they cannot read the home folder),
    and finds it again there."""
    from core.crud.crud_connection import connection as crud_connection

    org = await make_org()
    member, outsider = await make_user(org.id), await make_user(org.id)
    team = await make_team(member, org=org)
    space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.editor
    )
    assert space.id is not None
    home = await crud_space.ensure_root_folder(db_session, space.id)
    host = _host()
    restricted = await insert_connection(
        db_session, space.id, home, None, url=f"https://{host}/wms", restricted=True
    )
    sub_folder: UUID = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.folder (id, name, space_id, parent_id, updated_at) "
                "VALUES (gen_random_uuid(), :n, :s, :p, now()) RETURNING id"
            ),
            {"n": f"f-{uuid4().hex[:6]}", "s": space.id, "p": home},
        )
    ).scalar_one()
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, grantee_type, "
            "grantee_id, role_id) VALUES ('folder', :f, 'user', :u, :r)"
        ),
        {"f": sub_folder, "u": outsider.id, "r": roles["folder-editor"]},
    )
    await db_session.commit()

    for_member = await crud_connection.find_or_create_browser(
        db_session,
        user_id=member.id,
        space_id=space.id,
        folder_id=sub_folder,
        kind="wms",
        url=f"https://{host}/wms",
    )
    assert for_member.id != restricted
    assert for_member.folder_id == home

    for_outsider = await crud_connection.find_or_create_browser(
        db_session,
        user_id=outsider.id,
        space_id=space.id,
        folder_id=sub_folder,
        kind="xyz",
        url=f"https://{host}/{{z}}/{{x}}/{{y}}.png",
    )
    assert for_outsider.folder_id == sub_folder
    again = await crud_connection.find_or_create_browser(
        db_session,
        user_id=outsider.id,
        space_id=space.id,
        folder_id=sub_folder,
        kind="xyz",
        url=f"https://{host}/{{z}}/{{x}}/{{y}}.png",
    )
    assert again.id == for_outsider.id


@pytest.mark.asyncio
async def test_find_or_create_browser_files_where_the_caller_may_write(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """A space viewer reads the home folder but may not write it: a new
    connection goes into the folder they may write (their editor grant), so
    they can edit it. One rule with the project import (ruling T13-2)."""
    from core.core import authz
    from core.crud.crud_connection import connection as crud_connection

    org = await make_org()
    viewer = await make_user(org.id)
    team = await make_team(viewer, org=org)
    space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.viewer
    )
    assert space.id is not None
    home = await crud_space.ensure_root_folder(db_session, space.id)
    granted: UUID = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.folder (id, name, space_id, parent_id, updated_at) "
                "VALUES (gen_random_uuid(), :n, :s, :p, now()) RETURNING id"
            ),
            {"n": f"f-{uuid4().hex[:6]}", "s": space.id, "p": home},
        )
    ).scalar_one()
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, grantee_type, "
            "grantee_id, role_id) VALUES ('folder', :f, 'user', :u, :r)"
        ),
        {"f": granted, "u": viewer.id, "r": roles["folder-editor"]},
    )
    await db_session.commit()
    assert await authz.can(db_session, "folder", home, viewer.id, "read")
    assert not await authz.can(db_session, "folder", home, viewer.id, "write")

    created = await crud_connection.find_or_create_browser(
        db_session,
        user_id=viewer.id,
        space_id=space.id,
        folder_id=granted,
        kind="wms",
        url=f"https://{_host()}/wms",
    )
    assert created.folder_id == granted
    assert created.id is not None
    assert await authz.can(db_session, "connection", created.id, viewer.id, "write")


@pytest.mark.asyncio
async def test_find_or_create_browser_name_keeps_to_255_characters(
    db_session: AsyncSession, space_id: UUID, fixture_create_user: UUID
) -> None:
    from core.crud.crud_connection import connection as crud_connection

    host = "a" * 300 + f"-{uuid4().hex[:6]}.example.org"
    created = await crud_connection.find_or_create_browser(
        db_session,
        user_id=fixture_create_user,
        space_id=space_id,
        folder_id=None,
        kind="wmts",
        url=f"https://{host}/wmts",
    )
    assert len(created.name) == 255
    assert created.name.endswith(" (WMTS)") and created.name.startswith("aaa")


# The rules core's schemas and goatlib's import check share must not drift.

_CONFIG_SAMPLES: list[Any] = [
    {},
    {"api_key_in": "header", "api_key_name": "X-Api-Key"},
    {"api_key_name": "a" * 64},
    {"version": "1.3.0", "title": "Geodata", "layer_count": 3, "backfilled": True},
    {"title": "x" * 3900},
    {"title": "x" * 3990},
    {"api_key_in": "body"},
    {"api_key_name": ""},
    {"api_key_name": "a" * 65},
    {"api_key_name": "x key"},
    {"title": "a\u0000b"},
    {"note\u0001": "x"},
    {"title": 7},
    {"layer_count": "many"},
    {"title": "x" * 4096},
]


@pytest.mark.unit
def test_import_config_check_matches_core() -> None:
    """What goatlib's `valid_connection_config` lets an import store, core's
    `ConnectionConfig` reads back (so an apply never refuses an imported
    connection's settings), and the bounds are the same numbers."""
    from core.schemas import connection as schemas
    from goatlib.connections import resources
    from pydantic import ValidationError

    assert resources.HTTP_TOKEN_PATTERN == schemas.HTTP_TOKEN_PATTERN
    assert resources.CONFIG_MAX_BYTES == schemas.CONFIG_MAX_BYTES
    assert resources.LEGEND_URLS_MAX == schemas.LEGEND_URLS_MAX
    for config in _CONFIG_SAMPLES:
        try:
            schemas.ConnectionConfig.model_validate(config)
            core_accepts = True
        except ValidationError:
            core_accepts = False
        assert resources.valid_connection_config(config) == core_accepts, config
