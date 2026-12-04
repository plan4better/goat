"""Ask for it (connectors phase 2 spec P18): any signed-in user asks for a
connector GOAT does not offer yet; the row keeps who asked and their
organization, and the GOAT team reads it in the database.

The route names no resource, so it is deliberately not in the organization
route sweeps (test_in_organization_routes.py, test_cross_organization_routes.py):
they test reaching another organization's resource through an id in the path,
and a route without one is not theirs to cover. Its rights are proven here
with real authorization on: no token is refused, a viewer may ask, and the
organization stored is always the caller's own.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from core.core.config import settings
from core.db.models.organization import Organization
from core.db.models.user import User
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz import conftest as authz_fixtures

authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
auth_on = authz_fixtures.auth_on

API = settings.API_V2_STR
S = settings.SCHEMA
URL = f"{API}/connector-requests"


async def _viewer(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    organization_id: UUID | None,
) -> User:
    """A signed-in user with the lowest organization role: every user the
    authorization knows holds one."""
    user = await make_user(organization_id)
    await db.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": user.id, "r": roles["organization-viewer"]},
    )
    await db.commit()
    return user


@pytest.fixture
async def member(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> User:
    """A viewer of an organization of their own."""
    return await _viewer(db_session, roles, make_user, (await make_org()).id)


async def _row(db: AsyncSession, request_id: str) -> Any:
    return (
        await db.execute(
            text(
                f"SELECT connector, text, user_id, organization_id, created_at "
                f"FROM {S}.connector_request WHERE id = :id"
            ),
            {"id": request_id},
        )
    ).one()


async def _count(db: AsyncSession) -> int:
    return int(
        (
            await db.execute(text(f"SELECT count(*) FROM {S}.connector_request"))
        ).scalar_one()
    )


@pytest.mark.asyncio
async def test_ask_for_it(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    org = await make_org()
    member = await _viewer(db_session, roles, make_user, org.id)

    response = await client.post(
        URL,
        json={"connector": "oracle", "text": "street register"},
        headers=auth_on(member.id),
    )

    assert response.status_code == 201, response.text
    assert set(response.json()) == {"id"}
    row = await _row(db_session, response.json()["id"])
    assert row.connector == "oracle"
    assert row.text == "street register"
    assert row.user_id == member.id
    assert row.organization_id == org.id
    assert row.created_at is not None


@pytest.mark.asyncio
async def test_text_of_1001_characters_is_refused_before_the_database(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    member: User,
) -> None:
    user = member
    before = await _count(db_session)

    response = await client.post(
        URL,
        json={"connector": "oracle", "text": "x" * 1001},
        headers=auth_on(user.id),
    )

    assert response.status_code == 422
    assert await _count(db_session) == before
    exactly = await client.post(
        URL,
        json={"connector": "oracle", "text": "x" * 1000},
        headers=auth_on(user.id),
    )
    assert exactly.status_code == 201, exactly.text


@pytest.mark.asyncio
async def test_text_is_optional(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    member: User,
) -> None:
    response = await client.post(
        URL, json={"connector": "sharepoint"}, headers=auth_on(member.id)
    )

    assert response.status_code == 201, response.text
    row = await _row(db_session, response.json()["id"])
    assert (row.connector, row.text) == ("sharepoint", None)
    assert row.user_id == member.id


@pytest.mark.asyncio
async def test_a_user_in_no_organization_is_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """As on every route behind `auth_z`: the authorization knows no one
    outside an organization, so every stored request has one."""
    loner = await _viewer(db_session, roles, make_user, None)
    before = await _count(db_session)

    response = await client.post(
        URL, json={"connector": "sharepoint"}, headers=auth_on(loner.id)
    )

    assert response.status_code == 401
    assert await _count(db_session) == before


@pytest.mark.asyncio
async def test_the_organization_is_the_callers_own(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    mine, other = await make_org(), await make_org()
    member = await _viewer(db_session, roles, make_user, mine.id)
    stranger = await _viewer(db_session, roles, make_user, other.id)

    response = await client.post(
        URL,
        json={
            "connector": "airtable",
            "organization_id": str(other.id),
            "user_id": str(stranger.id),
        },
        headers=auth_on(member.id),
    )

    assert response.status_code == 201, response.text
    row = await _row(db_session, response.json()["id"])
    assert (row.user_id, row.organization_id) == (member.id, mine.id)


@pytest.mark.asyncio
async def test_without_a_token_nothing_is_stored(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
) -> None:
    before = await _count(db_session)

    response = await client.post(URL, json={"connector": "oracle"})

    assert response.status_code == 401
    assert await _count(db_session) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "connector",
    ["", "x" * 65, "Oracle", "one drive", "oracle;", "orácle", None],
)
async def test_the_connector_is_a_tile_key(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_on: Callable[..., dict[str, str]],
    member: User,
    connector: str | None,
) -> None:
    user = member

    response = await client.post(
        URL, json={"connector": connector}, headers=auth_on(user.id)
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_a_new_tile_key_needs_no_change_in_core(
    client: AsyncClient,
    auth_on: Callable[..., dict[str, str]],
    member: User,
) -> None:
    user = member

    response = await client.post(
        URL, json={"connector": "x" * 64}, headers=auth_on(user.id)
    )
    keyed = await client.post(
        URL, json={"connector": "my_db-2"}, headers=auth_on(user.id)
    )

    assert response.status_code == 201, response.text
    assert keyed.status_code == 201, keyed.text
