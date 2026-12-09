"""Sharing a connection (connections spec section 7, D13).

`POST/GET /connection/{id}/share` and `DELETE /connection/{id}/share/{type}/{id}`
need `share` on the connection (rank 2: an editor shares, a viewer does not)
and name people, teams or the caller's organization inside the caller's own
organization only. A second grant for the same grantee replaces its role. A
trashed connection answers 404 on every share route, its grants kept for a
restore. `allow_public` (PATCH) needs `share` too.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_share import share as crud_share
from core.db.models.folder import Folder
from core.db.models.organization import Organization
from core.db.models.space import Space, SpaceDefaultRole, SpaceKind
from core.db.models.team import Team
from core.db.models.user import User
from fastapi import HTTPException
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import insert_connection

S = settings.SCHEMA
URL = f"{settings.API_V2_STR}/connection"


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _share(grantee_type: str, grantee_id: UUID, role: str) -> dict[str, str]:
    return {"grantee_type": grantee_type, "grantee_id": str(grantee_id), "role": role}


async def _grants(db: AsyncSession, connection_id: UUID) -> list[Any]:
    """The connection's grant rows: (grantee_type, grantee_id, role, granted_by)."""
    return list(
        (
            await db.execute(
                text(
                    "SELECT rg.grantee_type, rg.grantee_id, r.name AS role, rg.granted_by "
                    f"FROM {S}.resource_grant rg JOIN {S}.role r ON r.id = rg.role_id "
                    "WHERE rg.resource_type = 'connection' AND rg.resource_id = :c "
                    "ORDER BY rg.grantee_type, rg.grantee_id"
                ),
                {"c": connection_id},
            )
        ).all()
    )


async def _insert_grant(
    db: AsyncSession,
    roles: dict[str, UUID],
    connection_id: UUID,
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
        {"c": connection_id, "gt": grantee_type, "g": grantee_id, "r": roles[role]},
    )


async def _team_world(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> dict[str, Any]:
    """A connection in a team space with the editor default: `lead` is the
    space's admin (owner), `editor` a plain member (editor), `colleague` is
    in the organization but not in the team (no access), and `other_team` a
    team of the same organization."""
    org = await make_org()
    lead, editor, colleague = [await make_user(org.id) for _ in range(3)]
    team = await make_team(lead, editor, org=org)
    await db.execute(
        text(
            f"UPDATE {S}.user_team SET role_id = :r WHERE team_id = :t AND user_id = :u"
        ),
        {"r": roles["team-owner"], "t": team.id, "u": lead.id},
    )
    space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.editor
    )
    assert space.id is not None
    other_team = await make_team(colleague, org=org)
    cid = await insert_connection(db, space.id, None, lead.id)
    await db.commit()
    return {
        "org": org,
        "lead": lead,
        "editor": editor,
        "colleague": colleague,
        "other_team": other_team,
        "space_id": space.id,
        "cid": cid,
    }


@pytest.fixture
async def world(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> dict[str, Any]:
    return await _team_world(
        db_session, roles, make_org, make_user, make_team, make_space
    )


@pytest.mark.asyncio
async def test_editor_can_share_with_user_team_org(
    client: AsyncClient, db_session: AsyncSession, world: dict[str, Any]
) -> None:
    cid, editor, colleague = world["cid"], world["editor"], world["colleague"]
    org, other_team = world["org"], world["other_team"]
    as_editor = _as(editor.id)

    for body in (
        _share("user", colleague.id, "connection-viewer"),
        _share("team", other_team.id, "connection-editor"),
        _share("organization", org.id, "connection-viewer"),
    ):
        r = await client.post(f"{URL}/{cid}/share", json=body, headers=as_editor)
        assert r.status_code == 200, r.text

    expected = {
        ("user", str(colleague.id), "Authz Test", "connection-viewer"),
        ("team", str(other_team.id), other_team.name, "connection-editor"),
        ("organization", str(org.id), org.name, "connection-viewer"),
    }
    # POST answers with every grant, as GET does.
    assert {
        (g["grantee_type"], g["grantee_id"], g["grantee_name"], g["role"])
        for g in r.json()["grants"]
    } == expected
    listed = await client.get(f"{URL}/{cid}/share", headers=as_editor)
    assert listed.status_code == 200, listed.text
    assert {
        (g["grantee_type"], g["grantee_id"], g["grantee_name"], g["role"])
        for g in listed.json()["grants"]
    } == expected
    assert {row.granted_by for row in await _grants(db_session, cid)} == {editor.id}

    # A user without a name is shown by email.
    await db_session.execute(
        text(f"UPDATE {S}.\"user\" SET firstname = NULL, lastname = '' WHERE id = :u"),
        {"u": colleague.id},
    )
    await db_session.commit()
    listed = await client.get(f"{URL}/{cid}/share", headers=as_editor)
    [user_grant] = [g for g in listed.json()["grants"] if g["grantee_type"] == "user"]
    assert user_grant["grantee_name"] == colleague.email

    # The grant takes effect: the colleague reads the connection now.
    read = await client.get(f"{URL}/{cid}", headers=_as(colleague.id))
    assert read.status_code == 200, read.text


@pytest.mark.asyncio
async def test_viewer_cannot_share(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_space: Callable[..., Awaitable[Space]],
) -> None:
    """In the organization's space (viewer default) a member reads the
    connection but may not share it, list its grants or remove one; someone
    from another organization learns nothing (404)."""
    org = await make_org()
    member, colleague = await make_user(org.id), await make_user(org.id)
    team = await make_team(colleague, org=org)
    org_space = await make_space(SpaceKind.organization, org=org)
    assert org_space.id is not None
    cid = await insert_connection(db_session, org_space.id, None, None)
    await _insert_grant(db_session, roles, cid, "team", team.id, "connection-viewer")
    stranger = await make_user((await make_org()).id)
    await db_session.commit()
    before = await _grants(db_session, cid)

    assert (await client.get(f"{URL}/{cid}", headers=_as(member.id))).status_code == 200
    for user, expected in ((member, 403), (stranger, 404)):
        calls = [
            (
                "POST",
                f"{URL}/{cid}/share",
                _share("user", colleague.id, "connection-viewer"),
            ),
            ("GET", f"{URL}/{cid}/share", None),
            ("DELETE", f"{URL}/{cid}/share/team/{team.id}", None),
        ]
        for method, path, body in calls:
            r = await client.request(method, path, json=body, headers=_as(user.id))
            assert r.status_code == expected, (method, r.text)
    assert await _grants(db_session, cid) == before


@pytest.mark.asyncio
async def test_grantee_outside_org_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    world: dict[str, Any],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
) -> None:
    theirs = await make_org()
    outsider = await make_user(theirs.id)
    foreign_team = await make_team(outsider, org=theirs)
    await db_session.commit()
    cid = world["cid"]

    for grantee_type, grantee_id in (
        ("user", outsider.id),
        ("team", foreign_team.id),
        ("organization", theirs.id),
        ("user", uuid4()),
        ("team", uuid4()),
        ("organization", uuid4()),
    ):
        r = await client.post(
            f"{URL}/{cid}/share",
            json=_share(grantee_type, grantee_id, "connection-viewer"),
            headers=_as(world["editor"].id),
        )
        assert r.status_code == 403, (grantee_type, r.text)
    assert await _grants(db_session, cid) == []


@pytest.mark.asyncio
async def test_upsert_replaces_role(
    client: AsyncClient, db_session: AsyncSession, world: dict[str, Any]
) -> None:
    cid, colleague, lead = world["cid"], world["colleague"], world["lead"]
    as_editor = _as(world["editor"].id)

    # The editor grants viewer, then the space's admin raises it to editor.
    for role, sharer in (
        ("connection-viewer", world["editor"]),
        ("connection-editor", lead),
    ):
        r = await client.post(
            f"{URL}/{cid}/share",
            json=_share("user", colleague.id, role),
            headers=_as(sharer.id),
        )
        assert r.status_code == 200, r.text
    [row] = await _grants(db_session, cid)
    assert (row.grantee_type, row.grantee_id, row.role, row.granted_by) == (
        "user",
        colleague.id,
        "connection-editor",
        lead.id,
    )
    [grant] = (await client.get(f"{URL}/{cid}/share", headers=as_editor)).json()[
        "grants"
    ]
    assert grant["role"] == "connection-editor"

    # Ownership is never granted, nor a role of another type: the body takes
    # connection viewer or editor only.
    for role in ("connection-owner", "layer-viewer", "template-editor"):
        r = await client.post(
            f"{URL}/{cid}/share",
            json=_share("user", colleague.id, role),
            headers=as_editor,
        )
        assert r.status_code == 422, (role, r.text)
    assert [row.role for row in await _grants(db_session, cid)] == ["connection-editor"]


@pytest.mark.asyncio
async def test_delete_grant_404_when_absent(
    client: AsyncClient, db_session: AsyncSession, world: dict[str, Any]
) -> None:
    cid, colleague, lead = world["cid"], world["colleague"], world["lead"]
    as_editor = _as(world["editor"].id)
    # The same grantee on another connection keeps its grant.
    other = await insert_connection(db_session, world["space_id"], None, lead.id)
    await db_session.commit()
    for connection_id in (cid, other):
        r = await client.post(
            f"{URL}/{connection_id}/share",
            json=_share("user", colleague.id, "connection-viewer"),
            headers=as_editor,
        )
        assert r.status_code == 200, r.text

    path = f"{URL}/{cid}/share/user/{colleague.id}"
    absent = await client.delete(
        f"{URL}/{cid}/share/team/{colleague.id}", headers=as_editor
    )
    assert absent.status_code == 404, absent.text
    deleted = await client.delete(path, headers=as_editor)
    assert deleted.status_code == 204, deleted.text
    assert await _grants(db_session, cid) == []
    again = await client.delete(path, headers=as_editor)
    assert again.status_code == 404, again.text
    assert len(await _grants(db_session, other)) == 1


@pytest.mark.asyncio
async def test_viewer_grant_gives_read_not_write(
    client: AsyncClient, db_session: AsyncSession, world: dict[str, Any]
) -> None:
    cid, colleague = world["cid"], world["colleague"]
    as_editor, as_colleague = _as(world["editor"].id), _as(colleague.id)
    share = f"{URL}/{cid}/share"

    assert (await client.get(f"{URL}/{cid}", headers=as_colleague)).status_code == 404
    r = await client.post(
        share, json=_share("user", colleague.id, "connection-viewer"), headers=as_editor
    )
    assert r.status_code == 200, r.text

    read = await client.get(f"{URL}/{cid}", headers=as_colleague)
    assert read.status_code == 200, read.text
    assert read.json()["my_role"] == "viewer"
    renamed = await client.patch(
        f"{URL}/{cid}", json={"name": "Mine now"}, headers=as_colleague
    )
    assert renamed.status_code == 403, renamed.text
    for method, path, body in (
        ("POST", share, _share("organization", world["org"].id, "connection-viewer")),
        ("GET", share, None),
        ("DELETE", f"{share}/user/{colleague.id}", None),
    ):
        r = await client.request(method, path, json=body, headers=as_colleague)
        assert r.status_code == 403, (method, r.text)
    assert [row.role for row in await _grants(db_session, cid)] == ["connection-viewer"]

    # An editor grant: rename and share.
    r = await client.post(
        share, json=_share("user", colleague.id, "connection-editor"), headers=as_editor
    )
    assert r.status_code == 200, r.text
    renamed = await client.patch(
        f"{URL}/{cid}", json={"name": "Renamed"}, headers=as_colleague
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["my_role"] == "editor"
    assert (await client.get(share, headers=as_colleague)).status_code == 200


@pytest.mark.asyncio
async def test_allow_public_needs_share(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    world: dict[str, Any],
) -> None:
    cid, colleague = world["cid"], world["colleague"]
    await _insert_grant(
        db_session, roles, cid, "user", colleague.id, "connection-viewer"
    )
    await db_session.commit()

    refused = await client.patch(
        f"{URL}/{cid}", json={"allow_public": True}, headers=_as(colleague.id)
    )
    assert refused.status_code == 403, refused.text
    allowed = (
        await db_session.execute(
            text(f"SELECT allow_public FROM {S}.connection WHERE id = :c"), {"c": cid}
        )
    ).scalar_one()
    assert allowed is False

    done = await client.patch(
        f"{URL}/{cid}", json={"allow_public": True}, headers=_as(world["editor"].id)
    )
    assert done.status_code == 200, done.text
    assert done.json()["allow_public"] is True


@pytest.mark.asyncio
async def test_share_routes_of_a_trashed_connection_are_404(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    world: dict[str, Any],
) -> None:
    """Even the space's admin, who still sees a trashed item, gets 404: a
    trashed connection is gone for every normal route. Its grants stay, so a
    restore brings them back."""
    cid, colleague = world["cid"], world["colleague"]
    await _insert_grant(
        db_session, roles, cid, "user", colleague.id, "connection-viewer"
    )
    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :c"), {"c": cid}
    )
    await db_session.commit()

    for user in (world["lead"], world["editor"]):
        calls = [
            (
                "POST",
                f"{URL}/{cid}/share",
                _share("team", world["other_team"].id, "connection-viewer"),
            ),
            ("GET", f"{URL}/{cid}/share", None),
            ("DELETE", f"{URL}/{cid}/share/user/{colleague.id}", None),
        ]
        for method, path, body in calls:
            r = await client.request(method, path, json=body, headers=_as(user.id))
            # The connection's own 404, not a route that does not exist.
            assert r.status_code == 404, (method, r.text)
            assert r.json()["detail"] == "Connection not found", (method, r.text)
    assert [
        (row.grantee_type, row.grantee_id) for row in await _grants(db_session, cid)
    ] == [("user", colleague.id)]


@pytest.mark.asyncio
async def test_share_routes_pass_the_url_gate_with_auth_on(
    auth_on: Callable[..., dict[str, str]],
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    world: dict[str, Any],
) -> None:
    """Through the real authorization none of the three routes answers 401:
    each is seeded as it is routed."""
    editor, colleague, cid = world["editor"], world["colleague"], world["cid"]
    await db_session.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": editor.id, "r": roles["organization-editor"]},
    )
    await db_session.commit()
    headers = auth_on(editor.id)

    calls = [
        (
            "POST",
            f"{URL}/{cid}/share",
            _share("user", colleague.id, "connection-viewer"),
            200,
        ),
        ("GET", f"{URL}/{cid}/share", None, 200),
        ("DELETE", f"{URL}/{cid}/share/user/{colleague.id}", None, 204),
    ]
    for method, path, body, expected in calls:
        r = await client.request(method, path, json=body, headers=headers)
        assert r.status_code == expected, (method, r.text)


# --- crud_share's one-grant helpers on another resource type ----------------


@pytest.mark.asyncio
async def test_share_helpers_serve_another_resource_type(
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    make_team: Callable[..., Awaitable[Team]],
    make_folder: Callable[..., Awaitable[Folder]],
) -> None:
    """`upsert_grant`, `list_grants` and `delete_grant` take any resource
    type: on a folder they replace a role, name the grantees, refuse a role
    of another type or a grantee outside the organization, and delete."""
    org = await make_org()
    owner, colleague = await make_user(org.id), await make_user(org.id)
    team = await make_team(colleague, org=org)
    outsider = await make_user((await make_org()).id)
    folder = await make_folder(owner)
    await db_session.commit()
    on_folder: dict[str, Any] = {"resource_type": "folder", "resource_id": folder.id}

    for role in ("folder-viewer", "folder-editor"):
        await crud_share.upsert_grant(
            db_session,
            **on_folder,
            grantee_type="team",
            grantee_id=team.id,
            role=role,
            granted_by=owner.id,
        )
    await crud_share.upsert_grant(
        db_session,
        **on_folder,
        grantee_type="user",
        grantee_id=colleague.id,
        role="folder-viewer",
        granted_by=owner.id,
    )
    expected = {
        ("team", team.id, team.name, "folder-editor"),
        ("user", colleague.id, "Authz Test", "folder-viewer"),
    }

    async def listed() -> set[tuple[str, UUID, str, str]]:
        return {
            (g.grantee_type, g.grantee_id, g.grantee_name, g.role)
            for g in await crud_share.list_grants(db_session, **on_folder)
        }

    assert await listed() == expected

    for grantee_id, role, status_code in (
        (colleague.id, "connection-editor", 400),
        (outsider.id, "folder-viewer", 403),
    ):
        with pytest.raises(HTTPException) as refused:
            await crud_share.upsert_grant(
                db_session,
                **on_folder,
                grantee_type="user",
                grantee_id=grantee_id,
                role=role,
                granted_by=owner.id,
            )
        assert refused.value.status_code == status_code
    assert await listed() == expected

    team_grant = {**on_folder, "grantee_type": "team", "grantee_id": team.id}
    assert await crud_share.delete_grant(db_session, **team_grant) is True
    assert await crud_share.delete_grant(db_session, **team_grant) is False
    assert await listed() == {("user", colleague.id, "Authz Test", "folder-viewer")}
