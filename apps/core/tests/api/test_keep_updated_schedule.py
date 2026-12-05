"""Schedules of kept-updated copies (connectors phase 2 spec 12.1, 12.7, 12.9).

`PUT /layer/{id}/schedule` sets one copy's schedule (write on the layer);
`POST /connection/{id}/schedule/apply` gives the connection's default to every
copy of the entry the caller can write; `PATCH /connection/{id}` stores that
default (write on the connection). Times are checked with the database clock,
as the refresh job checks them: test rows are stamped in SQL, never from
Python's clock.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from core.core.config import Settings, settings
from core.crud.crud_space import space as crud_space
from core.db.models.organization import Organization
from core.db.models.user import User
from core.db.session import session_manager
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection

authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
auth_on = authz_fixtures.auth_on

API = settings.API_V2_STR
S = settings.SCHEMA

EDITS = "edits_since_refresh"


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _schedule_url(layer_id: UUID) -> str:
    return f"{API}/layer/{layer_id}/schedule"


def _apply_url(connection_id: UUID) -> str:
    return f"{API}/connection/{connection_id}/schedule/apply"


@pytest.fixture(autouse=True)
def no_deployment_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's `TZ` never reaches a test; a test that needs one sets it."""
    monkeypatch.setattr(settings, "TZ", None)


async def _home(db: AsyncSession, user_id: UUID) -> tuple[UUID, UUID]:
    """A user's personal space and its home folder."""
    space_id = await _personal_space(db, await db.get(User, user_id))  # type: ignore[arg-type]
    folder_id = await crud_space.ensure_root_folder(db, space_id)
    return space_id, folder_id


async def _layer(
    db: AsyncSession | AsyncConnection, owner: UUID, space_id: UUID, folder_id: UUID
) -> UUID:
    layer_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                "feature_layer_type, feature_layer_geometry_type, updated_at) "
                "VALUES (gen_random_uuid(), 'Roads', :u, :s, :f, 'feature', "
                "'standard', 'line', now()) RETURNING id"
            ),
            {"u": owner, "s": space_id, "f": folder_id},
        )
    ).scalar_one()
    return layer_id


async def _copy(
    db: AsyncSession,
    owner: UUID,
    space_id: UUID,
    folder_id: UUID,
    connection_id: UUID,
    **link: Any,
) -> UUID:
    """A copy of `connection_id` as a refresh leaves it: Updated, its last
    good read at the database's now(), with no edit since. `link` sets more
    `connection_layer` columns."""
    layer_id = await _layer(db, owner, space_id, folder_id)
    values = {
        "refresh_status": "updated",
        **{k: json.dumps(v) if isinstance(v, dict) else v for k, v in link.items()},
    }
    columns = "".join(f", {name}" for name in values)
    params = "".join(f", :{name}" for name in values)
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
            f'last_success_at{columns}) VALUES (:l, :c, \'{{"type_name": "a"}}\', '
            f"now(){params})"
        ),
        {"l": layer_id, "c": connection_id, **values},
    )
    await db.execute(
        text(
            f"UPDATE {S}.layer l SET updated_at = cl.last_success_at "
            f"FROM {S}.connection_layer cl WHERE cl.layer_id = l.id AND l.id = :l"
        ),
        {"l": layer_id},
    )
    await db.commit()
    return layer_id


async def _edit(db: AsyncSession, layer_id: UUID) -> None:
    """An edit in GOAT an hour after the copy's last good read."""
    await db.execute(
        text(
            f"UPDATE {S}.layer l SET updated_at = cl.last_success_at + interval '1 hour' "
            f"FROM {S}.connection_layer cl WHERE cl.layer_id = l.id AND l.id = :l"
        ),
        {"l": layer_id},
    )
    await db.commit()


async def _link(db: AsyncSession, layer_id: UUID) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": layer_id},
        )
    ).one()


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


@pytest.fixture
async def wfs_connection(db_session: AsyncSession, fixture_create_user: UUID) -> UUID:
    return await _wfs(db_session, fixture_create_user)


@pytest.fixture
async def wfs_copy(
    db_session: AsyncSession, fixture_create_user: UUID, wfs_connection: UUID
) -> UUID:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    return await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )


async def _org_member_copy(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> tuple[UUID, UUID, UUID]:
    """A copy and its connection in an organization's space (members get the
    space's default role, viewer), and a member of it: (member, connection,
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
    return member.id, connection_id, copy_id


# --- PUT /layer/{id}/schedule -------------------------------------------------


@pytest.mark.asyncio
async def test_set_daily(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    r = await client.put(
        _schedule_url(wfs_copy), json={"freq": "daily", "tz": "Europe/Berlin"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["freq"] == "daily" and body["tz"] == "Europe/Berlin"
    assert body["time"] is None and body["weekday"] is None
    assert body["next_refresh_at"] is not None
    # At night in the zone sent: 00:00 to 05:00 Berlin.
    local = datetime.fromisoformat(body["next_refresh_at"]).astimezone(
        ZoneInfo("Europe/Berlin")
    )
    assert local.hour < 5
    link = await _link(db_session, wfs_copy)
    assert link.schedule_freq == "daily" and link.schedule_tz == "Europe/Berlin"
    assert link.next_refresh_at == datetime.fromisoformat(body["next_refresh_at"])


@pytest.mark.asyncio
async def test_fixed_time_and_weekly_and_monthly(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    for sent in (
        {"freq": "daily", "time": "06:00", "tz": "UTC"},
        {"freq": "weekly", "weekday": 3, "tz": "UTC"},
        {"freq": "monthly", "monthday": 15, "tz": "UTC"},
        {"freq": "hourly"},
    ):
        r = await client.put(_schedule_url(wfs_copy), json=sent)
        assert r.status_code == 200, r.text
        body = r.json()
        for key, value in sent.items():
            assert body[key] == value, (key, body)
        assert body["next_refresh_at"] is not None
    link = await _link(db_session, wfs_copy)
    assert link.schedule_freq == "hourly"
    # A field the frequency does not use is cleared.
    assert link.schedule_monthday is None and link.schedule_tz is None
    r = await client.put(
        _schedule_url(wfs_copy), json={"freq": "daily", "time": "18:00", "tz": "UTC"}
    )
    next_at = datetime.fromisoformat(r.json()["next_refresh_at"])
    assert next_at.astimezone(timezone.utc).hour == 18
    assert str((await _link(db_session, wfs_copy)).schedule_time) == "18:00:00"


@pytest.mark.asyncio
async def test_bad_zone(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    for tz in ["Mars/Phobos", "", "A" * 200]:
        r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily", "tz": tz})
        assert r.status_code == 422, (tz, r.text)
        assert (await _link(db_session, wfs_copy)).schedule_freq == "off"


@pytest.mark.asyncio
async def test_bad_shapes(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    for sent in (
        {"freq": "weekly"},
        {"freq": "monthly", "monthday": 3},
        {"freq": "daily", "weekday": 2},
        {"freq": "hourly", "time": "06:00"},
        {"freq": "daily", "time": "07:00"},
        {"freq": "yearly"},
    ):
        r = await client.put(_schedule_url(wfs_copy), json=sent)
        assert r.status_code == 422, (sent, r.text)
    assert (await _link(db_session, wfs_copy)).schedule_freq == "off"


@pytest.mark.asyncio
async def test_deployment_zone_is_the_fallback(
    client: AsyncClient,
    db_session: AsyncSession,
    wfs_copy: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a browser zone the slot is at night in `TZ`, and the row keeps
    no zone of its own."""
    monkeypatch.setattr(settings, "TZ", "America/New_York")
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    local = datetime.fromisoformat(r.json()["next_refresh_at"]).astimezone(
        ZoneInfo("America/New_York")
    )
    assert local.hour < 5
    assert (await _link(db_session, wfs_copy)).schedule_tz is None


@pytest.mark.asyncio
async def test_live_layer_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
) -> None:
    wms = await _wfs(
        db_session, fixture_create_user, kind="wms", url="https://example.org/wms"
    )
    space_id, folder_id = await _home(db_session, fixture_create_user)
    live = await _copy(db_session, fixture_create_user, space_id, folder_id, wms)
    plain = await _layer(db_session, fixture_create_user, space_id, folder_id)
    await db_session.commit()
    for layer_id in (live, plain):
        r = await client.put(_schedule_url(layer_id), json={"freq": "daily"})
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "Only copies can be kept updated"


@pytest.mark.asyncio
async def test_copy_of_a_purged_connection_refused(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    """Without its connection a copy has no source to be kept updated from."""
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET connection_id = NULL WHERE layer_id = :l"
        ),
        {"l": wfs_copy},
    )
    await db_session.commit()
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily"})
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_reader_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    member, _, copy_id = await _org_member_copy(db_session, roles, make_org, make_user)
    r = await client.put(
        _schedule_url(copy_id), json={"freq": "daily"}, headers=_as(member)
    )
    assert r.status_code == 403, r.text
    assert (await _link(db_session, copy_id)).schedule_freq == "off"


@pytest.mark.asyncio
async def test_unknown_layer(client: AsyncClient, fixture_create_user: UUID) -> None:
    r = await client.put(
        _schedule_url(UUID("00000000-0000-4000-8000-000000000001")),
        json={"freq": "daily"},
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_edits_since_refresh(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    await _edit(db_session, wfs_copy)
    last_success_at = (await _link(db_session, wfs_copy)).last_success_at
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily"})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert set(detail) == {"code", "since"}
    assert detail["code"] == EDITS
    assert datetime.fromisoformat(detail["since"]) == last_success_at
    assert (await _link(db_session, wfs_copy)).schedule_freq == "off"

    r = await client.put(
        _schedule_url(wfs_copy), json={"freq": "daily", "confirm_replace_edits": True}
    )
    assert r.status_code == 200, r.text
    assert (await _link(db_session, wfs_copy)).schedule_freq == "daily"


@pytest.mark.asyncio
async def test_fresh_import_needs_no_confirm(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """A copy as the import writes it (goatlib `create_layer`): layer and
    link in one transaction, `last_success_at` and `updated_at` both the
    database's now(). Turning it on asks nothing."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    async with session_manager.transaction() as job:
        layer_id = await _layer(job, fixture_create_user, space_id, folder_id)
        await job.execute(
            text(
                f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource) "
                """VALUES (:l, :c, '{"type_name": "a"}')"""
            ),
            {"l": layer_id, "c": wfs_connection},
        )
        await job.execute(
            text(
                f"UPDATE {S}.connection_layer SET source_version = '3:7:abc', "
                "last_success_at = now() WHERE layer_id = :l"
            ),
            {"l": layer_id},
        )
    link = await _link(db_session, layer_id)
    assert link.last_success_at is not None
    r = await client.put(_schedule_url(layer_id), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is not None


@pytest.mark.asyncio
async def test_no_good_read_counts_as_edited(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    """A copy without a recorded good read may hold edits: turning it on
    asks, as the refresh job treats it as edited."""
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET last_success_at = NULL WHERE layer_id = :l"
        ),
        {"l": wfs_copy},
    )
    await db_session.commit()
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == {"code": EDITS, "since": None}


@pytest.mark.asyncio
async def test_edits_ask_only_when_turning_on(
    client: AsyncClient, db_session: AsyncSession, wfs_copy: UUID
) -> None:
    """Changing a schedule that is on already, or turning it off, asks
    nothing: the copy is read-only while it is kept updated."""
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    await _edit(db_session, wfs_copy)
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "weekly", "weekday": 1})
    assert r.status_code == 200, r.text
    r = await client.put(_schedule_url(wfs_copy), json={"freq": "off"})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is None
    assert (await _link(db_session, wfs_copy)).next_refresh_at is None


@pytest.mark.asyncio
async def test_paused_keeps_null(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    paused = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        schedule_freq="daily",
        refresh_status="paused",
        failure_count=3,
    )
    r = await client.put(_schedule_url(paused), json={"freq": "weekly", "weekday": 3})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is None
    link = await _link(db_session, paused)
    assert (link.schedule_freq, link.schedule_weekday) == ("weekly", 3)
    assert link.next_refresh_at is None
    assert (link.refresh_status, link.failure_count) == ("paused", 3)


@pytest.mark.asyncio
async def test_turning_on_again_unpauses(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """Off, then on: the pause ends with the reset, and the copy gets its
    next slot at once."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    paused = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        schedule_freq="daily",
        refresh_status="paused",
        failure_count=3,
    )
    r = await client.put(_schedule_url(paused), json={"freq": "off"})
    assert r.status_code == 200, r.text
    r = await client.put(_schedule_url(paused), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is not None
    link = await _link(db_session, paused)
    assert (link.refresh_status, link.failure_count) == ("updated", 0)
    assert link.next_refresh_at is not None


@pytest.mark.asyncio
async def test_off_paused_copy_turned_on(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """A paused copy whose schedule is already Off: turning it on resets the
    count, and a pending review comes back as the status."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    paused = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        refresh_status="paused",
        failure_count=4,
        review={"reason": "zero_rows", "detail": None},
    )
    r = await client.put(_schedule_url(paused), json={"freq": "hourly"})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is not None
    link = await _link(db_session, paused)
    assert (link.refresh_status, link.failure_count) == ("needs_review", 0)


@pytest.mark.asyncio
async def test_turning_on_resets_the_count(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        failure_count=2,
    )
    r = await client.put(_schedule_url(copy_id), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    assert (await _link(db_session, copy_id)).failure_count == 0
    # A change of a schedule that is on keeps the count.
    await db_session.execute(
        text(f"UPDATE {S}.connection_layer SET failure_count = 2 WHERE layer_id = :l"),
        {"l": copy_id},
    )
    await db_session.commit()
    r = await client.put(_schedule_url(copy_id), json={"freq": "hourly"})
    assert r.status_code == 200, r.text
    assert (await _link(db_session, copy_id)).failure_count == 2


async def _wait_for_a_lock_wait(db: AsyncSession, holder: int) -> None:
    """Until a session waits for a lock the session `holder` (a backend pid)
    holds: the PUT, never another test's session on the same database."""
    for _ in range(100):
        waiting = (
            await db.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE CAST(:holder AS int) = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": holder},
            )
        ).scalar_one()
        if waiting:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the schedule never waited for the row")


@pytest.mark.asyncio
async def test_a_run_ending_meanwhile_is_not_overwritten(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """A run that pauses the copy while the schedule is being set: the
    schedule waits for its row and keeps the pause, never writing back the
    count and status it would have read before."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        schedule_freq="daily",
        failure_count=2,
    )
    async with session_manager.transaction() as run:
        await run.execute(
            text(f"SELECT 1 FROM {S}.connection_layer WHERE layer_id = :l FOR UPDATE"),
            {"l": copy_id},
        )
        put = asyncio.create_task(
            client.put(_schedule_url(copy_id), json={"freq": "weekly", "weekday": 2})
        )
        holder = (await run.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        await _wait_for_a_lock_wait(db_session, holder)
        assert not put.done()
        await run.execute(
            text(
                f"UPDATE {S}.connection_layer SET failure_count = 3, "
                "refresh_status = 'paused', next_refresh_at = NULL WHERE layer_id = :l"
            ),
            {"l": copy_id},
        )
    r = await put
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is None
    link = await _link(db_session, copy_id)
    assert (link.schedule_freq, link.schedule_weekday) == ("weekly", 2)
    assert (link.refresh_status, link.failure_count) == ("paused", 3)


@pytest.mark.asyncio
async def test_stopping_review_keeps_null(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """A geometry hold stops the schedule until a person decides; a 0 rows
    hold keeps it running."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    stopped = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        schedule_freq="daily",
        refresh_status="needs_review",
        review={"reason": "geometry_changed", "detail": None},
    )
    held = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        wfs_connection,
        schedule_freq="daily",
        refresh_status="needs_review",
        review={"reason": "zero_rows", "detail": None},
    )
    r = await client.put(_schedule_url(stopped), json={"freq": "weekly", "weekday": 5})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is None
    assert (await _link(db_session, stopped)).next_refresh_at is None
    r = await client.put(_schedule_url(held), json={"freq": "weekly", "weekday": 5})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is not None


@pytest.mark.asyncio
async def test_child_of_an_ogc_entry_is_a_copy(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
) -> None:
    parent = await _wfs(
        db_session, fixture_create_user, kind="ogc", url="https://example.org/ows"
    )
    child = await _wfs(
        db_session,
        fixture_create_user,
        url="https://example.org/ows",
        parent_id=parent,
    )
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(db_session, fixture_create_user, space_id, folder_id, child)
    r = await client.put(_schedule_url(copy_id), json={"freq": "daily"})
    assert r.status_code == 200, r.text

    from core.crud.crud_keep_updated import copies_of_entry

    copies = await copies_of_entry(db_session, parent)
    assert [c.layer_id for c in copies] == [copy_id]
    assert copies[0].connection_id == child and copies[0].kind == "wfs"
    assert copies[0].schedule_freq == "daily"
    # Copies are found by their entry; a child is none.
    assert await copies_of_entry(db_session, child) == []


@pytest.mark.asyncio
async def test_copies_come_by_name(
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """Rows are locked in layer id order (every copy writer's order) and
    handed out by name, whatever the ids."""
    from core.crud.crud_keep_updated import copies_of_entry

    space_id, folder_id = await _home(db_session, fixture_create_user)
    low, high = sorted(
        [
            await _copy(
                db_session, fixture_create_user, space_id, folder_id, wfs_connection
            )
            for _ in range(2)
        ]
    )
    for layer_id, name in ((low, "b roads"), (high, "A roads")):
        await db_session.execute(
            text(f"UPDATE {S}.layer SET name = :n WHERE id = :l"),
            {"n": name, "l": layer_id},
        )
    await db_session.commit()
    for lock in (False, True):
        async with session_manager.transaction() as conn:
            copies = await copies_of_entry(conn, wfs_connection, lock=lock)
        assert [c.layer_id for c in copies] == [high, low]


@pytest.mark.asyncio
async def test_a_table_copy_is_a_copy(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    """A WFS feature type without a geometry is copied as a table: it is a
    copy all the same, kept updated and found with its entry."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    table = await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.layer SET type = 'table', feature_layer_type = NULL, "
            "feature_layer_geometry_type = NULL WHERE id = :l"
        ),
        {"l": table},
    )
    await db_session.commit()
    r = await client.put(_schedule_url(table), json={"freq": "daily"})
    assert r.status_code == 200, r.text
    assert r.json()["next_refresh_at"] is not None

    from core.crud.crud_keep_updated import copies_of_entry

    copies = await copies_of_entry(db_session, wfs_connection)
    assert [c.layer_id for c in copies] == [table]
    assert copies[0].schedule_freq == "daily"


# --- POST /connection/{id}/schedule/apply --------------------------------------


@pytest.mark.asyncio
async def test_apply_to_an_ogc_entry(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
) -> None:
    """The entry's default reaches its children's copies, also when the
    route is called with a child."""
    parent = await _wfs(
        db_session, fixture_create_user, kind="ogc", url="https://example.org/ows"
    )
    child = await _wfs(
        db_session,
        fixture_create_user,
        url="https://example.org/ows",
        parent_id=parent,
    )
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(db_session, fixture_create_user, space_id, folder_id, child)

    r = await client.post(_apply_url(parent), json={})
    assert r.json() == {"applied": 1, "skipped": 0, "with_edits": 0}
    assert (await _link(db_session, copy_id)).schedule_freq == "daily"

    await client.patch(
        f"{API}/connection/{parent}", json={"default_schedule": {"freq": "hourly"}}
    )
    r = await client.post(_apply_url(child), json={})
    assert r.status_code == 200, r.text
    assert r.json() == {"applied": 1, "skipped": 0, "with_edits": 0}
    assert (await _link(db_session, copy_id)).schedule_freq == "hourly"


@pytest.mark.asyncio
async def test_apply_to_all(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Two copies of the caller's and one of someone else's: the connector's
    default (daily, at night) reaches the two it can write."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    mine = [
        await _copy(
            db_session, fixture_create_user, space_id, folder_id, wfs_connection
        )
        for _ in range(2)
    ]
    other = await make_user(None)
    other_space, other_folder = await _home(db_session, other.id)
    foreign = await _copy(
        db_session, other.id, other_space, other_folder, wfs_connection
    )
    # A live layer of a WMS connection is no copy of this entry.
    wms = await _wfs(
        db_session, fixture_create_user, kind="wms", url="https://example.org/wms"
    )
    await _copy(db_session, fixture_create_user, space_id, folder_id, wms)

    r = await client.post(_apply_url(wfs_connection), json={"tz": "Europe/Berlin"})
    assert r.status_code == 200, r.text
    assert r.json() == {"applied": 2, "skipped": 1, "with_edits": 0}
    for layer_id in mine:
        link = await _link(db_session, layer_id)
        assert link.schedule_freq == "daily" and link.schedule_time is None
        assert link.schedule_tz == "Europe/Berlin"
        assert link.next_refresh_at is not None
    assert (await _link(db_session, foreign)).schedule_freq == "off"


@pytest.mark.asyncio
async def test_apply_uses_the_connection_default(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )
    r = await client.patch(
        f"{API}/connection/{wfs_connection}",
        json={"default_schedule": {"freq": "monthly", "monthday": 5}},
    )
    assert r.status_code == 200, r.text
    r = await client.post(_apply_url(wfs_connection), json={})
    assert r.json() == {"applied": 1, "skipped": 0, "with_edits": 0}
    link = await _link(db_session, copy_id)
    assert (link.schedule_freq, link.schedule_monthday) == ("monthly", 5)


@pytest.mark.asyncio
async def test_apply_leaves_out_copies_with_edits(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    clean = await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )
    edited = await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )
    await _edit(db_session, edited)

    r = await client.post(_apply_url(wfs_connection), json={})
    assert r.status_code == 200, r.text
    assert r.json() == {"applied": 1, "skipped": 0, "with_edits": 1}
    assert (await _link(db_session, clean)).schedule_freq == "daily"
    assert (await _link(db_session, edited)).schedule_freq == "off"

    r = await client.post(
        _apply_url(wfs_connection), json={"confirm_replace_edits": True}
    )
    assert r.json() == {"applied": 2, "skipped": 0, "with_edits": 0}
    assert (await _link(db_session, edited)).schedule_freq == "daily"


@pytest.mark.asyncio
async def test_apply_survives_a_broken_stored_default(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    wfs_connection: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stored default that no longer validates counts as unset: the
    connector's default (daily, at night) is applied, logged once."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    copy_id = await _copy(
        db_session, fixture_create_user, space_id, folder_id, wfs_connection
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET default_schedule = "
            """'{"freq": "weekly", "time": "07:00"}'::jsonb WHERE id = :c"""
        ),
        {"c": wfs_connection},
    )
    await db_session.commit()
    with caplog.at_level(logging.WARNING, logger="core.crud.crud_keep_updated"):
        for _ in range(2):
            r = await client.post(_apply_url(wfs_connection), json={})
            assert r.status_code == 200, r.text
            assert r.json() == {"applied": 1, "skipped": 0, "with_edits": 0}
    link = await _link(db_session, copy_id)
    assert (link.schedule_freq, link.schedule_time) == ("daily", None)
    warnings = [
        rec for rec in caplog.records if rec.name == "core.crud.crud_keep_updated"
    ]
    assert len(warnings) == 1 and str(wfs_connection) in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_apply_bad_zone(
    client: AsyncClient, wfs_connection: UUID, wfs_copy: UUID
) -> None:
    for tz in ["Mars/Phobos", "", "A" * 200]:
        r = await client.post(_apply_url(wfs_connection), json={"tz": tz})
        assert r.status_code == 422, (tz, r.text)


@pytest.mark.asyncio
async def test_apply_needs_read_on_the_connection(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """A member who reads the connection but writes none of its copies
    changes nothing; someone outside the organization does not find it."""
    member, connection_id, copy_id = await _org_member_copy(
        db_session, roles, make_org, make_user
    )
    r = await client.post(_apply_url(connection_id), json={}, headers=_as(member))
    assert r.status_code == 200, r.text
    assert r.json() == {"applied": 0, "skipped": 1, "with_edits": 0}
    assert (await _link(db_session, copy_id)).schedule_freq == "off"

    stranger = await make_user(None)
    await db_session.commit()
    r = await client.post(_apply_url(connection_id), json={}, headers=_as(stranger.id))
    assert r.status_code == 404, r.text


# --- the connection's default -------------------------------------------------


@pytest.mark.asyncio
async def test_default_schedule_patch(
    client: AsyncClient,
    db_session: AsyncSession,
    wfs_connection: UUID,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    url = f"{API}/connection/{wfs_connection}"
    r = await client.patch(
        url, json={"default_schedule": {"freq": "weekly", "weekday": 3}}
    )
    assert r.status_code == 200, r.text
    expected = {"freq": "weekly", "time": None, "weekday": 3, "monthday": None}
    assert r.json()["default_schedule"] == expected
    read = (await client.get(url)).json()
    assert read["default_schedule"] == expected
    assert "reached_at" in read
    listed = (await client.get(f"{API}/connection")).json()["items"]
    [item] = [i for i in listed if i["id"] == str(wfs_connection)]
    assert item["default_schedule"] == expected

    # A rename leaves it; null gives the connector's default back.
    r = await client.patch(url, json={"name": "Roads"})
    assert r.json()["default_schedule"] == expected
    r = await client.patch(url, json={"default_schedule": None})
    assert r.status_code == 200, r.text
    assert r.json()["default_schedule"] is None

    for bad in ({"freq": "weekly"}, {"freq": "daily", "time": "07:00"}):
        r = await client.patch(url, json={"default_schedule": bad})
        assert r.status_code == 422, (bad, r.text)

    member, connection_id, _ = await _org_member_copy(
        db_session, roles, make_org, make_user
    )
    r = await client.patch(
        f"{API}/connection/{connection_id}",
        json={"default_schedule": {"freq": "daily"}},
        headers=_as(member),
    )
    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_default_schedule_belongs_to_the_entry(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
) -> None:
    """A service of an OGC services entry takes no default of its own: the
    entry's governs its copies."""
    parent = await _wfs(
        db_session, fixture_create_user, kind="ogc", url="https://example.org/ows"
    )
    child = await _wfs(
        db_session,
        fixture_create_user,
        url="https://example.org/ows",
        parent_id=parent,
    )
    r = await client.patch(
        f"{API}/connection/{child}", json={"default_schedule": {"freq": "hourly"}}
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == (
        "The default schedule belongs to the OGC services entry this service is "
        "part of: set it on the entry."
    )
    assert (await client.get(f"{API}/connection/{child}")).json()[
        "default_schedule"
    ] is None
    r = await client.patch(
        f"{API}/connection/{parent}", json={"default_schedule": {"freq": "hourly"}}
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_default_schedule_takes_no_zone(
    client: AsyncClient, wfs_connection: UUID
) -> None:
    """The default is a choice of slot, not of zone: each copy keeps the
    zone of whoever applies it. A zone sent with it is not stored."""
    r = await client.patch(
        f"{API}/connection/{wfs_connection}",
        json={"default_schedule": {"freq": "daily", "tz": "Europe/Berlin"}},
    )
    assert r.status_code == 200, r.text
    assert "tz" not in r.json()["default_schedule"]


# --- the URL gate and the TZ setting ------------------------------------------


@pytest.mark.asyncio
async def test_routes_pass_the_url_gate_with_auth_on(
    auth_on: Callable[..., dict[str, str]],
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Called by an organization editor through the real authorization:
    neither route answers 401, so both are seeded as they are routed."""
    org = await make_org()
    member = await make_user(org.id)
    await db_session.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": member.id, "r": roles["organization-editor"]},
    )
    await db_session.commit()
    connection_id = await _wfs(db_session, member.id)
    space_id, folder_id = await _home(db_session, member.id)
    copy_id = await _copy(db_session, member.id, space_id, folder_id, connection_id)
    headers = auth_on(member.id)

    r = await client.put(
        _schedule_url(copy_id), json={"freq": "daily"}, headers=headers
    )
    assert r.status_code == 200, r.text
    r = await client.post(_apply_url(connection_id), json={}, headers=headers)
    assert r.status_code == 200, r.text


@pytest.mark.unit
def test_tz_setting(caplog: pytest.LogCaptureFixture) -> None:
    assert Settings(TZ="Europe/Berlin").TZ == "Europe/Berlin"
    with caplog.at_level(logging.WARNING):
        assert Settings(TZ="").TZ is None
        assert not caplog.records
        assert Settings(TZ="Mars/Phobos").TZ is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "Mars/Phobos" in caplog.records[0].getMessage()
