"""What the connection's own lifecycle does to its kept-updated copies
(connectors phase 2 spec 12.7, 12.10).

- Saving the connection's address or sign-in (apply) un-pauses the entry's
  paused copies and queues them now; a rename keeps them paused.
- A trashed entry's copies are skipped by the dispatcher (`source_trashed`,
  nothing counted); restoring it resumes them at their next slot.
- Purging it turns its copies, and its services' copies, off: Source
  missing, schedule Off.

Times are checked with the database clock, as the refresh job checks them.

The dispatcher tick (`_claim`) and the purge pass (`_purge_connections`) act on
the whole worker schema, so they also touch due copies or long-trashed
connections earlier tests left there; no test asserts on those rows, and the
test schema is per xdist worker.
"""

import asyncio
import json
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.user import User
from cryptography.fernet import Fernet
from goatlib.config.postgres import asyncpg_connect_args
from goatlib.connections.refresh_store import Capacity, claim_due
from goatlib.connections.schedule import Schedule, next_refresh_at
from goatlib.tasks.purge_trash import (
    PurgeTrashOutput,
    PurgeTrashParams,
    PurgeTrashTask,
)
from goatlib.tools.base import ToolSettings
from goatlib.utils.credentials import postgres_uri
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import _personal_space, insert_connection

API = settings.API_V2_STR
S = settings.SCHEMA
DAILY = {"schedule_freq": "daily", "schedule_time": time(6, 0)}
WIDE = Capacity(total=100, per_connection=100, per_host=100)


@pytest.fixture(autouse=True)
def secrets_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sign-in is encrypted with a fresh key; no private hosts; the host's
    `TZ` never reaches a test."""
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(key))
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "")
    monkeypatch.setattr(settings, "TZ", None)


async def _home(db: AsyncSession, user_id: UUID) -> tuple[UUID, UUID]:
    space_id = await _personal_space(db, await db.get(User, user_id))  # type: ignore[arg-type]
    folder_id = await crud_space.ensure_root_folder(db, space_id)
    return space_id, folder_id


async def _signed_in_wfs(client: AsyncClient, space_id: UUID) -> UUID:
    """A WFS connection with a basic sign-in, created as the web creates it."""
    response = await client.post(
        f"{API}/connection",
        json={
            "name": "Spielplätze",
            "kind": "wfs",
            "url": "https://example.org/wfs",
            "space_id": str(space_id),
            "delivery": "server",
            "auth_kind": "basic",
            "secret": {"username": "goat", "password": "old-password"},
        },
    )
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


class _Sql:
    """A `connection_layer` value given as SQL (a time by the database's
    clock)."""

    def __init__(self, sql: str) -> None:
        self.sql = sql


async def _copy(
    db: AsyncSession,
    owner: UUID,
    space_id: UUID,
    folder_id: UUID,
    connection_id: UUID,
    **link: Any,
) -> UUID:
    """A copy of `connection_id`, its last good read at the database's
    now(). `link` sets more `connection_layer` columns (SQL text for a value
    wrapped in `_sql`)."""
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
    plain = {k: v for k, v in link.items() if not isinstance(v, _Sql)}
    raw = {k: v.sql for k, v in link.items() if isinstance(v, _Sql)}
    values = {k: json.dumps(v) if isinstance(v, dict) else v for k, v in plain.items()}
    columns = "".join(f", {name}" for name in [*values, *raw])
    params = "".join(f", :{name}" for name in values) + "".join(
        f", {sql}" for sql in raw.values()
    )
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
            f'last_success_at{columns}) VALUES (:l, :c, \'{{"type_name": "a"}}\', '
            f"now(){params})"
        ),
        {"l": layer_id, "c": connection_id, **values},
    )
    await db.commit()
    return layer_id


def _paused(**more: Any) -> dict[str, Any]:
    """A copy the third failed run paused: its slot cleared."""
    return {
        **DAILY,
        "refresh_status": "paused",
        "failure_count": 3,
        "next_refresh_at": None,
        **more,
    }


async def _link(db: AsyncSession, layer_id: UUID) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": layer_id},
        )
    ).one()


async def _now(db: AsyncSession) -> datetime:
    value: datetime = (await db.execute(text("SELECT now()"))).scalar_one()
    return value


async def _apply(
    client: AsyncClient, connection_id: UUID, body: dict[str, Any]
) -> None:
    response = await client.post(f"{API}/connection/{connection_id}/apply", json=body)
    assert response.status_code == 200, response.text


NEW_PASSWORD = {
    "auth_kind": "basic",
    "secret": {"username": "goat", "password": "new-password"},
}


# --- saving the sign-in or address (spec 12.7) ---------------------------------


@pytest.mark.asyncio
async def test_signin_save_unpauses(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    paused = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, **_paused()
    )
    # Two failures so far: counting toward the pause, not paused, so the save
    # leaves it alone (it resets only what the pause froze).
    failing = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **DAILY,
        refresh_status="updated",
        failure_count=2,
        next_refresh_at=_Sql("now() + interval '5 hours'"),
    )
    before = await _link(db_session, failing)

    await _apply(client, entry, NEW_PASSWORD)

    after = await _now(db_session)
    link = await _link(db_session, paused)
    assert link.refresh_status == "updated"
    assert link.failure_count == 0
    assert link.next_refresh_at is not None and link.next_refresh_at <= after
    assert link.schedule_freq == "daily"
    assert link.review is None
    untouched = await _link(db_session, failing)
    assert untouched._mapping == before._mapping


@pytest.mark.asyncio
async def test_a_new_address_unpauses_a_service_of_an_ogc_entry(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """The entry's copies include its services' copies: a sign-in or address
    saved on the OGC services entry restarts them."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    parent = await insert_connection(
        db_session,
        space_id,
        folder_id,
        fixture_create_user,
        kind="ogc",
        delivery="server",
        url="https://example.org/ows",
    )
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
    paused = await _copy(
        db_session, fixture_create_user, space_id, folder_id, child, **_paused()
    )

    await _apply(client, parent, {"url": "https://example.org/ows/v2"})

    link = await _link(db_session, paused)
    assert (link.refresh_status, link.failure_count) == ("updated", 0)
    assert link.next_refresh_at is not None
    assert link.next_refresh_at <= await _now(db_session)


@pytest.mark.asyncio
async def test_a_paused_copy_keeps_its_review(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """The save answers the pause, not a review: a review stays for the person
    to answer, and the copy shows Needs review again (as the engine's own
    status rule does). A review that stops the schedule keeps it stopped."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    zero_rows = {"reason": "zero_rows", "detail": {}}
    geometry = {"reason": "geometry_changed", "detail": {"from": "point"}}
    held = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **_paused(review=zero_rows),
    )
    stopped = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **_paused(review=geometry),
    )

    await _apply(client, entry, NEW_PASSWORD)

    now = await _now(db_session)
    link = await _link(db_session, held)
    assert (link.refresh_status, link.failure_count) == ("needs_review", 0)
    assert link.review == zero_rows
    assert link.next_refresh_at is not None and link.next_refresh_at <= now
    link = await _link(db_session, stopped)
    assert (link.refresh_status, link.failure_count) == ("needs_review", 0)
    assert link.review == geometry
    assert link.next_refresh_at is None


@pytest.mark.asyncio
async def test_a_paused_copy_a_retry_left_held_is_unpaused_too(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """A Retry of a paused copy that ends held writes Needs review, keeps
    the count at the pause and leaves no slot: still paused by the engine's
    rule. The save un-pauses it like any paused copy; the review stays."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    zero_rows = {"reason": "zero_rows", "detail": {}}
    held = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **_paused(refresh_status="needs_review", review=zero_rows),
    )
    stopped = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **_paused(
            refresh_status="needs_review",
            review={"reason": "column_removed", "detail": {"columns": ["a"]}},
        ),
    )
    # At the pause but with a run going on: the run decides.
    running = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **_paused(refresh_status="refreshing"),
    )
    # At the pause count but Off: an Off copy has nothing to pause.
    off = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        schedule_freq="off",
        refresh_status="updated",
        failure_count=3,
        next_refresh_at=None,
    )
    before = await _link(db_session, running)
    off_before = await _link(db_session, off)

    await _apply(client, entry, NEW_PASSWORD)

    now = await _now(db_session)
    link = await _link(db_session, held)
    assert (link.refresh_status, link.failure_count) == ("needs_review", 0)
    assert link.review == zero_rows
    assert link.next_refresh_at is not None and link.next_refresh_at <= now
    link = await _link(db_session, stopped)
    assert (link.refresh_status, link.failure_count) == ("needs_review", 0)
    assert link.next_refresh_at is None
    assert (await _link(db_session, running))._mapping == before._mapping
    assert (await _link(db_session, off))._mapping == off_before._mapping


@pytest.mark.asyncio
async def test_name_change_keeps_paused(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    paused = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, **_paused()
    )
    before = await _link(db_session, paused)

    response = await client.patch(f"{API}/connection/{entry}", json={"name": "B"})
    assert response.status_code == 200, response.text
    # A rename through apply changes neither the address nor the sign-in.
    await _apply(client, entry, {"name": "C"})

    assert (await _link(db_session, paused))._mapping == before._mapping


@pytest.mark.asyncio
async def test_a_kept_sign_in_keeps_paused(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """Apply without a typed secret keeps the stored sign-in and the same
    address: nothing was fixed, so the pause stays."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    paused = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, **_paused()
    )
    before = await _link(db_session, paused)

    await _apply(client, entry, {"auth_kind": "basic"})

    assert (await _link(db_session, paused))._mapping == before._mapping


@pytest.mark.asyncio
async def test_another_entrys_paused_copy_stays_paused(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    other = await _signed_in_wfs(client, space_id)
    theirs = await _copy(
        db_session, fixture_create_user, space_id, folder_id, other, **_paused()
    )
    before = await _link(db_session, theirs)

    await _apply(client, entry, NEW_PASSWORD)

    assert (await _link(db_session, theirs))._mapping == before._mapping


# --- trash and restore (spec 12.10) ---------------------------------------------


async def _asyncpg() -> asyncpg.Connection:
    """A plain asyncpg connection to the test database, as goatlib's engine
    and tasks connect."""
    return await asyncpg.connect(
        postgres_uri(
            settings.POSTGRES_USER,
            settings.POSTGRES_PASSWORD,
            settings.POSTGRES_SERVER,
            settings.POSTGRES_PORT,
            settings.POSTGRES_DB,
        ),
        **asyncpg_connect_args("goat-core-test", settings.POSTGRES_TRANSACTION_POOLER),
    )


async def _claim(now: datetime) -> None:
    """One dispatcher tick at `now` on this schema, as Task 14's engine runs
    it. The dispatch lock is database-wide, so a tick held elsewhere on the
    test database is waited out."""
    pg = await _asyncpg()
    try:
        for _ in range(50):
            claims = await claim_due(
                pg, S, now=now, capacity=WIDE, default_tz=settings.TZ
            )
            if claims is not None:
                return
            await asyncio.sleep(0.1)
    finally:
        await pg.close()
    raise AssertionError("the dispatch lock stayed taken")


async def _runs(db: AsyncSession, layer_id: UUID) -> list[Any]:
    return list(
        (
            await db.execute(
                text(
                    f"SELECT outcome, reason FROM {S}.connection_refresh_run "
                    "WHERE layer_id = :l ORDER BY started_at"
                ),
                {"l": layer_id},
            )
        ).all()
    )


@pytest.mark.asyncio
async def test_trash_and_restore(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    # Its slot passed four days ago: due, with one failure counted.
    copy = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **DAILY,
        refresh_status="updated",
        failure_count=1,
        next_refresh_at=_Sql("now() - interval '4 days'"),
    )

    response = await client.delete(f"{API}/connection/{entry}")
    assert response.status_code == 204, response.text
    # A tick three days ago, while the entry was in the trash.
    await _claim((await _now(db_session)) - timedelta(days=3))

    assert [tuple(run) for run in await _runs(db_session, copy)] == [
        ("skipped", "source_trashed")
    ]
    trashed = await _link(db_session, copy)
    assert trashed.failure_count == 1
    assert trashed.next_refresh_at is not None
    # The slot after that tick has passed too by now.
    assert trashed.next_refresh_at < await _now(db_session)

    before = await _now(db_session)
    response = await client.post(
        f"{API}/content/restore",
        json={"items": [{"type": "connection", "id": str(entry)}]},
    )
    assert response.status_code == 204, response.text
    after = await _now(db_session)

    restored = await _link(db_session, copy)
    assert restored.failure_count == 1
    assert restored.refresh_status == "updated"
    schedule = Schedule(freq="daily", time="06:00")
    slots = {
        next_refresh_at(schedule, copy, after=moment, default_tz=None)
        for moment in (before, after)
    }
    assert restored.next_refresh_at in slots
    assert before < restored.next_refresh_at <= after + timedelta(days=1)


@pytest.mark.asyncio
async def test_restore_leaves_a_paused_copy_paused(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await _signed_in_wfs(client, space_id)
    paused = await _copy(
        db_session, fixture_create_user, space_id, folder_id, entry, **_paused()
    )
    before = await _link(db_session, paused)

    assert (await client.delete(f"{API}/connection/{entry}")).status_code == 204
    response = await client.post(
        f"{API}/content/restore",
        json={"items": [{"type": "connection", "id": str(entry)}]},
    )
    assert response.status_code == 204, response.text

    assert (await _link(db_session, paused))._mapping == before._mapping


@pytest.mark.asyncio
async def test_restoring_the_folder_resumes_its_connections_copies(
    client: AsyncClient, db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """A folder's trash takes its connections and layers with it; restoring
    the folder resumes their copies at the next slot too."""
    space_id, home = await _home(db_session, fixture_create_user)
    response = await client.post(
        f"{API}/folder", json={"name": "Sources", "parent_id": str(home)}
    )
    assert response.status_code == 201, response.text
    folder_id = UUID(response.json()["id"])
    entry = await insert_connection(
        db_session,
        space_id,
        folder_id,
        fixture_create_user,
        kind="wfs",
        delivery="server",
        url="https://example.org/wfs",
    )
    await db_session.commit()
    # The copy sits in the folder too: it goes to the trash and comes back
    # with it.
    copy = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **DAILY,
        refresh_status="updated",
        next_refresh_at=_Sql("now() - interval '2 days'"),
    )

    assert (await client.delete(f"{API}/folder/{folder_id}")).status_code == 204
    trashed = (
        await db_session.execute(
            text(
                f"SELECT c.deleted_at AS connection, l.deleted_at AS layer "
                f"FROM {S}.connection c, {S}.layer l WHERE c.id = :c AND l.id = :l"
            ),
            {"c": entry, "l": copy},
        )
    ).one()
    assert trashed.connection is not None and trashed.layer is not None
    before = await _now(db_session)
    response = await client.post(
        f"{API}/content/restore",
        json={"items": [{"type": "folder", "id": str(folder_id)}]},
    )
    assert response.status_code == 204, response.text

    restored = await _link(db_session, copy)
    assert restored.next_refresh_at > before


# --- purge (spec 12.10) -----------------------------------------------------------


async def _purge_connections(pg: Any) -> PurgeTrashOutput:
    """The purge task's connection pass on this schema."""
    out = PurgeTrashOutput()
    await PurgeTrashTask()._purge_simple_resource(
        pg,
        ToolSettings(
            postgres_server="unused",
            postgres_port=5432,
            postgres_user="unused",
            postgres_password="unused",
            postgres_db="unused",
            ducklake_postgres_uri="unused",
            ducklake_catalog_schema="unused",
            ducklake_data_dir="unused",
            customer_schema=S,
        ),
        "connection",
        datetime.now(UTC) - timedelta(days=30),
        PurgeTrashParams(),
        out,
    )
    return out


@pytest.mark.asyncio
async def test_purge_turns_off(
    db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """The purge task's connection pass on this database: an OGC services
    entry past retention with a WFS service. The service goes by cascade with
    the entry; its copy stays, Source missing and no longer kept updated."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    parent = await insert_connection(
        db_session,
        space_id,
        folder_id,
        fixture_create_user,
        kind="ogc",
        delivery="server",
        url="https://example.org/ows",
    )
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
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET deleted_at = now() - interval '40 days' "
            "WHERE id = :p"
        ),
        {"p": parent},
    )
    await db_session.commit()
    copy = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        child,
        **DAILY,
        refresh_status="needs_review",
        failure_count=2,
        review={"reason": "zero_rows", "detail": {}},
        next_refresh_at=_Sql("now() + interval '5 hours'"),
    )

    pg = await _asyncpg()
    try:
        out = await _purge_connections(pg)
    finally:
        await pg.close()

    assert out.purged["connection"] >= 1
    link = await _link(db_session, copy)
    assert link.state == "source_missing"
    assert link.schedule_freq == "off"
    assert link.next_refresh_at is None
    assert link.refresh_status is None
    assert link.review is None
    assert link.connection_id is None
    gone = (
        await db_session.execute(
            text(f"SELECT count(*) FROM {S}.connection WHERE id IN (:p, :c)"),
            {"p": parent, "c": child},
        )
    ).scalar_one()
    assert gone == 0


class _RestoreAfterTheLock:
    """The purge's asyncpg connection, with a restore of `connection_id` run
    on `other` (connected beforehand) right after the purge's first
    statement of its connection pass (locking the rows), before it marks and
    deletes anything. `waited` says whether that restore was seen blocked by
    the purge rather than finished."""

    def __init__(
        self, pg: asyncpg.Connection, other: asyncpg.Connection, connection_id: UUID
    ) -> None:
        self._pg = pg
        self._other = other
        self._connection_id = connection_id
        self.restore: asyncio.Task[str] | None = None
        self.waited = False

    def transaction(self) -> Any:
        return self._pg.transaction()

    async def fetch(self, sql: str, *args: Any) -> Any:
        return await self._pg.fetch(sql, *args)

    async def execute(self, sql: str, *args: Any) -> str:
        result: str = await self._pg.execute(sql, *args)
        if self.restore is None:
            self.restore = asyncio.create_task(self._restore())
            self.waited = await self._restore_is_blocked()
        return result

    async def _restore_is_blocked(self) -> bool:
        """Poll until the restore's backend waits on a lock this purge holds,
        or the restore finished. Through a pooler the backend's pid is not
        the one seen here; then a restore still unfinished after the polls
        counts as blocked."""
        pid = self._other.get_server_pid()
        assert self.restore is not None
        for _ in range(50):
            if self.restore.done():
                return False
            blockers = await self._pg.fetchval("SELECT pg_blocking_pids($1)", pid)
            if blockers:
                return True
            await asyncio.sleep(0.1)
        return not self.restore.done()

    async def _restore(self) -> str:
        """What `crud_trash.restore` does to the row: clear `deleted_at`."""
        status: str = await self._other.execute(
            f"UPDATE {S}.connection SET deleted_at = NULL WHERE id = $1",
            self._connection_id,
        )
        return status


@pytest.mark.asyncio
async def test_a_restore_cannot_land_between_the_mark_and_the_delete(
    db_session: AsyncSession, fixture_create_user: UUID
) -> None:
    """A restore that starts once the purge has its rows waits for the purge
    to end, and then finds nothing to restore: the connection is never left
    live with its copies Source missing and Off."""
    space_id, folder_id = await _home(db_session, fixture_create_user)
    entry = await insert_connection(
        db_session,
        space_id,
        folder_id,
        fixture_create_user,
        kind="wfs",
        delivery="server",
        url="https://example.org/wfs",
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET deleted_at = now() - interval '40 days' "
            "WHERE id = :c"
        ),
        {"c": entry},
    )
    await db_session.commit()
    copy = await _copy(
        db_session,
        fixture_create_user,
        space_id,
        folder_id,
        entry,
        **DAILY,
        refresh_status="updated",
        next_refresh_at=_Sql("now() + interval '5 hours'"),
    )

    pg, other = await _asyncpg(), await _asyncpg()
    racing = _RestoreAfterTheLock(pg, other, entry)
    try:
        await _purge_connections(racing)
        assert racing.restore is not None
        restored = await racing.restore
    finally:
        await pg.close()
        await other.close()

    assert racing.waited, "the restore went through while the purge held the row"
    assert restored == "UPDATE 0"
    left = (
        await db_session.execute(
            text(f"SELECT count(*) FROM {S}.connection WHERE id = :c"), {"c": entry}
        )
    ).scalar_one()
    assert left == 0
    link = await _link(db_session, copy)
    assert (link.state, link.schedule_freq) == ("source_missing", "off")
