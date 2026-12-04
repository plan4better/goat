"""The Keep updated tab, the refresh log and the badge counts (connectors
phase 2 spec 8, 12.7, 14).

`GET /connection/{id}/kept-updated` lists the copies of the entry the caller
can read, with a control only where they can write; `GET
/connection/{id}/refreshes` is the Last refreshes log, grouped by batch, with
runs of layers the caller cannot read left out; `GET /connection` carries the
counts the rail and All connections badge. A copy whose refresh_status is
NULL (made by the import, nothing ran yet) reads as Updated everywhere. Run
times are stamped in SQL, as the refresh engine stamps them.
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.organization import Organization
from core.db.models.user import User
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


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _tab_url(connection_id: UUID) -> str:
    return f"{API}/connection/{connection_id}/kept-updated"


def _log_url(connection_id: UUID) -> str:
    return f"{API}/connection/{connection_id}/refreshes"


async def _home(db: AsyncSession, user_id: UUID) -> tuple[UUID, UUID]:
    space_id = await _personal_space(db, await db.get(User, user_id))  # type: ignore[arg-type]
    folder_id = await crud_space.ensure_root_folder(db, space_id)
    return space_id, folder_id


async def _wfs(db: AsyncSession, user_id: UUID, **cols: Any) -> UUID:
    space_id, folder_id = await _home(db, user_id)
    connection_id = await insert_connection(
        db,
        space_id,
        folder_id,
        user_id,
        kind=cols.pop("kind", "wfs"),
        delivery="server",
        url=cols.pop("url", "https://example.org/wfs"),
        **cols,
    )
    await db.commit()
    return connection_id


async def _copy(
    db: AsyncSession,
    owner: UUID,
    space_id: UUID,
    folder_id: UUID,
    connection_id: UUID,
    *,
    name: str = "Roads",
    type_name: str = "roads",
    **link: Any,
) -> UUID:
    """A copy of `connection_id`: Updated, its last good read at the
    database's now(), unless `link` sets other `connection_layer` columns
    (`refresh_status=None` writes NULL, as the import leaves it)."""
    layer_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                "feature_layer_type, feature_layer_geometry_type, updated_at) "
                "VALUES (gen_random_uuid(), :n, :u, :s, :f, 'feature', "
                "'standard', 'line', now()) RETURNING id"
            ),
            {"n": name, "u": owner, "s": space_id, "f": folder_id},
        )
    ).scalar_one()
    values = {
        "refresh_status": "updated",
        **{k: json.dumps(v) if isinstance(v, dict) else v for k, v in link.items()},
    }
    columns = "".join(f", {column}" for column in values)
    params = "".join(f", :{column}" for column in values)
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
            f"last_success_at{columns}) VALUES (:l, :c, CAST(:r AS jsonb), "
            f"now(){params})"
        ),
        {
            "l": layer_id,
            "c": connection_id,
            "r": json.dumps({"type_name": type_name}),
            **values,
        },
    )
    await db.commit()
    return layer_id


async def _run(
    db: AsyncSession,
    layer_id: UUID,
    connection_id: UUID,
    batch_id: UUID,
    *,
    started: str = "1 hour",
    seconds: int | None = 40,
    trigger: str = "schedule",
    outcome: str = "ok",
    reason: str | None = None,
    message: str | None = None,
    rows: int | None = None,
    requested_by: UUID | None = None,
) -> None:
    """A run that started `started` ago and took `seconds` (None: still
    running)."""
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_refresh_run (layer_id, connection_id, "
            "batch_id, trigger, started_at, finished_at, outcome, reason, message, "
            "rows, requested_by) VALUES (:l, :c, :b, :t, "
            "now() - CAST(:started AS interval), "
            "CASE WHEN CAST(:secs AS int) IS NULL THEN NULL ELSE "
            "now() - CAST(:started AS interval) + make_interval(secs => :secs) END, "
            ":o, :reason, :m, :rows, :by)"
        ),
        {
            "l": layer_id,
            "c": connection_id,
            "b": batch_id,
            "t": trigger,
            "started": started,
            "secs": seconds,
            "o": outcome,
            "reason": reason,
            "m": message,
            "rows": rows,
            "by": requested_by,
        },
    )
    await db.commit()


async def _set_status(db: AsyncSession, connection_id: UUID, status: str) -> None:
    await db.execute(
        text(
            f"UPDATE {S}.connection SET status = :s, "
            "reached_at = now() - interval '2 days' WHERE id = :id"
        ),
        {"id": connection_id, "s": status},
    )
    await db.commit()


@pytest.fixture
async def entry(db_session: AsyncSession, fixture_create_user: UUID) -> UUID:
    return await _wfs(db_session, fixture_create_user)


async def _org_entry(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    """A connection and a copy in an organization's space, whose members get
    the space's default role (viewer): (admin, member, space, connection,
    copy)."""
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
    connection_id = await insert_connection(
        db,
        space_id,
        folder_id,
        admin.id,
        kind="wfs",
        delivery="server",
        url="https://example.org/wfs",
    )
    await db.commit()
    copy_id = await _copy(db, admin.id, space_id, folder_id, connection_id)
    return admin.id, member.id, space_id, connection_id, copy_id


# --- GET /connection/{id}/kept-updated ----------------------------------------


@pytest.mark.asyncio
async def test_tab_rows(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    updated = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, name="Alpha"
    )
    paused = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        name="Beta",
        type_name="beta",
        schedule_freq="daily",
        refresh_status="paused",
        failure_count=3,
    )

    r = await client.get(_tab_url(entry))
    assert r.status_code == 200, r.text
    body = r.json()
    rows = {row["layer_id"]: row for row in body["rows"]}
    assert [row["name"] for row in body["rows"]] == ["Alpha", "Beta"]
    assert {row["refresh_status"] for row in body["rows"]} == {"updated", "paused"}
    assert rows[str(paused)]["refresh_status"] == "paused"
    assert rows[str(paused)]["failure_count"] == 3
    assert rows[str(paused)]["source_item"] == "beta"
    assert rows[str(paused)]["schedule"]["freq"] == "daily"
    assert rows[str(updated)]["schedule"]["freq"] == "off"
    assert rows[str(updated)]["review"] is None
    assert rows[str(updated)]["rows"] is None
    assert rows[str(updated)]["projects"] == []
    assert all(row["can_write"] for row in body["rows"])
    assert body["banner"]["kind"] == "paused"
    assert body["banner"]["layer_ids"] == [str(paused)]
    assert body["banner"]["connection_status"] == "unknown"
    assert body["issue_count"] == 1
    # No stored default: the connector's (daily, at night) both times.
    assert body["default_schedule"]["freq"] == "daily"
    assert body["connector_default"] == {
        "freq": "daily",
        "time": None,
        "weekday": None,
        "monthday": None,
    }


@pytest.mark.asyncio
async def test_tab_default_schedule_is_the_stored_one(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    connection_id = await _wfs(
        db_session,
        fixture_create_user,
        default_schedule={"freq": "weekly", "weekday": 2},
    )
    r = await client.get(_tab_url(connection_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["default_schedule"]["freq"] == "weekly"
    assert body["default_schedule"]["weekday"] == 2
    assert body["connector_default"]["freq"] == "daily"
    assert body["rows"] == [] and body["banner"] is None and body["issue_count"] == 0


@pytest.mark.asyncio
async def test_tab_null_status_reads_as_updated(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    """A copy the import made keeps refresh_status NULL until its first run:
    it is fine, nothing ran yet."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        refresh_status=None,
        schedule_freq="daily",
    )
    body = (await client.get(_tab_url(entry))).json()
    assert body["rows"][0]["refresh_status"] == "updated"
    assert body["banner"] is None
    assert body["issue_count"] == 0


@pytest.mark.asyncio
async def test_tab_reader_sees_rows_without_control(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    admin, member, space_id, connection_id, copy_id = await _org_entry(
        db_session, roles, make_org, make_user
    )
    r = await client.get(_tab_url(connection_id), headers=_as(member))
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    assert [row["layer_id"] for row in rows] == [str(copy_id)]
    assert all(row["can_write"] is False for row in rows)

    r = await client.get(_tab_url(connection_id), headers=_as(admin))
    assert all(row["can_write"] is True for row in r.json()["rows"])


@pytest.mark.asyncio
async def test_tab_leaves_out_copies_the_caller_cannot_read(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """A copy someone else keeps in their own space is in no row, no banner,
    no count and no badge."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    mine = await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    other = await make_user(None)
    other_space, other_folder = await _home(db_session, other.id)
    await _copy(
        db_session,
        other.id,
        other_space,
        other_folder,
        entry,
        schedule_freq="daily",
        refresh_status="paused",
    )

    body = (await client.get(_tab_url(entry))).json()
    assert [row["layer_id"] for row in body["rows"]] == [str(mine)]
    assert body["banner"] is None and body["issue_count"] == 0
    read = (await client.get(f"{API}/connection/{entry}")).json()
    assert read["paused_count"] == 0 and read["needs_review_count"] == 0


@pytest.mark.asyncio
async def test_tab_leaves_out_live_layers_and_trashed_copies(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    kept = await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    trashed = await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    await db_session.execute(
        text(f"UPDATE {S}.layer SET deleted_at = now() WHERE id = :id"),
        {"id": trashed},
    )
    await db_session.commit()
    wms = await _wfs(
        db_session, fixture_create_user, kind="wms", url="https://example.org/wms"
    )
    await _copy(db_session, fixture_create_user, space_id, folder_id, wms)

    body = (await client.get(_tab_url(entry))).json()
    assert [row["layer_id"] for row in body["rows"]] == [str(kept)]
    assert (await client.get(_tab_url(wms))).json()["rows"] == []


@pytest.mark.asyncio
async def test_tab_feature_count_review_and_projects(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    """`rows` is the latest good read's; `review` comes as stored; `projects`
    names the live projects showing the layer."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    review = {
        "reason": "zero_rows",
        "detail": {"rows_before": 812, "anything": ["kept", "as", "stored"]},
    }
    copy_id = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        schedule_freq="daily",
        refresh_status="needs_review",
        review=review,
    )
    older, newer, held = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await _run(db_session, copy_id, entry, older, started="3 days", rows=700)
    await _run(db_session, copy_id, entry, newer, started="2 days", rows=812)
    await _run(
        db_session,
        copy_id,
        entry,
        held,
        started="1 day",
        outcome="held",
        reason="zero_rows",
        rows=0,
    )
    for name, deleted in (("Zebra plan", False), ("Atlas", False), ("Gone", True)):
        project_id = (
            await db_session.execute(
                text(
                    f"INSERT INTO {S}.project (id, user_id, space_id, folder_id, "
                    "name, updated_at, deleted_at) VALUES (gen_random_uuid(), :u, "
                    ":s, :f, :n, now(), CASE WHEN :d THEN now() END) RETURNING id"
                ),
                {
                    "u": fixture_create_user,
                    "s": space_id,
                    "f": folder_id,
                    "n": name,
                    "d": deleted,
                },
            )
        ).scalar_one()
        await db_session.execute(
            text(
                f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", '
                "updated_at) VALUES (:l, :p, 'Roads', 0, now())"
            ),
            {"l": copy_id, "p": project_id},
        )
    await db_session.commit()

    body = (await client.get(_tab_url(entry))).json()
    row = body["rows"][0]
    assert row["rows"] == 812
    assert row["review"] == review
    assert row["refresh_status"] == "needs_review"
    assert row["projects"] == ["Atlas", "Zebra plan"]
    assert body["banner"]["kind"] == "zero_rows"
    assert body["banner"]["layer_ids"] == [str(copy_id)]
    assert body["issue_count"] == 1


@pytest.mark.asyncio
async def test_banner_priority(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    """geometry_changed, paused, unreachable, column_removed, zero_rows,
    refreshing: each copy fixed in turn shows the next."""
    space_id, folder_id = await _home(db_session, fixture_create_user)

    async def copy(**link: Any) -> UUID:
        return await _copy(
            db_session,
            fixture_create_user,
            space_id,
            folder_id,
            entry,
            schedule_freq="daily",
            **link,
        )

    def held(reason: str) -> dict[str, Any]:
        return {
            "refresh_status": "needs_review",
            "review": {"reason": reason, "detail": {}},
        }

    refreshing = await copy(refresh_status="refreshing")
    zero = await copy(**held("zero_rows"))
    column = await copy(**held("column_removed"))
    paused = await copy(refresh_status="paused")
    geometry = await copy(**held("geometry_changed"))
    await _set_status(db_session, entry, "failed")

    async def banner() -> Any:
        body = (await client.get(_tab_url(entry))).json()
        return body["banner"], body["issue_count"]

    async def fixed(layer_id: UUID) -> None:
        await db_session.execute(
            text(
                f"UPDATE {S}.connection_layer SET refresh_status = 'updated', "
                "review = NULL WHERE layer_id = :l"
            ),
            {"l": layer_id},
        )
        await db_session.commit()

    shown, issues = await banner()
    assert shown["kind"] == "geometry_changed" and issues == 4
    assert shown["layer_ids"] == [str(geometry)]
    await fixed(geometry)
    shown, issues = await banner()
    assert shown["kind"] == "paused" and issues == 3
    assert shown["connection_status"] == "failed"
    assert shown["reached_at"] is not None
    await fixed(paused)
    shown, _ = await banner()
    assert shown["kind"] == "unreachable"
    # The scheduled copies drawn from the failing connection.
    assert set(shown["layer_ids"]) == {
        str(layer_id) for layer_id in (refreshing, zero, column, paused, geometry)
    }
    assert shown["connection_status"] == "failed"
    await _set_status(db_session, entry, "ok")
    shown, issues = await banner()
    assert shown["kind"] == "column_removed" and issues == 2
    assert shown["layer_ids"] == [str(column)]
    await fixed(column)
    assert (await banner())[0]["kind"] == "zero_rows"
    await fixed(zero)
    shown, issues = await banner()
    assert shown["kind"] == "refreshing" and issues == 0
    assert shown["layer_ids"] == [str(refreshing)]
    await fixed(refreshing)
    assert (await banner()) == (None, 0)


@pytest.mark.asyncio
async def test_unreachable_needs_a_scheduled_copy(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    """A failing connection whose copies are all Off refreshes nothing: no
    banner in this tab."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    await _set_status(db_session, entry, "failed")
    assert (await client.get(_tab_url(entry))).json()["banner"] is None


@pytest.mark.asyncio
async def test_tab_of_an_ogc_entry_and_its_child(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
) -> None:
    """The copies of a WFS service in an OGC services entry are the entry's:
    the tab reads the same through the entry and through the service."""
    parent = await _wfs(
        db_session, fixture_create_user, kind="ogc", url="https://example.org/ows"
    )
    space_id, folder_id = await _home(db_session, fixture_create_user)
    child = await insert_connection(
        db_session,
        space_id,
        folder_id,
        fixture_create_user,
        kind="wfs",
        delivery="server",
        url="https://example.org/ows",
        parent_id=parent,
    )
    await db_session.commit()
    copy_id = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        child,
        schedule_freq="daily",
        refresh_status="paused",
    )
    await _set_status(db_session, child, "needs_sign_in")
    by_entry = (await client.get(_tab_url(parent))).json()
    by_child = (await client.get(_tab_url(child))).json()
    assert by_entry == by_child
    assert [row["layer_id"] for row in by_entry["rows"]] == [str(copy_id)]
    # The banner speaks of the connection the copy is drawn from.
    assert by_entry["banner"]["kind"] == "paused"
    assert by_entry["banner"]["connection_status"] == "needs_sign_in"
    # The badge counts sit on the entry and its service alike.
    for connection_id in (parent, child):
        read = (await client.get(f"{API}/connection/{connection_id}")).json()
        assert read["paused_count"] == 1


@pytest.mark.asyncio
async def test_tab_and_log_refused_to_strangers(
    client: AsyncClient,
    db_session: AsyncSession,
    entry: UUID,
    make_user: Callable[..., Awaitable[User]],
) -> None:
    stranger = await make_user(None)
    await db_session.commit()
    for url in (_tab_url(entry), _log_url(entry)):
        r = await client.get(url, headers=_as(stranger.id))
        assert r.status_code == 404, r.text


# --- GET /connection/{id}/refreshes -------------------------------------------


@pytest.mark.asyncio
async def test_refresh_log_grouped(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    alpha = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, name="Alpha"
    )
    beta = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, name="Beta"
    )
    nightly, manual = uuid.uuid4(), uuid.uuid4()
    # One scheduled batch of two runs: Beta started first.
    await _run(db_session, alpha, entry, nightly, started="2 days", seconds=30, rows=10)
    await _run(
        db_session,
        beta,
        entry,
        nightly,
        started="2 days 00:00:10",
        seconds=None,
        outcome="failed",
        reason="unreachable",
        message="Could not reach example.org",
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_refresh_run SET finished_at = started_at + "
            "interval '5 seconds 600 milliseconds' WHERE layer_id = :l"
        ),
        {"l": beta},
    )
    await db_session.commit()
    # A manual run of mine, still running.
    await _run(
        db_session,
        alpha,
        entry,
        manual,
        started="1 minute",
        seconds=None,
        trigger="manual",
        outcome="running",
        requested_by=fixture_create_user,
    )

    r = await client.get(_log_url(entry))
    assert r.status_code == 200, r.text
    batches = r.json()
    assert [batch["batch_id"] for batch in batches] == [str(manual), str(nightly)]

    running = batches[0]
    assert running["trigger"] == "manual"
    assert running["started_by_me"] is True
    assert running["finished_at"] is None
    assert running["runs"] == [
        {
            "layer_id": str(alpha),
            "layer_name": "Alpha",
            "outcome": "running",
            "reason": None,
            "rows": None,
            "seconds": None,
            "message": None,
        }
    ]

    night = batches[1]
    assert night["trigger"] == "schedule"
    assert night["started_by_me"] is False
    assert night["finished_at"] is not None
    # Newest first within the batch too.
    assert [run["layer_name"] for run in night["runs"]] == ["Alpha", "Beta"]
    assert night["runs"][0]["outcome"] == "ok"
    assert night["runs"][0]["rows"] == 10
    assert night["runs"][0]["seconds"] == 30
    assert night["runs"][1]["outcome"] == "failed"
    assert night["runs"][1]["reason"] == "unreachable"
    assert night["runs"][1]["message"] == "Could not reach example.org"
    assert night["runs"][1]["seconds"] == 5
    assert night["started_at"] < night["finished_at"]


@pytest.mark.asyncio
async def test_refresh_log_hides_unreadable_runs(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Runs of layers the caller cannot read are left out; a batch of only
    such runs is gone, and does not take a place under `limit`."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    mine = await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    other = await make_user(None)
    other_space, other_folder = await _home(db_session, other.id)
    theirs = await _copy(db_session, other.id, other_space, other_folder, entry)
    mixed, hidden, old = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await _run(db_session, mine, entry, mixed, started="3 hours")
    await _run(db_session, theirs, entry, mixed, started="3 hours")
    await _run(db_session, theirs, entry, hidden, started="2 hours")
    await _run(db_session, mine, entry, old, started="1 day")

    batches = (await client.get(_log_url(entry), params={"limit": 2})).json()
    assert [batch["batch_id"] for batch in batches] == [str(mixed), str(old)]
    assert [run["layer_id"] for run in batches[0]["runs"]] == [str(mine)]
    # Another entry's runs are not this entry's.
    other_entry = await _wfs(db_session, fixture_create_user)
    assert (await client.get(_log_url(other_entry))).json() == []


@pytest.mark.asyncio
async def test_refresh_log_limit(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(db_session, fixture_create_user, space_id, folder_id, entry)
    for hours in range(1, 4):
        await _run(db_session, copy_id, entry, uuid.uuid4(), started=f"{hours} hours")
    assert len((await client.get(_log_url(entry))).json()) == 3
    assert len((await client.get(_log_url(entry), params={"limit": 1})).json()) == 1
    for limit in (0, 101):
        r = await client.get(_log_url(entry), params={"limit": limit})
        assert r.status_code == 422, r.text


# --- the badge counts ---------------------------------------------------------


@pytest.mark.asyncio
async def test_list_counts(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        schedule_freq="daily",
        refresh_status="paused",
    )
    await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        refresh_status="needs_review",
        review={"reason": "geometry_changed", "detail": {}},
    )
    await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, refresh_status=None
    )
    quiet = await _wfs(db_session, fixture_create_user)
    await _copy(db_session, fixture_create_user, space_id, folder_id, quiet)

    r = await client.get(f"{API}/connection")
    assert r.status_code == 200, r.text
    items = {item["id"]: item for item in r.json()["items"]}
    assert items[str(entry)]["paused_count"] == 1
    assert items[str(entry)]["needs_review_count"] == 1
    assert items[str(entry)]["review_danger"] is True
    assert items[str(quiet)]["paused_count"] == 0
    assert items[str(quiet)]["needs_review_count"] == 0
    assert items[str(quiet)]["review_danger"] is False

    read = (await client.get(f"{API}/connection/{entry}")).json()
    assert (
        read["paused_count"],
        read["needs_review_count"],
        read["review_danger"],
    ) == (
        1,
        1,
        True,
    )


@pytest.mark.asyncio
async def test_list_counts_zero_rows_is_no_danger(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    entry: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        refresh_status="needs_review",
        review={"reason": "zero_rows", "detail": {}},
    )
    read = (await client.get(f"{API}/connection/{entry}")).json()
    assert read["needs_review_count"] == 1 and read["review_danger"] is False
