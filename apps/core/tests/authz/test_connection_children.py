"""The services of an OGC services entry (connectors phase 2 spec 7.2, 8).

A service (a child row, `parent_id` set) has no access of its own: its role,
Restricted and trash state are its entry's, read by `effective_role` through
`COALESCE(parent_id, id)`. It is shared once, with its entry, and moves with
its entry on a transfer; naming it on its own is refused.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from core.core.config import settings
from core.db.models.folder import Folder
from core.db.models.organization import Organization
from core.db.models.space import Space, SpaceDefaultRole, SpaceKind
from core.db.models.team import Team
from core.db.models.user import User
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import insert_connection

S = settings.SCHEMA
API = settings.API_V2_STR
ADDRESS = "https://geo.example.org/geoserver/ows"
OFFERS = {
    "offers": [
        {"kind": "wms", "url": ADDRESS, "version": "1.3.0", "count": 24},
        {
            "kind": "wfs",
            "url": ADDRESS,
            "version": "2.0.0",
            "count": 9,
            "protocol": "wfs",
        },
    ]
}


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


async def _role(db: AsyncSession, rid: UUID, uid: UUID) -> str | None:
    return (
        await db.execute(
            text(f"SELECT {S}.effective_role('connection', :r, :u)"),
            {"r": rid, "u": uid},
        )
    ).scalar()


async def _can_read(db: AsyncSession, rid: UUID, uid: UUID) -> bool:
    return bool(
        (
            await db.execute(
                text(f"SELECT {S}.can('connection', :r, :u, 'read')"),
                {"r": rid, "u": uid},
            )
        ).scalar()
    )


async def _grant(
    db: AsyncSession,
    roles: dict[str, UUID],
    rid: UUID,
    grantee_type: str,
    grantee_id: UUID,
    role: str,
) -> None:
    await db.execute(
        text(
            f"INSERT INTO {S}.resource_grant "
            "(resource_type, resource_id, grantee_type, grantee_id, role_id) "
            "VALUES ('connection', :c, :gt, :g, :r)"
        ),
        {"c": rid, "gt": grantee_type, "g": grantee_id, "r": roles[role]},
    )


async def _entry(
    db: AsyncSession,
    space_id: UUID | None,
    folder_id: UUID | None,
    user_id: UUID,
    **cols: Any,
) -> tuple[UUID, UUID]:
    """An OGC services entry and its WFS service, made as core and the jobs
    make services (`connection_child`)."""
    parent = await insert_connection(
        db,
        space_id,
        folder_id,
        user_id,
        name="Geoportal",
        kind="ogc",
        url=ADDRESS,
        config=OFFERS,
        **cols,
    )
    child: UUID = (
        await db.execute(
            text(f"SELECT {S}.connection_child(:p, 'wfs', :u, 'wfs')"),
            {"p": parent, "u": ADDRESS},
        )
    ).scalar_one()
    await db.commit()
    return parent, child


async def _team_space(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
    *,
    org: Organization,
    lead: User,
    member: User,
) -> Space:
    """A team space with the editor default: `lead` its admin, `member` a
    plain member."""
    team = await make_team(lead, member, org=org)
    await db.execute(
        text(
            f"UPDATE {S}.user_team SET role_id = :r WHERE team_id = :t AND user_id = :u"
        ),
        {"r": roles["team-owner"], "t": team.id, "u": lead.id},
    )
    space: Space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.editor
    )
    return space


@pytest.mark.asyncio
async def test_child_role_is_parents(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
) -> None:
    """A grant on the entry reaches its services; a grant written on a
    service row reaches nothing (a service is never shared on its own)."""
    org = await make_org()
    owner, reader, sneaky = [await make_user(org.id) for _ in range(3)]
    folder = await make_folder(owner)
    parent, child = await _entry(db_session, folder.space_id, folder.id, owner.id)
    await _grant(db_session, roles, parent, "user", reader.id, "connection-viewer")
    await _grant(db_session, roles, child, "user", sneaky.id, "connection-editor")
    await db_session.commit()

    assert await _role(db_session, child, owner.id) == "owner"
    assert await _role(db_session, child, reader.id) == "viewer"
    assert await _role(db_session, parent, reader.id) == "viewer"
    assert await _role(db_session, child, sneaky.id) is None


@pytest.mark.asyncio
async def test_restricted_is_the_entrys(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """Restricted withholds the space default from a service when its entry
    is restricted, and a flag on the service row itself is never read."""
    org = await make_org()
    lead, member = await make_user(org.id), await make_user(org.id)
    space = await _team_space(
        db_session, roles, make_team, make_space, org=org, lead=lead, member=member
    )
    restricted, restricted_child = await _entry(
        db_session, space.id, None, lead.id, restricted=True
    )
    open_parent, open_child = await _entry(db_session, space.id, None, lead.id)
    await db_session.execute(
        text(f"UPDATE {S}.connection SET restricted = true WHERE id = :c"),
        {"c": open_child},
    )
    await db_session.commit()

    assert await _role(db_session, restricted_child, member.id) is None
    assert await _role(db_session, restricted_child, lead.id) == "owner"
    assert await _role(db_session, open_child, member.id) == "editor"


@pytest.mark.asyncio
async def test_child_trashed_with_parent(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """The entry in the trash takes its services with it: a member loses
    them, the space admin keeps them only to restore the entry."""
    org = await make_org()
    lead, member = await make_user(org.id), await make_user(org.id)
    space = await _team_space(
        db_session, roles, make_team, make_space, org=org, lead=lead, member=member
    )
    parent, child = await _entry(db_session, space.id, None, lead.id)
    assert await _role(db_session, child, member.id) == "editor"

    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :c"),
        {"c": parent},
    )
    await db_session.commit()

    assert await _role(db_session, child, member.id) is None
    assert await _role(db_session, child, lead.id) == "owner"


@pytest.mark.asyncio
async def test_share_once(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_folder: Callable[..., Awaitable[Folder]],
) -> None:
    """Sharing the entry with a team lets its members read every service
    (geoapi decides a layer's access with `can` on the layer's connection, a
    service). Sharing a service on its own is refused with the entry's id,
    so the web can send the person to the entry."""
    org = await make_org()
    owner, colleague = await make_user(org.id), await make_user(org.id)
    team = await make_team(colleague, org=org)
    folder = await make_folder(owner)
    parent, child = await _entry(db_session, folder.space_id, folder.id, owner.id)
    assert not await _can_read(db_session, child, colleague.id)

    shared = await client.post(
        f"{API}/connection/{parent}/share",
        json={
            "grantee_type": "team",
            "grantee_id": str(team.id),
            "role": "connection-viewer",
        },
        headers=_as(owner.id),
    )
    assert shared.status_code == 200, shared.text
    assert await _can_read(db_session, child, colleague.id)

    for method, path, payload in (
        (
            "POST",
            "share",
            {
                "grantee_type": "team",
                "grantee_id": str(team.id),
                "role": "connection-editor",
            },
        ),
        ("GET", "share", None),
        ("DELETE", f"share/team/{team.id}", None),
    ):
        refused = await client.request(
            method,
            f"{API}/connection/{child}/{path}",
            json=payload,
            headers=_as(owner.id),
        )
        assert refused.status_code == 409, (method, path, refused.text)
        assert refused.json()["detail"] == {
            "code": "entry_only",
            "entry_id": str(parent),
        }
    grants = (
        await db_session.execute(
            text(
                f"SELECT count(*) FROM {S}.resource_grant "
                "WHERE resource_type = 'connection' AND resource_id = :c"
            ),
            {"c": child},
        )
    ).scalar_one()
    assert grants == 0


async def _org_and_team_space(
    db: AsyncSession,
    me: UUID,
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> Space:
    """The default user joins a new organization and a team space of it,
    as test_transfer.py sets transfers up."""
    org = await make_org()
    await db.execute(
        text(f'UPDATE {S}."user" SET organization_id = :o WHERE id = :u'),
        {"o": org.id, "u": me},
    )
    me_user = await db.get(User, me)
    assert me_user is not None
    mate = await make_user(org.id)
    team = await make_team(me_user, mate, org=org)
    space: Space = await make_space(SpaceKind.team, team=team)
    await db.commit()
    return space


async def _placement(db: AsyncSession, ids: list[UUID]) -> dict[UUID, tuple[Any, ...]]:
    rows = (
        await db.execute(
            text(
                f"SELECT id, user_id, space_id, folder_id FROM {S}.connection "
                "WHERE id = ANY(:ids)"
            ),
            {"ids": ids},
        )
    ).all()
    return {row.id: (row.user_id, row.space_id, row.folder_id) for row in rows}


@pytest.mark.asyncio
async def test_transfer_moves_children(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, object],
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """The entry moves with its services, which are not counted as items of
    their own; a service named on its own is refused."""
    me = fixture_create_user
    space = await _org_and_team_space(
        db_session, me, make_org, make_user, make_team, make_space
    )
    home = UUID(str(fixture_get_home_folder["id"]))
    my_space_id = (
        await db_session.execute(
            text(f"SELECT id FROM {S}.space WHERE user_id = :u"), {"u": me}
        )
    ).scalar_one()
    parent, child = await _entry(db_session, my_space_id, home, me)

    alone = await client.post(
        f"{API}/content/transfer",
        json={
            "items": [{"type": "connection", "id": str(child)}],
            "target_space_id": str(space.id),
            "dataset_ids": [],
        },
    )
    assert alone.status_code == 400, alone.text
    assert (await _placement(db_session, [child]))[child][1] == my_space_id

    moved = await client.post(
        f"{API}/content/transfer",
        json={
            "items": [{"type": "connection", "id": str(parent)}],
            "target_space_id": str(space.id),
            "dataset_ids": [],
        },
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["moved"]["connection"] == 1
    placed = await _placement(db_session, [parent, child])
    assert placed[child] == placed[parent]
    assert placed[parent][1] == space.id


@pytest.mark.asyncio
async def test_folder_transfer_moves_children_once(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """A folder moves with the entry in it, and its services follow the
    entry without counting as connections of their own."""
    me = fixture_create_user
    space = await _org_and_team_space(
        db_session, me, make_org, make_user, make_team, make_space
    )
    folder = await client.post(f"{API}/folder", json={"name": "Dienste"})
    assert folder.status_code == 201, folder.text
    folder_id = UUID(folder.json()["id"])
    my_space_id = (
        await db_session.execute(
            text(f"SELECT id FROM {S}.space WHERE user_id = :u"), {"u": me}
        )
    ).scalar_one()
    parent, child = await _entry(db_session, my_space_id, folder_id, me)

    moved = await client.post(
        f"{API}/content/transfer",
        json={
            "items": [{"type": "folder", "id": str(folder_id)}],
            "target_space_id": str(space.id),
            "dataset_ids": [],
        },
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["moved"]["connection"] == 1
    placed = await _placement(db_session, [parent, child])
    assert placed[child] == placed[parent] == (me, space.id, folder_id)
