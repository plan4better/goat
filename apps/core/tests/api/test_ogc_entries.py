"""OGC services entries in core (connectors phase 2 spec 7.2, 8, 14).

An entry (kind `ogc`) is what the person manages: one row in the lists, the
content feed and the trash, with one sign-in, one set of grants and one
status, the worst of its services'. Its services (child rows, one per kind,
made on first use) are never listed, shared, trashed, restored or moved on
their own: a write that belongs to the entry answers 409 with the entry's
id, and a read of a service answers its entry.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud import crud_trash
from core.crud.crud_connection import STATUS_SEVERITY, entry_of
from core.crud.crud_connection import connection as crud_connection
from core.crud.crud_keep_updated import worst_status
from core.crud.crud_space import space as crud_space
from core.db.session import session_manager
from cryptography.fernet import Fernet
from fastapi import HTTPException
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.api.test_keep_updated_lifecycle import _asyncpg, _purge_connections
from tests.authz.conftest import insert_connection

API = settings.API_V2_STR
URL = f"{API}/connection"
S = settings.SCHEMA


@pytest.fixture(autouse=True)
def secrets_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh Fernet key for every test, no private hosts, and no
    deployment time zone."""
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(key))
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "")
    monkeypatch.setattr(settings, "TZ", None)


@pytest.fixture
async def home(db_session: AsyncSession, fixture_create_user: UUID) -> dict[str, UUID]:
    """The default user's personal space and its home folder."""
    space = await crud_space.ensure_personal(db_session, fixture_create_user)
    assert space.id is not None
    folder = await crud_space.ensure_root_folder(db_session, space.id)
    return {"user": fixture_create_user, "space": space.id, "folder": folder}


def _address() -> str:
    """A server of its own per test: rows of earlier tests never match."""
    return f"https://geo-{uuid4().hex[:8]}.example.org/geoserver/ows"


def _offers(address: str) -> list[dict[str, Any]]:
    return [
        {"kind": "wms", "url": address, "version": "1.3.0", "count": 24},
        {
            "kind": "wfs",
            "url": address,
            "version": "2.0.0",
            "count": 9,
            "protocol": "wfs",
        },
    ]


def _create_body(space_id: UUID, address: str, **overrides: Any) -> dict[str, Any]:
    return {
        "name": "Geoportal",
        "kind": "ogc",
        "url": address,
        "space_id": str(space_id),
        "delivery": "browser",
        "config": {"offers": _offers(address)},
        **overrides,
    }


async def _create(
    client: AsyncClient, space_id: UUID, address: str, **more: Any
) -> UUID:
    response = await client.post(URL, json=_create_body(space_id, address, **more))
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


async def _service(db: AsyncSession, parent: UUID, kind: str, url: str) -> UUID:
    """A service of the entry, made as core and the jobs make them."""
    child: UUID = (
        await db.execute(
            text(f"SELECT {S}.connection_child(:p, :k, :u, :proto)"),
            {
                "p": parent,
                "k": kind,
                "u": url,
                "proto": "wfs" if kind == "wfs" else None,
            },
        )
    ).scalar_one()
    await db.commit()
    return child


async def _entry(
    client: AsyncClient, db: AsyncSession, home: dict[str, UUID], **more: Any
) -> tuple[UUID, UUID, UUID, str]:
    """An entry with a WMS and a WFS service: (entry, wms, wfs, address)."""
    address = _address()
    parent = await _create(client, home["space"], address, **more)
    wms = await _service(db, parent, "wms", address)
    wfs = await _service(db, parent, "wfs", address)
    return parent, wms, wfs, address


async def _layer(
    db: AsyncSession, home: dict[str, UUID], connection_id: UUID, **link: Any
) -> UUID:
    """A copy drawn from `connection_id`; `link` sets more
    `connection_layer` columns."""
    layer_id: UUID = (
        await db.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, user_id, space_id, folder_id, type, "
                "feature_layer_type, feature_layer_geometry_type, updated_at) "
                "VALUES (gen_random_uuid(), 'Gebäude', :u, :s, :f, 'feature', "
                "'standard', 'polygon', now()) RETURNING id"
            ),
            {"u": home["user"], "s": home["space"], "f": home["folder"]},
        )
    ).scalar_one()
    values = {k: json.dumps(v) if isinstance(v, dict) else v for k, v in link.items()}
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
    await db.commit()
    return layer_id


async def _row(db: AsyncSession, connection_id: UUID) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection WHERE id = :c"), {"c": connection_id}
        )
    ).one()


# --- create -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_ogc_entry(client: AsyncClient, home: dict[str, UUID]) -> None:
    address = _address()
    response = await client.post(URL, json=_create_body(home["space"], address))
    assert response.status_code == 201, response.text
    read = response.json()
    assert (read["kind"], read["status"]) == ("ogc", "unknown")
    assert [(o["kind"], o["url"], o["count"]) for o in read["config"]["offers"]] == [
        ("wms", address, 24),
        ("wfs", address, 9),
    ]


@pytest.mark.parametrize(
    "offers",
    [
        pytest.param(None, id="no offers"),
        pytest.param([], id="empty"),
        pytest.param(
            [
                {
                    "kind": "wms",
                    "url": "https://tiles.example.com/wms",
                    "version": "1.3.0",
                    "count": 1,
                }
            ],
            id="another host",
        ),
        pytest.param(
            [
                {
                    "kind": "wms",
                    "url": "https://u:p@{host}/wms",
                    "version": "1.3.0",
                    "count": 1,
                }
            ],
            id="user name in an offer",
        ),
        pytest.param(
            [
                {
                    "kind": "wms",
                    "url": "https://{host}\\@tiles.example.com/wms",
                    "version": None,
                    "count": 1,
                }
            ],
            id="backslash",
        ),
        pytest.param(
            [
                {"kind": "wms", "url": "https://{host}/a", "version": None, "count": 1},
                {"kind": "wms", "url": "https://{host}/b", "version": None, "count": 1},
            ],
            id="one kind twice",
        ),
        pytest.param(
            [{"kind": "xyz", "url": "https://{host}/t", "version": None, "count": 1}],
            id="not an offer kind",
        ),
        pytest.param(
            [{"kind": "wms", "url": "ftp://{host}/wms", "version": None, "count": 1}],
            id="not http",
        ),
    ],
)
@pytest.mark.asyncio
async def test_offer_on_other_host_refused(
    client: AsyncClient, home: dict[str, UUID], offers: list[dict[str, Any]] | None
) -> None:
    """The entry's sign-in goes only to the hosts its offers name
    (`connection_child`), and the offers come from the client: each must be
    on the address's own host, a plain http or https address."""
    address = _address()
    host = address.split("/")[2]
    config = (
        {}
        if offers is None
        else {"offers": json.loads(json.dumps(offers).replace("{host}", host))}
    )
    response = await client.post(
        URL, json={**_create_body(home["space"], address), "config": config}
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_new_host_needs_new_offers(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """An address change keeps the stored offers unless new ones come with
    it, and kept offers on the old host would carry the sign-in there."""
    parent = await _create(client, home["space"], _address())
    moved = _address()
    refused = await client.post(f"{URL}/{parent}/apply", json={"url": moved})
    assert refused.status_code == 400, refused.text
    accepted = await client.post(
        f"{URL}/{parent}/apply",
        json={"url": moved, "config": {"offers": _offers(moved)}},
    )
    assert accepted.status_code == 200, accepted.text
    assert (await _row(db_session, parent)).url == moved


# --- lists, the feed and the trash -----------------------------------------------


@pytest.mark.asyncio
async def test_list_hides_children(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    parent, wms, wfs, _ = await _entry(client, db_session, home)
    services = {str(wms), str(wfs)}

    listed = await client.get(URL)
    assert listed.status_code == 200, listed.text
    ids = {item["id"] for item in listed.json()["items"]}
    assert str(parent) in ids and not ids & services
    by_kind = await client.get(URL, params={"kind": "wfs"})
    assert not {item["id"] for item in by_kind.json()["items"]} & services

    feed = await client.get(f"{API}/content", params={"space_id": str(home["space"])})
    assert feed.status_code == 200, feed.text
    in_feed = {
        item["id"] for item in feed.json()["items"] if item["type"] == "connection"
    }
    assert str(parent) in in_feed and not in_feed & services

    found = await client.get(f"{API}/content/search", params={"search": "Geoportal"})
    assert found.status_code == 200, found.text
    hits = {item["id"] for item in found.json()["items"]}
    assert not hits & services

    # A folder delete stamps the services too; the trash still lists the
    # entry alone.
    folder = await client.post(f"{API}/folder", json={"name": f"d-{uuid4().hex[:6]}"})
    folder_id = folder.json()["id"]
    await db_session.execute(
        text(f"UPDATE {S}.connection SET folder_id = :f WHERE id = ANY(:ids)"),
        {"f": UUID(folder_id), "ids": [parent, wms, wfs]},
    )
    await db_session.commit()
    deleted = await client.delete(f"{API}/folder/{folder_id}")
    assert deleted.status_code in (200, 204), deleted.text
    trash = await client.get(
        f"{API}/content/trash", params={"space_id": str(home["space"])}
    )
    assert trash.status_code == 200, trash.text
    trashed = {item["id"] for item in trash.json() if item["type"] == "connection"}
    assert not trashed & services


@pytest.mark.asyncio
async def test_restoring_the_entry_alone_restores_its_services(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Deleting a folder stamps the entry and its services; restoring the
    entry on its own brings its services back with it (else the purge would
    take a live entry's services) and they follow it home."""
    parent, wms, _, _ = await _entry(client, db_session, home)
    folder = await client.post(f"{API}/folder", json={"name": f"r-{uuid4().hex[:6]}"})
    folder_id = UUID(folder.json()["id"])
    await db_session.execute(
        text(f"UPDATE {S}.connection SET folder_id = :f WHERE id = ANY(:ids)"),
        {"f": folder_id, "ids": [parent, wms]},
    )
    await db_session.commit()
    assert (await client.delete(f"{API}/folder/{folder_id}")).status_code in (200, 204)
    assert (await _row(db_session, wms)).deleted_at is not None

    alone = await client.post(
        f"{API}/content/restore",
        json={"items": [{"type": "connection", "id": str(wms)}]},
    )
    assert alone.status_code == 404, alone.text

    restored = await client.post(
        f"{API}/content/restore",
        json={"items": [{"type": "connection", "id": str(parent)}]},
    )
    assert restored.status_code == 204, restored.text
    entry, service = await _row(db_session, parent), await _row(db_session, wms)
    assert entry.deleted_at is None and service.deleted_at is None
    assert entry.folder_id == home["folder"]
    assert (service.user_id, service.space_id, service.folder_id) == (
        entry.user_id,
        entry.space_id,
        entry.folder_id,
    )


@pytest.mark.asyncio
async def test_a_purge_waits_for_an_entry_restore(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restoring an entry brings back the entry and its services in one
    transaction: a purge that starts meanwhile (the folder delete stamped
    all three, past retention) waits for it and then deletes nothing, so it
    never sees the entry live with its services still stamped."""
    parent, wms, wfs, _ = await _entry(client, db_session, home)
    family = [parent, wms, wfs]
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET deleted_at = now() - interval '40 days' "
            "WHERE id = ANY(:ids)"
        ),
        {"ids": family},
    )
    await db_session.commit()

    pg = await _asyncpg()
    purge: asyncio.Task[Any] | None = None
    blocked = False
    real = crud_trash.resume_after_restore

    async def purge_during_the_restore(db: Any, entry_ids: Any) -> int:
        """Starts the purge once the restore holds its rows, and waits until
        the purge's backend is seen waiting on them."""
        nonlocal purge, blocked
        purge = asyncio.create_task(_purge_connections(pg))
        pid = pg.get_server_pid()
        for _ in range(50):
            if purge.done():
                break
            waiting = await db.execute(
                text("SELECT cardinality(pg_blocking_pids(:p))"), {"p": pid}
            )
            if waiting.scalar_one():
                blocked = True
                break
            await asyncio.sleep(0.1)
        moved: int = await real(db, entry_ids)
        return moved

    monkeypatch.setattr(crud_trash, "resume_after_restore", purge_during_the_restore)
    try:
        restored = await client.post(
            f"{API}/content/restore",
            json={"items": [{"type": "connection", "id": str(parent)}]},
        )
        assert restored.status_code == 204, restored.text
        assert purge is not None
        await purge
    finally:
        await pg.close()

    assert blocked, "the purge went ahead while the restore held the rows"
    rows = (
        await db_session.execute(
            text(f"SELECT id, deleted_at FROM {S}.connection WHERE id = ANY(:ids)"),
            {"ids": family},
        )
    ).all()
    assert {row.id: row.deleted_at for row in rows} == dict.fromkeys(family)


@pytest.mark.asyncio
async def test_child_trashed_with_parent(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The entry in the trash takes its services with it: they read as gone
    (the space owner too, whose role lets them restore the entry) and their
    layers show Source missing."""
    parent, _, wfs, _ = await _entry(client, db_session, home)
    layer_id = await _layer(db_session, home, wfs)

    assert (await client.delete(f"{URL}/{parent}")).status_code == 204
    assert (await _row(db_session, wfs)).deleted_at is None

    assert (await client.get(f"{URL}/{wfs}")).status_code == 404
    assert (await client.get(f"{URL}/{wfs}/usage")).status_code == 404
    layer = await client.get(f"{API}/layer/{layer_id}")
    assert layer.status_code == 200, layer.text
    assert layer.json()["connection_state"] == "source_missing"
    assert layer.json()["connection"]["trashed"] is True


@pytest.mark.asyncio
async def test_layer_reads_take_the_entrys_side(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A service's layer shows the entry's name, delivery and "Can be shown
    in published projects", and a sign-in the entry asks for."""
    parent, _, wfs, _ = await _entry(client, db_session, home)
    layer_id = await _layer(db_session, home, wfs)
    renamed = await client.patch(f"{URL}/{parent}", json={"name": "Stadtportal"})
    assert renamed.status_code == 200, renamed.text
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET allow_public = true, status = 'needs_sign_in' "
            "WHERE id = :c"
        ),
        {"c": parent},
    )
    await db_session.commit()

    read = (await client.get(f"{API}/layer/{layer_id}")).json()
    assert read["connection_id"] == str(wfs)
    assert read["connection"]["name"] == "Stadtportal"
    assert read["connection"]["kind"] == "wfs"
    assert read["connection"]["allow_public"] is True
    assert read["connection_state"] == "needs_sign_in"


# --- the shown status ------------------------------------------------------------


@pytest.mark.asyncio
async def test_parent_status_worst(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """An entry shows the worst status of its services (needs_sign_in, then
    failed, then unknown, then ok) and the latest time one was reached; its
    own row (Unknown forever, it never serves a tile) counts only while it
    has no service."""
    assert STATUS_SEVERITY == ("needs_sign_in", "failed", "unknown", "ok")
    # A value outside the four counts as unknown.
    assert worst_status(["ok", "paused"]) == "unknown"
    assert worst_status(["failed", "paused"]) == "failed"
    lonely = await _create(client, home["space"], _address())
    await db_session.execute(
        text(f"UPDATE {S}.connection SET status = 'failed' WHERE id = :c"),
        {"c": lonely},
    )
    await db_session.commit()
    assert (await client.get(f"{URL}/{lonely}")).json()["status"] == "failed"

    parent, wms, wfs, _ = await _entry(client, db_session, home)
    # The browser reports on the service its layers are drawn from.
    for child in (wms, wfs):
        reported = await client.post(f"{URL}/{child}/status", json={"status": "ok"})
        assert reported.status_code == 204, reported.text
    assert (await client.get(f"{URL}/{parent}")).json()["status"] == "ok"

    early = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
    late = early + timedelta(days=3)
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET reached_at = CASE id WHEN :wms THEN "
            "CAST(:early AS timestamptz) ELSE CAST(:late AS timestamptz) END "
            "WHERE id IN (:wms, :wfs)"
        ),
        {"wms": wms, "wfs": wfs, "early": early, "late": late},
    )
    await db_session.commit()
    failed = await client.post(f"{URL}/{wfs}/status", json={"status": "failed"})
    assert failed.status_code == 204, failed.text
    read = (await client.get(f"{URL}/{parent}")).json()
    assert read["status"] == "failed"
    assert datetime.fromisoformat(read["reached_at"]) == late

    await db_session.execute(
        text(f"UPDATE {S}.connection SET status = 'needs_sign_in' WHERE id = :c"),
        {"c": wms},
    )
    await db_session.commit()
    listed = await client.get(URL)
    [item] = [i for i in listed.json()["items"] if i["id"] == str(parent)]
    assert item["status"] == "needs_sign_in"
    assert datetime.fromisoformat(item["reached_at"]) == late
    assert listed.json()["failing"] >= 2  # this entry and the lonely one

    feed = await client.get(f"{API}/content", params={"space_id": str(home["space"])})
    [card] = [i for i in feed.json()["items"] if i["id"] == str(parent)]
    assert card["connection_status"] == "needs_sign_in"


# --- writes that belong to the entry ----------------------------------------------


@pytest.mark.asyncio
async def test_child_read_answers_the_entry(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    parent, wms, _, _ = await _entry(client, db_session, home)
    read = await client.get(f"{URL}/{wms}")
    assert read.status_code == 200, read.text
    assert (read.json()["id"], read.json()["kind"]) == (str(parent), "ogc")
    assert (await entry_of(db_session, wms)).id == parent
    assert (await crud_connection.entry_of(db_session, parent)).id == parent
    # Inside a write's transaction too (`session_manager.transaction()`).
    async with session_manager.transaction() as conn:
        entry = await entry_of(conn, wms)
        assert (entry.id, entry.kind, entry.parent_id) == (parent, "ogc", None)
    with pytest.raises(HTTPException) as missing:
        await entry_of(db_session, uuid4())
    assert missing.value.status_code == 404


@pytest.mark.asyncio
async def test_writes_on_a_child_are_the_entrys(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Renaming, publishing, trashing or signing in a service on its own is
    refused with its entry's id; the service row stays as it was."""
    parent, _, wfs, address = await _entry(client, db_session, home)
    before = await _row(db_session, wfs)
    refusals = [
        ("PATCH", "", {"name": "Nur WFS"}, "entry_only"),
        ("PATCH", "", {"allow_public": True}, "entry_only"),
        ("DELETE", "", None, "entry_only"),
        (
            "POST",
            "/apply",
            {
                "auth_kind": "basic",
                "secret": {"username": "goat", "password": "new-password"},
            },
            "entry_sign_in",
        ),
        ("POST", "/apply", {"url": address + "?x=1"}, "entry_sign_in"),
    ]
    for method, path, payload, code in refusals:
        response = await client.request(method, f"{URL}/{wfs}{path}", json=payload)
        assert response.status_code == 409, (method, path, response.text)
        assert response.json()["detail"] == {"code": code, "entry_id": str(parent)}
    assert (await _row(db_session, wfs))._mapping == before._mapping


@pytest.mark.asyncio
async def test_signin_on_the_entry_unpauses_its_services_copies(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A sign-in lives on the entry (one for the whole server): saving it
    there makes every paused copy of its services due now."""
    parent, _, wfs, _ = await _entry(client, db_session, home)
    paused = {
        "schedule_freq": "daily",
        "refresh_status": "paused",
        "failure_count": 3,
        "next_refresh_at": None,
    }
    first = await _layer(db_session, home, wfs, **paused)
    second = await _layer(db_session, home, wfs, **paused)

    applied = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "auth_kind": "basic",
            "secret": {"username": "goat", "password": "new-password"},
        },
    )
    assert applied.status_code == 200, applied.text

    now = (await db_session.execute(text("SELECT now()"))).scalar_one()
    for layer_id in (first, second):
        link = (
            await db_session.execute(
                text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
                {"l": layer_id},
            )
        ).one()
        assert (link.refresh_status, link.failure_count) == ("updated", 0)
        assert link.next_refresh_at is not None and link.next_refresh_at <= now


# --- the duplicate notice ----------------------------------------------------------


@pytest.mark.asyncio
async def test_duplicate_finds_standalone(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A phase 1 WMS at the address an OGC services entry is about to be
    made for is found, so the person is sent to it; the services of another
    entry at the same address are not, their entry is."""
    address = _address()
    standalone = await insert_connection(
        db_session, home["space"], home["folder"], home["user"], url=address
    )
    other = await _create(client, home["space"], address)
    service = await _service(db_session, other, "wms", address)
    await db_session.commit()

    found = await client.get(URL, params={"url": address, "kind": "ogc"})
    assert found.status_code == 200, found.text
    ids = {item["id"] for item in found.json()["items"]}
    assert ids == {str(standalone), str(other)}
    assert str(service) not in ids

    # A phase 1 lookup by its own kind stays as it was.
    wms_only = await client.get(URL, params={"url": address, "kind": "wms"})
    assert {item["id"] for item in wms_only.json()["items"]} == {str(standalone)}
