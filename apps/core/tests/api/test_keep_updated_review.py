"""Reviewing a held refresh, and the places a copy's columns are used
(connectors phase 2 spec 12.5, 12.6).

`POST /layer/{id}/review` (write on the layer) answers the copy's review:
Keep it empty, Refresh anyway, Turn off, Import as new layer, or replacement
columns for the places a removed column is used. `GET
/layer/{id}/columns-in-use` (read on the layer) lists those places. Times are
checked with the database clock, as the refresh job checks them.
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from core.core.config import settings
from core.crud import crud_keep_updated
from core.crud.crud_space import space as crud_space
from core.db.models.organization import Organization
from core.db.models.user import User
from core.endpoints.v2 import layer as layer_endpoints
from fastapi import HTTPException
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection

authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org

API = settings.API_V2_STR
S = settings.SCHEMA

REVIEW_CHANGED = {"code": "review_changed"}
HIDDEN = "In a project you cannot open"


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _review_url(layer_id: UUID) -> str:
    return f"{API}/layer/{layer_id}/review"


def _columns_url(layer_id: UUID) -> str:
    return f"{API}/layer/{layer_id}/columns-in-use"


def _style(**symbol: Any) -> dict[str, Any]:
    return {"version": "1.0.0", "kind": "vector", "symbol": symbol}


LABELS = _style(fill={"color": "#00aa00"}, label={"text": "{betreiber}", "size": 12})


@pytest.fixture(autouse=True)
def no_deployment_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's `TZ` never reaches a test."""
    monkeypatch.setattr(settings, "TZ", None)


async def _home(db: AsyncSession, user_id: UUID) -> tuple[UUID, UUID]:
    space_id = await _personal_space(db, await db.get(User, user_id))  # type: ignore[arg-type]
    folder_id = await crud_space.ensure_root_folder(db, space_id)
    return space_id, folder_id


async def _wfs(
    db: AsyncSession, user_id: UUID, space_id: UUID, folder_id: UUID
) -> UUID:
    connection_id = await insert_connection(
        db,
        space_id,
        folder_id,
        user_id,
        kind="wfs",
        delivery="server",
        url="https://example.org/wfs",
    )
    await db.commit()
    return connection_id


async def _copy(
    db: AsyncSession,
    owner: UUID,
    space_id: UUID,
    folder_id: UUID,
    connection_id: UUID,
    **link: Any,
) -> UUID:
    """A copy of `connection_id` named Spielplätze, its last good read at the
    database's now(). `link` sets more `connection_layer` columns."""
    layer_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                "feature_layer_type, feature_layer_geometry_type, updated_at) "
                "VALUES (gen_random_uuid(), 'Spielplätze', :u, :s, :f, 'feature', "
                "'standard', 'point', now()) RETURNING id"
            ),
            {"u": owner, "s": space_id, "f": folder_id},
        )
    ).scalar_one()
    values = {
        "refresh_status": "updated",
        **{k: json.dumps(v) if isinstance(v, dict) else v for k, v in link.items()},
    }
    columns = "".join(f", {name}" for name in values)
    params = "".join(f", :{name}" for name in values)
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
            f"last_success_at{columns}) VALUES (:l, :c, "
            f'\'{{"type_name": "ave:spielplatz"}}\', now(){params})'
        ),
        {"l": layer_id, "c": connection_id, **values},
    )
    await db.commit()
    return layer_id


def _held(reason: str, **detail: Any) -> dict[str, Any]:
    """The columns a held run leaves (`refresh.finish_columns`); the slot is
    left out (NULL)."""
    return {
        "refresh_status": "needs_review",
        "review": {"reason": reason, "detail": detail or None},
        "schedule_freq": "daily",
        "failure_count": 1,
    }


async def _link(db: AsyncSession, layer_id: UUID) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": layer_id},
        )
    ).one()


async def _now(db: AsyncSession) -> Any:
    return (await db.execute(text("SELECT now()"))).scalar_one()


@pytest.fixture
async def home(db_session: AsyncSession, fixture_create_user: UUID) -> dict[str, UUID]:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    connection_id = await _wfs(db_session, fixture_create_user, space_id, folder_id)
    return {
        "user": fixture_create_user,
        "space": space_id,
        "folder": folder_id,
        "connection": connection_id,
    }


async def _held_copy(
    db: AsyncSession, home: dict[str, UUID], reason: str, **link: Any
) -> UUID:
    columns = {**_held(reason, **link.pop("detail", {})), **link}
    return await _copy(
        db, home["user"], home["space"], home["folder"], home["connection"], **columns
    )


async def _project(
    db: AsyncSession, owner: UUID, space_id: UUID, folder_id: UUID, name: str
) -> UUID:
    project_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.project (id, user_id, space_id, folder_id, name, "
                "updated_at) VALUES (gen_random_uuid(), :u, :s, :f, :n, now()) "
                "RETURNING id"
            ),
            {"u": owner, "s": space_id, "f": folder_id, "n": name},
        )
    ).scalar_one()
    return project_id


async def _layer_project(
    db: AsyncSession,
    layer_id: UUID,
    project_id: UUID,
    style: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
) -> int:
    """A project layer of the copy with a named style."""
    lp_id: int = (
        await db.execute(
            text(
                f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", '
                "query, updated_at) VALUES (:l, :p, 'Spielplätze', 0, "
                "CAST(:q AS jsonb), now()) RETURNING id"
            ),
            {"l": layer_id, "p": project_id, "q": json.dumps(query) if query else None},
        )
    ).scalar_one()
    if style is not None:
        await db.execute(
            text(
                f"INSERT INTO {S}.layer_style (layer_project_id, name, document) "
                "VALUES (:lp, 'Style 1', CAST(:d AS jsonb))"
            ),
            {"lp": lp_id, "d": json.dumps(style)},
        )
    return lp_id


async def _publish(
    db: AsyncSession,
    project_id: UUID,
    lp_id: int,
    layer_id: UUID,
    style: dict[str, Any],
) -> None:
    """A published version of the project showing the layer in `style`."""
    config = {
        "layers": [
            {
                "id": lp_id,
                "layer_id": str(layer_id),
                "name": "Spielplätze",
                "properties": None,
            }
        ],
        "styles": {str(lp_id): [{"document": style}]},
    }
    await db.execute(
        text(
            f"INSERT INTO {S}.project_public (project_id, config, updated_at) "
            "VALUES (:p, CAST(:c AS jsonb), now())"
        ),
        {"p": project_id, "c": json.dumps(config)},
    )


async def _named_style(db: AsyncSession, lp_id: int) -> Any:
    return (
        await db.execute(
            text(
                f"SELECT id, document, revision FROM {S}.layer_style "
                "WHERE layer_project_id = :lp"
            ),
            {"lp": lp_id},
        )
    ).one()


async def _workflow(db: AsyncSession, project_id: UUID, layer_id: UUID) -> UUID:
    config = {
        "nodes": [
            {
                "id": "n1",
                "type": "dataset",
                "data": {
                    "type": "dataset",
                    "layerId": str(layer_id),
                    "filter": {
                        "op": "and",
                        "expressions": [
                            {"id": "e1", "attribute": "betreiber", "value": "Stadt"}
                        ],
                    },
                },
            }
        ],
        "edges": [],
    }
    workflow_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.workflow (id, project_id, name, config, is_default, "
                "updated_at) VALUES (gen_random_uuid(), :p, 'Analyse', "
                "CAST(:c AS jsonb), false, now()) RETURNING id"
            ),
            {"p": project_id, "c": json.dumps(config)},
        )
    ).scalar_one()
    return workflow_id


async def _org_member_copy(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
    **link: Any,
) -> tuple[UUID, UUID, UUID]:
    """A copy in an organization's shared space (members get the space's
    default role, viewer), its owner and a member: (owner, member, copy)."""
    org = await make_org()
    admin, member = await make_user(org.id), await make_user(org.id)
    await db.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": admin.id, "r": roles["organization-owner"]},
    )
    space_id = (
        await db.execute(
            text(
                f"SELECT id FROM {S}.space WHERE kind = 'organization' "
                "AND organization_id = :o"
            ),
            {"o": org.id},
        )
    ).scalar_one()
    folder_id = await crud_space.ensure_root_folder(db, space_id)
    connection_id = await _wfs(db, admin.id, space_id, folder_id)
    copy_id = await _copy(db, admin.id, space_id, folder_id, connection_id, **link)
    return admin.id, member.id, copy_id


# --- keep_empty, refresh_anyway, turn_off ----------------------------------


@pytest.mark.asyncio
async def test_keep_empty(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The next run keeps an empty read, and it runs now; the review stays
    until it does."""
    copy_id = await _held_copy(db_session, home, "zero_rows")
    r = await client.post(_review_url(copy_id), json={"action": "keep_empty"})
    assert r.status_code == 200, r.text
    link = await _link(db_session, copy_id)
    assert link.waive_check == "zero_rows"
    assert link.next_refresh_at is not None
    assert link.next_refresh_at <= await _now(db_session)
    assert link.review["reason"] == "zero_rows"
    assert link.refresh_status == "needs_review"
    assert set(r.json()) == {"schedule"}
    assert r.json()["schedule"]["freq"] == "daily"


@pytest.mark.asyncio
async def test_refresh_anyway(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    r = await client.post(_review_url(copy_id), json={"action": "refresh_anyway"})
    assert r.status_code == 200, r.text
    link = await _link(db_session, copy_id)
    assert link.waive_check == "column_removed"
    assert link.next_refresh_at <= await _now(db_session)
    assert link.schedule_freq == "daily"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["geometry_changed", "zero_rows", "column_removed", "owner_missing"]
)
async def test_turn_off_answers_any_review(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID], reason: str
) -> None:
    """Turn off is the way out of every review: Keep updated Off, the copy
    kept, its review, count and waived check gone."""
    copy_id = await _held_copy(
        db_session, home, reason, failure_count=2, waive_check="zero_rows"
    )
    r = await client.post(_review_url(copy_id), json={"action": "turn_off"})
    assert r.status_code == 200, r.text
    assert r.json()["schedule"]["freq"] == "off"
    assert r.json()["schedule"]["next_refresh_at"] is None
    link = await _link(db_session, copy_id)
    assert link.schedule_freq == "off"
    assert link.next_refresh_at is None
    assert link.review is None
    assert link.refresh_status == "updated"
    assert link.failure_count == 0
    assert link.waive_check is None


@pytest.mark.asyncio
async def test_turn_off_a_paused_copy(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A copy without a review can be turned off too; its pause ends."""
    copy_id = await _copy(
        db_session,
        home["user"],
        home["space"],
        home["folder"],
        home["connection"],
        schedule_freq="daily",
        refresh_status="paused",
        failure_count=3,
    )
    r = await client.post(_review_url(copy_id), json={"action": "turn_off"})
    assert r.status_code == 200, r.text
    link = await _link(db_session, copy_id)
    assert (link.schedule_freq, link.refresh_status, link.failure_count) == (
        "off",
        "updated",
        0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("keep_empty", "column_removed"),
        ("keep_empty", None),
        ("refresh_anyway", "zero_rows"),
        ("import_as_new", "column_removed"),
        ("apply_replacements", "geometry_changed"),
        ("apply_replacements", None),
    ],
)
async def test_another_review_is_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    reason: str | None,
) -> None:
    """An action answers one review; the copy holds another one (a run
    ended since the dialog opened) or none: 409, nothing changed."""

    async def _must_not_run(**_kw: Any) -> str:
        raise AssertionError("nothing is imported")

    monkeypatch.setattr(layer_endpoints, "execute_process", _must_not_run)
    if reason is None:
        copy_id = await _copy(
            db_session,
            home["user"],
            home["space"],
            home["folder"],
            home["connection"],
            schedule_freq="daily",
        )
    else:
        copy_id = await _held_copy(
            db_session, home, reason, detail={"columns": ["betreiber"]}
        )
    before = await _link(db_session, copy_id)
    body: dict[str, Any] = {"action": action}
    if action == "apply_replacements":
        body["replacements"] = {"betreiber": "traeger"}
    r = await client.post(_review_url(copy_id), json=body)
    assert r.status_code == 409, r.text
    assert r.json() == {"detail": REVIEW_CHANGED}
    assert await _link(db_session, copy_id) == before


@pytest.mark.asyncio
async def test_bad_bodies(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Turn into table is not offered yet; replacements go with Apply only,
    and Apply needs them."""
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    for body in (
        {"action": "turn_into_table"},
        {"action": "apply_replacements"},
        {"action": "apply_replacements", "replacements": {}},
        {"action": "apply_replacements", "replacements": {"betreiber": ""}},
        {"action": "refresh_anyway", "replacements": {"betreiber": "traeger"}},
    ):
        r = await client.post(_review_url(copy_id), json=body)
        assert r.status_code == 422, (body, r.text)
    assert (await _link(db_session, copy_id)).waive_check is None


@pytest.mark.asyncio
async def test_only_copies_are_reviewed(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    plain: UUID = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                "feature_layer_type, updated_at) VALUES (gen_random_uuid(), 'P', :u, "
                ":s, :f, 'feature', 'standard', now()) RETURNING id"
            ),
            {"u": home["user"], "s": home["space"], "f": home["folder"]},
        )
    ).scalar_one()
    await db_session.commit()
    r = await client.post(_review_url(plain), json={"action": "turn_off"})
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "Only copies can be kept updated"


# --- import_as_new ---------------------------------------------------------


@pytest.mark.asyncio
async def test_import_as_new(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new copy of the same feature type with the same schedule, in the old
    layer's folder and in no project (P24); the old layer keeps its copy and
    is turned off."""
    submitted: list[dict[str, Any]] = []

    async def _started(**kwargs: Any) -> str:
        submitted.append(kwargs)
        return "job-1"

    monkeypatch.setattr(layer_endpoints, "execute_process", _started)
    copy_id = await _held_copy(
        db_session,
        home,
        "geometry_changed",
        schedule_freq="weekly",
        schedule_weekday=3,
        schedule_tz="Europe/Berlin",
        failure_count=2,
    )
    r = await client.post(_review_url(copy_id), json={"action": "import_as_new"})
    assert r.status_code == 200, r.text
    assert r.json() == {"job_id": "job-1"}

    [call] = submitted
    assert call["process_id"] == "layer_import"
    assert call["inputs"] == {
        "connection_id": str(home["connection"]),
        "type_name": "ave:spielplatz",
        "folder_id": str(home["folder"]),
        "name": "Spielplätze",
        "schedule": {
            "freq": "weekly",
            "time": None,
            "weekday": 3,
            "monthday": None,
            "tz": "Europe/Berlin",
        },
    }
    assert "project_id" not in call["inputs"]
    link = await _link(db_session, copy_id)
    assert link.schedule_freq == "off"
    assert link.next_refresh_at is None
    assert link.review is None
    assert (link.refresh_status, link.failure_count) == ("updated", 0)


@pytest.mark.asyncio
async def test_import_as_new_that_cannot_start_changes_nothing(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _refused(**_kw: Any) -> str:
        raise HTTPException(
            status_code=502, detail="Failed to start 'layer_import' job"
        )

    monkeypatch.setattr(layer_endpoints, "execute_process", _refused)
    copy_id = await _held_copy(db_session, home, "geometry_changed")
    before = await _link(db_session, copy_id)
    r = await client.post(_review_url(copy_id), json={"action": "import_as_new"})
    assert r.status_code == 502, r.text
    assert await _link(db_session, copy_id) == before


@pytest.mark.asyncio
async def test_import_as_new_needs_a_feature_type(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a feature type the import would copy the service's first one."""

    async def _must_not_run(**_kw: Any) -> str:
        raise AssertionError("nothing is imported")

    monkeypatch.setattr(layer_endpoints, "execute_process", _must_not_run)
    copy_id = await _held_copy(db_session, home, "geometry_changed")
    await db_session.execute(
        text(f"UPDATE {S}.connection_layer SET resource = '{{}}' WHERE layer_id = :l"),
        {"l": copy_id},
    )
    await db_session.commit()
    before = await _link(db_session, copy_id)
    r = await client.post(_review_url(copy_id), json={"action": "import_as_new"})
    assert r.status_code == 400, r.text
    assert await _link(db_session, copy_id) == before


# --- apply_replacements ----------------------------------------------------


@pytest.mark.asyncio
async def test_apply_without_projects(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A copy in no project: only the dataset's own style changes."""
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.layer_style (layer_id, name, document) "
            "VALUES (:l, 'Default', CAST(:d AS jsonb))"
        ),
        {"l": copy_id, "d": json.dumps(LABELS)},
    )
    await db_session.commit()
    r = await client.post(
        _review_url(copy_id),
        json={"action": "apply_replacements", "replacements": {"betreiber": "traeger"}},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"projects_changed": 0, "published_project_ids": []}
    dataset = (
        await db_session.execute(
            text(f"SELECT document FROM {S}.layer_style WHERE layer_id = :l"),
            {"l": copy_id},
        )
    ).scalar_one()
    assert dataset["symbol"]["label"]["text"] == "{traeger}"
    assert (await _link(db_session, copy_id)).next_refresh_at <= await _now(db_session)


@pytest.mark.asyncio
async def test_apply_replacements(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The label field changes in both projects showing the layer, in a map
    of a report that locked its style and in the dataset's own style; the
    copy refreshes now. Every published project still showing the old column
    is named, changed by Apply or not, until it is published again."""
    owner, space_id, folder_id = home["user"], home["space"], home["folder"]
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    gruen = await _project(db_session, owner, space_id, folder_id, "Grünflächenplan")
    bedarf = await _project(db_session, owner, space_id, folder_id, "Spielplatzbedarf")
    lp_gruen = await _layer_project(db_session, copy_id, gruen, style=LABELS)
    lp_bedarf = await _layer_project(
        db_session,
        copy_id,
        bedarf,
        style=_style(label={"text": "{name}: {betreiber}"}),
        query={"op": "=", "args": [{"property": "betreiber"}, "Stadt"]},
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.layer_style (layer_id, name, document) "
            "VALUES (:l, 'Default', CAST(:d AS jsonb))"
        ),
        {"l": copy_id, "d": json.dumps(LABELS)},
    )
    report_id = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.report_layout (id, project_id, name, config, "
                "is_default, is_predefined, updated_at) VALUES (gen_random_uuid(), "
                ":p, 'Atlas', CAST(:c AS jsonb), false, false, now()) RETURNING id"
            ),
            {
                "p": gruen,
                "c": json.dumps(
                    {
                        "elements": [
                            {
                                "id": "m1",
                                "type": "map",
                                "config": {
                                    "locked_layer_ids": [lp_gruen],
                                    "locked_layer_styles": {str(lp_gruen): LABELS},
                                },
                            }
                        ]
                    }
                ),
            },
        )
    ).scalar_one()
    await _publish(db_session, gruen, lp_gruen, copy_id, LABELS)
    # Published, then edited: Apply changes nothing of it, yet its published
    # version still shows the column.
    edited = await _project(db_session, owner, space_id, folder_id, "Altplan")
    lp_edited = await _layer_project(
        db_session, copy_id, edited, style=_style(fill={"color": "#ff0000"})
    )
    await _publish(db_session, edited, lp_edited, copy_id, LABELS)
    # Published again after a fix: nothing to offer.
    clean = await _project(db_session, owner, space_id, folder_id, "Neuplan")
    lp_clean = await _layer_project(
        db_session, copy_id, clean, style=_style(fill={"color": "#0000ff"})
    )
    await _publish(
        db_session, clean, lp_clean, copy_id, _style(label={"text": "{traeger}"})
    )
    await db_session.commit()
    style_before = await _named_style(db_session, lp_gruen)

    r = await client.post(
        _review_url(copy_id),
        json={"action": "apply_replacements", "replacements": {"betreiber": "traeger"}},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "projects_changed": 2,
        "published_project_ids": sorted(str(p) for p in (gruen, edited)),
    }

    style = await _named_style(db_session, lp_gruen)
    assert style.document["symbol"]["label"]["text"] == "{traeger}"
    assert style.revision == style_before.revision + 1
    kept = (
        await db_session.execute(
            text(
                f"SELECT document FROM {S}.layer_style_revision "
                "WHERE style_id = :s AND revision = :r"
            ),
            {"s": style.id, "r": style.revision},
        )
    ).scalar_one()
    assert kept == style.document
    other = await _named_style(db_session, lp_bedarf)
    assert other.document["symbol"]["label"]["text"] == "{name}: {traeger}"
    query = (
        await db_session.execute(
            text(f"SELECT query FROM {S}.layer_project WHERE id = :lp"),
            {"lp": lp_bedarf},
        )
    ).scalar_one()
    assert query == {"op": "=", "args": [{"property": "traeger"}, "Stadt"]}
    dataset = (
        await db_session.execute(
            text(f"SELECT document FROM {S}.layer_style WHERE layer_id = :l"),
            {"l": copy_id},
        )
    ).scalar_one()
    assert dataset["symbol"]["label"]["text"] == "{traeger}"
    report = (
        await db_session.execute(
            text(f"SELECT config, revision FROM {S}.report_layout WHERE id = :r"),
            {"r": report_id},
        )
    ).one()
    locked = report.config["elements"][0]["config"]["locked_layer_styles"]
    assert locked[str(lp_gruen)]["symbol"]["label"]["text"] == "{traeger}"
    assert report.revision == 2
    link = await _link(db_session, copy_id)
    assert link.next_refresh_at <= await _now(db_session)
    assert link.waive_check is None


@pytest.mark.asyncio
async def test_labels_off(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """None turns the use off: the labels go, the rest of the style stays."""
    owner, space_id, folder_id = home["user"], home["space"], home["folder"]
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    project = await _project(db_session, owner, space_id, folder_id, "Plan")
    lp_id = await _layer_project(db_session, copy_id, project, style=LABELS)
    await db_session.commit()
    r = await client.post(
        _review_url(copy_id),
        json={"action": "apply_replacements", "replacements": {"betreiber": None}},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"projects_changed": 1, "published_project_ids": []}
    document = (await _named_style(db_session, lp_id)).document
    assert document["symbol"] == {"fill": {"color": "#00aa00"}}


@pytest.mark.asyncio
async def test_replacements_for_another_column_are_refused(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The review names the columns a run found gone; a replacement for
    another one answers an older review."""
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["traeger"]}
    )
    before = await _link(db_session, copy_id)
    r = await client.post(
        _review_url(copy_id),
        json={"action": "apply_replacements", "replacements": {"betreiber": "name"}},
    )
    assert r.status_code == 409, r.text
    assert r.json() == {"detail": REVIEW_CHANGED}
    assert await _link(db_session, copy_id) == before


async def _store_properties(
    db: AsyncSession, layer_id: UUID, lp_id: int, layer: Any, project_layer: Any
) -> None:
    """Style documents stored as the layer's and the project layer's
    `properties` (the pre-named-styles places)."""
    await db.execute(
        text(f"UPDATE {S}.layer SET properties = CAST(:p AS jsonb) WHERE id = :l"),
        {"p": json.dumps(layer), "l": layer_id},
    )
    await db.execute(
        text(
            f"UPDATE {S}.layer_project SET properties = CAST(:p AS jsonb) "
            "WHERE id = :lp"
        ),
        {"p": json.dumps(project_layer), "lp": lp_id},
    )
    await db.commit()


async def _properties(db: AsyncSession, layer_id: UUID, lp_id: int) -> tuple[Any, Any]:
    layer = (
        await db.execute(
            text(f"SELECT properties FROM {S}.layer WHERE id = :l"), {"l": layer_id}
        )
    ).scalar_one()
    project_layer = (
        await db.execute(
            text(f"SELECT properties FROM {S}.layer_project WHERE id = :lp"),
            {"lp": lp_id},
        )
    ).scalar_one()
    return layer, project_layer


LEGACY = {
    "color_field": {"name": "betreiber", "type": "string"},
    "text_label": {"field": "betreiber", "size": 12},
}


@pytest.mark.asyncio
async def test_apply_rewrites_stored_properties(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The layer's and a project layer's `properties` are rewritten through
    the style check: a check that finds the rewrite broken refuses Apply and
    keeps both; otherwise both name the replacement."""
    owner, space_id, folder_id = home["user"], home["space"], home["folder"]
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    project = await _project(db_session, owner, space_id, folder_id, "Plan")
    lp_id = await _layer_project(db_session, copy_id, project)
    await _store_properties(db_session, copy_id, lp_id, LABELS, LABELS)
    body = {"action": "apply_replacements", "replacements": {"betreiber": "traeger"}}

    real_errors = crud_keep_updated._errors

    def broken_when_replaced(document: Any) -> set[str]:
        return {"broken"} if "traeger" in json.dumps(document) else set()

    monkeypatch.setattr(crud_keep_updated, "_errors", broken_when_replaced)
    r = await client.post(_review_url(copy_id), json=body)
    assert r.status_code == 422, r.text
    assert await _properties(db_session, copy_id, lp_id) == (LABELS, LABELS)

    monkeypatch.setattr(crud_keep_updated, "_errors", real_errors)
    r = await client.post(_review_url(copy_id), json=body)
    assert r.status_code == 200, r.text
    assert r.json()["projects_changed"] == 1
    layer, project_layer = await _properties(db_session, copy_id, lp_id)
    assert layer["symbol"]["label"]["text"] == "{traeger}"
    assert project_layer["symbol"]["label"]["text"] == "{traeger}"


@pytest.mark.asyncio
async def test_apply_keeps_properties_it_would_empty(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Turning the column off in a document that is nothing but that use
    would leave no document: the stored one stays. A document with more in
    it loses only the use (legacy properties here)."""
    owner, space_id, folder_id = home["user"], home["space"], home["folder"]
    copy_id = await _held_copy(
        db_session, home, "column_removed", detail={"columns": ["betreiber"]}
    )
    project = await _project(db_session, owner, space_id, folder_id, "Plan")
    lp_id = await _layer_project(db_session, copy_id, project)
    only_the_use = {"text": "{betreiber}", "size": 12}
    await _store_properties(db_session, copy_id, lp_id, only_the_use, LEGACY)
    r = await client.post(
        _review_url(copy_id),
        json={"action": "apply_replacements", "replacements": {"betreiber": None}},
    )
    assert r.status_code == 200, r.text
    assert await _properties(db_session, copy_id, lp_id) == (only_the_use, {})
    assert r.json()["projects_changed"] == 1


class _Recorded:
    """A connection that records what it is asked to run."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, statement: Any, params: dict[str, Any]) -> Any:
        self.statements.append((str(statement), params))
        return None


@pytest.mark.asyncio
async def test_reads_adapter_translates_goatlib_parameters() -> None:
    """`$n` and one-word casts become binds; a quoted cast raises before
    anything runs."""
    db = _Recorded()
    reads = crud_keep_updated._Reads(db)  # type: ignore[arg-type]
    await reads._run(
        "SELECT 1 WHERE id = $1 AND x = ANY($2::integer[]) AND t = $3::int4 "
        "AND j @? '$.a ? (@ == $id)'",
        ["a", [1], 2],
    )
    assert db.statements == [
        (
            "SELECT 1 WHERE id = :p1 AND x = ANY(CAST(:p2 AS integer[])) AND "
            "t = CAST(:p3 AS int4) AND j @? '$.a ? (@ == $id)'",
            {"p1": "a", "p2": [1], "p3": 2},
        )
    ]
    with pytest.raises(ValueError):
        await reads._run('SELECT $1::"T"', ["a"])
    assert len(db.statements) == 1


# --- columns in use, and who may do what -----------------------------------


@pytest.mark.asyncio
async def test_columns_in_use(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """The review's columns by default: a labels place and a workflow place
    in a project the member can open, and a place in one they cannot, named
    only by kind. A viewer may look, not act."""
    owner, member, copy_id = await _org_member_copy(
        db_session,
        roles,
        make_org,
        make_user,
        **_held("column_removed", columns=["betreiber"]),
    )
    layer = (
        await db_session.execute(
            text(f"SELECT space_id, folder_id FROM {S}.layer WHERE id = :l"),
            {"l": copy_id},
        )
    ).one()
    shared = await _project(
        db_session, owner, layer.space_id, layer.folder_id, "Grünflächenplan"
    )
    await _layer_project(db_session, copy_id, shared, style=LABELS)
    workflow_id = await _workflow(db_session, shared, copy_id)
    own_space, own_folder = await _home(db_session, owner)
    private = await _project(db_session, owner, own_space, own_folder, "Geheim")
    await _layer_project(db_session, copy_id, private, style=LABELS)
    await db_session.commit()

    r = await client.get(_columns_url(copy_id), headers=_as(member))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "columns": {
            "betreiber": [
                {"kind": "labels", "label": HIDDEN},
                {
                    "kind": "labels",
                    "label": "Labels of Spielplätze in project Grünflächenplan",
                    "project_id": str(shared),
                    "project_name": "Grünflächenplan",
                    "workflow_id": None,
                    "published": False,
                    "replaceable": True,
                },
                {
                    "kind": "workflow",
                    "label": "Workflow Analyse in project Grünflächenplan",
                    "project_id": str(shared),
                    "project_name": "Grünflächenplan",
                    "workflow_id": str(workflow_id),
                    "published": False,
                    "replaceable": False,
                },
            ]
        }
    }
    # The owner opens both projects; named columns replace the review's.
    r = await client.get(
        _columns_url(copy_id), params={"columns": "betreiber,name"}, headers=_as(owner)
    )
    places = r.json()["columns"]["betreiber"]
    assert HIDDEN not in [p["label"] for p in places]
    assert len(places) == 3
    assert set(r.json()["columns"]) == {"betreiber"}

    before = await _link(db_session, copy_id)
    r = await client.post(
        _review_url(copy_id), json={"action": "turn_off"}, headers=_as(member)
    )
    assert r.status_code == 403, r.text
    assert await _link(db_session, copy_id) == before


@pytest.mark.asyncio
async def test_columns_in_use_without_a_review(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    copy_id = await _copy(
        db_session, home["user"], home["space"], home["folder"], home["connection"]
    )
    r = await client.get(_columns_url(copy_id))
    assert r.status_code == 200, r.text
    assert r.json() == {"columns": {}}


@pytest.mark.asyncio
async def test_columns_in_use_of_an_unknown_layer(
    client: AsyncClient, fixture_create_user: UUID
) -> None:
    r = await client.get(_columns_url(UUID("00000000-0000-4000-8000-000000000001")))
    assert r.status_code == 404, r.text
