"""Authorization for the `connection` resource type (connections spec section 7).

A connection plugs into `effective_role` like a layer: space owner/admin,
space default for members, Restricted (D9) withholds the default, direct
grants capped at editor, grants on the folder chain, and a trashed connection
is left to the space owner/admin. Nothing derived opens it: no project, bundle
or public flag path. A gallery connection (phase 2, no space) is readable by
every signed-in user and writable by nobody.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from core.core import authz
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.folder import Folder
from core.db.models.layer import Layer
from core.db.models.organization import Organization
from core.db.models.project import Project
from core.db.models.space import Space, SpaceDefaultRole, SpaceKind
from core.db.models.team import Team
from core.db.models.user import User
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import insert_connection

S = settings.SCHEMA

#: Every connection route of Tasks 8, 9 and 12, as seeded (seed_roles).
CONNECTION_ROUTES = [
    ("connection", "GET"),
    ("connection", "POST"),
    ("connection/{connection_id}", "GET"),
    ("connection/{connection_id}", "PATCH"),
    ("connection/{connection_id}", "DELETE"),
    ("connection/{connection_id}/apply", "POST"),
    ("connection/{connection_id}/layers", "GET"),
    ("connection/{connection_id}/usage", "GET"),
    ("connection/{connection_id}/pin", "PUT"),
    ("connection/{connection_id}/used", "POST"),
    ("connection/{connection_id}/status", "POST"),
    ("connection/{connection_id}/share", "GET"),
    ("connection/{connection_id}/share", "POST"),
    ("connection/{connection_id}/share/{grantee_type}/{grantee_id}", "DELETE"),
]


async def _role(db: AsyncSession, rid: UUID, uid: UUID | None) -> str | None:
    return (
        await db.execute(
            text(f"SELECT {S}.effective_role('connection', :r, :u)"),
            {"r": rid, "u": uid},
        )
    ).scalar()


async def _can(db: AsyncSession, rid: UUID, uid: UUID | None, action: str) -> bool:
    return bool(
        (
            await db.execute(
                text(f"SELECT {S}.can('connection', :r, :u, :a)"),
                {"r": rid, "u": uid, "a": action},
            )
        ).scalar()
    )


async def _grant(
    db: AsyncSession,
    roles: dict[str, UUID],
    *,
    rtype: str,
    rid: UUID,
    gtype: str,
    gid: UUID,
    role_name: str,
    by: UUID,
) -> None:
    await db.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, grantee_type, grantee_id, role_id, granted_by) "
            "VALUES (:t,:r,:gt,:g,:role,:by)"
        ),
        {
            "t": rtype,
            "r": rid,
            "gt": gtype,
            "g": gid,
            "role": roles[role_name],
            "by": by,
        },
    )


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
    """A team space with the editor default: `lead` is its admin
    (team-owner, space_rank 3), `member` a plain member."""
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


async def _folder(
    db: AsyncSession, space_id: UUID, parent_id: UUID | None = None
) -> UUID:
    """`make_folder` only targets personal spaces (see conftest); a folder in
    any space, or under a parent, is hand-inserted here."""
    return (
        await db.execute(
            text(
                f"""
                INSERT INTO {S}.folder (id, name, space_id, parent_id, updated_at)
                VALUES (gen_random_uuid(), :n, :s, :p, now())
                RETURNING id
                """
            ),
            {"n": f"f-{uuid4().hex[:6]}", "s": space_id, "p": parent_id},
        )
    ).scalar_one()


@pytest_asyncio.fixture
async def make_connection(
    db_session: AsyncSession,
) -> Callable[..., Awaitable[UUID]]:
    async def _make(
        space: UUID | None, folder: UUID | None, user: UUID | None, **cols: Any
    ) -> UUID:
        return await insert_connection(db_session, space, folder, user, **cols)

    return _make


@pytest.mark.asyncio
async def test_space_owner_is_owner(
    db_session: AsyncSession,
    authz_sql: None,
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, stranger = await make_user(), await make_user()
    folder = await make_folder(owner)
    cid = await make_connection(folder.space_id, folder.id, owner.id)

    assert await _role(db_session, cid, owner.id) == "owner"
    assert await _role(db_session, cid, stranger.id) is None


@pytest.mark.asyncio
async def test_team_member_gets_space_default(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_org: Callable[[], Awaitable[Organization]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    org = await make_org()
    lead, member, colleague = [await make_user(org.id) for _ in range(3)]
    team_space = await _team_space(
        db_session, roles, make_team, make_space, org=org, lead=lead, member=member
    )
    team_cid = await make_connection(
        team_space.id, await _folder(db_session, team_space.id), lead.id
    )
    org_space = await make_space(SpaceKind.organization, org=org)
    org_cid = await make_connection(
        org_space.id, await _folder(db_session, org_space.id), lead.id
    )

    assert await _role(db_session, team_cid, member.id) == "editor"
    assert await _role(db_session, team_cid, lead.id) == "owner"
    assert await _role(db_session, team_cid, colleague.id) is None
    assert await _role(db_session, org_cid, colleague.id) == "viewer"


@pytest.mark.asyncio
async def test_restricted_withholds_default(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_org: Callable[[], Awaitable[Organization]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    org = await make_org()
    lead, member, granted = [await make_user(org.id) for _ in range(3)]
    space = await _team_space(
        db_session, roles, make_team, make_space, org=org, lead=lead, member=member
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.user_team (user_id, team_id, role_id) VALUES (:u, :t, :r)"
        ),
        {"u": granted.id, "t": space.team_id, "r": roles["team-member"]},
    )
    cid = await make_connection(
        space.id, await _folder(db_session, space.id), lead.id, restricted=True
    )
    await _grant(
        db_session,
        roles,
        rtype="connection",
        rid=cid,
        gtype="user",
        gid=granted.id,
        role_name="connection-viewer",
        by=lead.id,
    )

    assert await _role(db_session, cid, member.id) is None
    assert await _role(db_session, cid, granted.id) == "viewer"
    assert await _role(db_session, cid, lead.id) == "owner"


@pytest.mark.asyncio
async def test_grant_capped_at_editor(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, grantee = await make_user(), await make_user()
    folder = await make_folder(owner)
    cid = await make_connection(folder.space_id, folder.id, owner.id)
    await _grant(
        db_session,
        roles,
        rtype="connection",
        rid=cid,
        gtype="user",
        gid=grantee.id,
        role_name="connection-owner",
        by=owner.id,
    )

    assert await _role(db_session, cid, grantee.id) == "editor"


@pytest.mark.asyncio
async def test_connection_roles_are_seeded(
    db_session: AsyncSession, authz_sql: None
) -> None:
    rows = (
        await db_session.execute(
            text(
                f"SELECT name, resource_type FROM {S}.role WHERE name LIKE 'connection-%'"
            )
        )
    ).all()

    assert sorted(rows) == [
        ("connection-editor", "connection"),
        ("connection-owner", "connection"),
        ("connection-viewer", "connection"),
    ]


@pytest.mark.asyncio
async def test_folder_grant_cascades(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, grantee = await make_user(), await make_user()
    space_id = (await make_folder(owner)).space_id
    home = await crud_space.ensure_root_folder(db_session, space_id)
    subfolder = await _folder(db_session, space_id, home)
    nested = await _folder(db_session, space_id, subfolder)
    in_subfolder = await make_connection(space_id, subfolder, owner.id)
    in_nested = await make_connection(space_id, nested, owner.id)
    in_home = await make_connection(space_id, home, owner.id)
    await _grant(
        db_session,
        roles,
        rtype="folder",
        rid=subfolder,
        gtype="user",
        gid=grantee.id,
        role_name="folder-viewer",
        by=owner.id,
    )

    assert await _role(db_session, in_subfolder, grantee.id) == "viewer"
    assert await _role(db_session, in_nested, grantee.id) == "viewer"
    assert await _role(db_session, in_home, grantee.id) is None


@pytest.mark.asyncio
async def test_trash_only_space_admin(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_org: Callable[[], Awaitable[Organization]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    org = await make_org()
    lead, member, granted = [await make_user(org.id) for _ in range(3)]
    space = await _team_space(
        db_session, roles, make_team, make_space, org=org, lead=lead, member=member
    )
    cid = await make_connection(
        space.id,
        await _folder(db_session, space.id),
        lead.id,
        deleted_at=datetime.now(timezone.utc),
    )
    await _grant(
        db_session,
        roles,
        rtype="connection",
        rid=cid,
        gtype="user",
        gid=granted.id,
        role_name="connection-editor",
        by=lead.id,
    )

    assert await _role(db_session, cid, lead.id) == "owner"
    assert await _role(db_session, cid, member.id) is None
    assert await _role(db_session, cid, granted.id) is None


@pytest.mark.asyncio
async def test_no_derived_reads(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_layer: Callable[..., Awaitable[Layer]],
    make_project: Callable[..., Awaitable[Project]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, reader = await make_user(), await make_user()
    folder = await make_folder(owner)
    cid = await make_connection(folder.space_id, folder.id, owner.id)
    layer = await make_layer(owner, folder)
    project = await make_project(owner, folder)
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource) "
            "VALUES (:l, :c, CAST(:r AS jsonb))"
        ),
        {"l": layer.id, "c": cid, "r": '{"layers": ["roads"]}'},
    )
    await db_session.execute(
        text(
            f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", updated_at) '
            "VALUES (:l, :p, 'l', 0, now())"
        ),
        {"l": layer.id, "p": project.id},
    )
    await db_session.execute(
        text(f"UPDATE {S}.layer SET public_read = TRUE WHERE id = :l"),
        {"l": layer.id},
    )
    await _grant(
        db_session,
        roles,
        rtype="project",
        rid=project.id,
        gtype="user",
        gid=reader.id,
        role_name="project-editor",
        by=owner.id,
    )

    # The reader sees the layer through the project, never its connection.
    assert (
        await db_session.execute(
            text(f"SELECT {S}.effective_role('layer', :l, :u)"),
            {"l": layer.id, "u": reader.id},
        )
    ).scalar() == "viewer"
    assert await _role(db_session, cid, reader.id) is None


@pytest.mark.asyncio
async def test_gallery_row_readable_not_writable(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    someone, granted = await make_user(), await make_user()
    cid = await make_connection(None, None, None, gallery_id="example-basemap")
    trashed = await make_connection(
        None,
        None,
        None,
        gallery_id="example-retired",
        deleted_at=datetime.now(timezone.utc),
    )
    await _grant(
        db_session,
        roles,
        rtype="connection",
        rid=cid,
        gtype="user",
        gid=granted.id,
        role_name="connection-editor",
        by=someone.id,
    )

    assert await _role(db_session, cid, someone.id) == "viewer"
    assert await _role(db_session, cid, None) is None
    assert not await _can(db_session, cid, someone.id, "write")
    # Never more than viewer, a grant included.
    assert await _role(db_session, cid, granted.id) == "viewer"
    assert not await _can(db_session, cid, granted.id, "write")
    assert await _role(db_session, trashed, someone.id) is None


@pytest.mark.asyncio
async def test_gallery_id_inside_a_space_is_an_ordinary_item(
    db_session: AsyncSession,
    authz_sql: None,
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    """Only a row without a space is a gallery row: a gallery_id on a
    connection in a space never opens it to every signed-in user."""
    owner, stranger = await make_user(), await make_user()
    folder = await make_folder(owner)
    cid = await make_connection(
        folder.space_id, folder.id, owner.id, gallery_id="example-basemap"
    )

    assert await _role(db_session, cid, stranger.id) is None
    assert await _role(db_session, cid, owner.id) == "owner"


@pytest.mark.asyncio
async def test_can_thresholds(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, editor, viewer = [await make_user() for _ in range(3)]
    folder = await make_folder(owner)
    cid = await make_connection(folder.space_id, folder.id, owner.id)
    for user, role_name in (
        (editor, "connection-editor"),
        (viewer, "connection-viewer"),
    ):
        await _grant(
            db_session,
            roles,
            rtype="connection",
            rid=cid,
            gtype="user",
            gid=user.id,
            role_name=role_name,
            by=owner.id,
        )

    assert await _can(db_session, cid, editor.id, "read")
    assert await _can(db_session, cid, editor.id, "write")
    assert await _can(db_session, cid, editor.id, "share")
    assert not await _can(db_session, cid, editor.id, "delete")
    assert await _can(db_session, cid, viewer.id, "read")
    assert not await _can(db_session, cid, viewer.id, "write")
    assert not await _can(db_session, cid, viewer.id, "share")
    assert await _can(db_session, cid, owner.id, "delete")


@pytest.mark.asyncio
async def test_require_knows_connections(
    db_session: AsyncSession,
    authz_sql: None,
    make_user: Callable[..., Awaitable[User]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_connection: Callable[..., Awaitable[UUID]],
) -> None:
    owner, stranger = await make_user(), await make_user()
    folder = await make_folder(owner)
    cid = await make_connection(folder.space_id, folder.id, owner.id)

    assert authz.table_of("connection") == "connection"
    await authz.require(db_session, "connection", cid, owner.id, "delete")
    with pytest.raises(HTTPException) as refused:
        await authz.require(db_session, "connection", cid, stranger.id, "read")
    assert refused.value.status_code == 403
    with pytest.raises(HTTPException) as missing:
        await authz.require(db_session, "connection", uuid4(), owner.id, "read")
    assert missing.value.status_code == 404


@pytest.mark.asyncio
async def test_connection_routes_open_to_every_member(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """The URL gate lets any member through: no route carries a permission,
    the handlers decide per connection with `authz.require`."""
    org = await make_org()
    # The id, not the object: a rollback below expires the loaded user.
    viewer_id = (await make_user(org.id)).id
    await db_session.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": viewer_id, "r": roles["organization-viewer"]},
    )
    await db_session.commit()
    path_values = {
        "{connection_id}": str(uuid4()),
        "{grantee_type}": "user",
        "{grantee_id}": str(uuid4()),
    }

    refused = []
    for pattern, method in CONNECTION_ROUTES:
        path = pattern
        for placeholder, value in path_values.items():
            path = path.replace(placeholder, value)
        try:
            await db_session.execute(
                text(f"SELECT {S}.authorization(:u, :res, :path, :m)"),
                {"u": viewer_id, "res": pattern, "path": path, "m": method},
            )
        except DBAPIError as error:
            await db_session.rollback()
            refused.append(f"{method} {pattern}: {error.orig}")

    assert refused == []
