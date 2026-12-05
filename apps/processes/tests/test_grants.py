"""Grants in processes: issuing, binding to the job, redeeming once.

The store's SQL runs against ``Any`` (conftest); the same
statements run against Postgres in tests/integration/test_grant_store.py.
The functions under test are imported here before conftest replaces the
module's ``issue_grant``/``attach_job``/``discard_grant`` with its fakes.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from cryptography.fernet import Fernet
from goatlib.grants import DbLogin, SignIn, decode_key, unseal
from goatlib.secrets import SecretBox

from processes.config import settings
from processes.services import grants, job_logins
from processes.services.grants import (
    GRANT_TTL_SECONDS,
    REDEEM_WAIT_SECONDS,
    ConnectionNotAllowed,
    GrantBindingError,
    GrantExpiredError,
    GrantIssueError,
    GrantNotFound,
    attach_job,
    discard_grant,
    issue_grant,
    redeem,
    sealed_hosts,
)
from processes.services.job_logins import JobCredentials

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
OTHER_JOB = "01a23228-98ce-763f-9d7d-99c70a75df91"
PASSWORD = "p4ssw0rd-71"
KEY = Fernet.generate_key().decode()
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def connection_row(
    *,
    url: str = "https://geo.example.org/wfs",
    kind: str = "wfs",
    entry: dict[str, Any] | None = None,
    auth_kind: str = "basic",
    secret: dict[str, str] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A row of the entry join: the connection, and its entry (itself, or
    ``entry`` for a child)."""
    own_id = uuid.uuid4()
    token = SecretBox([KEY]).encrypt(
        secret if secret is not None else {"username": "reader", "password": PASSWORD}
    )
    entry = entry or {}
    return {
        "id": own_id,
        "url": url,
        "entry_id": entry.get("id", own_id),
        "entry_kind": entry.get("kind", kind),
        "entry_url": entry.get("url", url),
        "auth_kind": auth_kind,
        "secret_encrypted": token if auth_kind != "none" else None,
        "config": json.dumps(entry.get("config", config or {})),
    }


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> Any:
    monkeypatch.setattr(
        settings, "CONNECTION_SECRETS_KEY", type(settings.CONNECTION_SECRETS_KEY)(KEY)
    )
    # No role admin: grants carry no database login unless a test adds one.
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    return fake_grant_store.pool


@pytest.fixture
def token_of(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """What Windmill says the presented token belongs to."""
    answer: dict[str, str | None] = {"job": JOB}

    async def job_of_token(token: str) -> str | None:
        return answer["job"] if token == "wm-token" else None

    monkeypatch.setattr(grants.windmill_client, "job_of_token", job_of_token)
    return answer


async def issue(
    pool: Any, row: dict[str, Any] | None = None, **kwargs: Any
) -> grants.IssuedGrant:
    connection_id = None
    if row is not None:
        pool.connections[row["id"]] = row
        connection_id = row["id"]
    return await issue_grant(
        pool,
        connection_id=connection_id,
        credentials=kwargs.pop("credentials", JobCredentials(db=True)),
        user_id=USER,
        **kwargs,
    )


def opened(issued: grants.IssuedGrant, ciphertext: bytes) -> Any:
    return unseal(ciphertext, decode_key(issued.key), grant_id=str(issued.grant_id))


# Issuing


async def test_grant_holds_the_sealed_sign_in(pool: Any) -> None:
    row = connection_row()
    issued = await issue(pool, row)
    stored = pool.grants[issued.grant_id]
    assert stored["connection_id"] == row["id"]
    assert stored["job_id"] is None
    assert PASSWORD.encode() not in stored["ciphertext"]
    bundle = opened(issued, stored["ciphertext"])
    assert bundle.connection_id == str(row["id"])
    assert bundle.signin.username == "reader"
    assert bundle.signin.password == PASSWORD
    assert bundle.signin.hosts == ("geo.example.org",)
    assert bundle.signin.https_only is True
    # The id is the canonical form the job canonicalizes to.
    assert str(issued.grant_id) == str(uuid.UUID(str(issued.grant_id)))
    assert any("make_interval" in s for s in pool.statements)
    assert GRANT_TTL_SECONDS == 3600


async def test_api_key_sign_in_takes_the_stored_placement(pool: Any) -> None:
    row = connection_row(
        auth_kind="api_key",
        secret={"key": "k-0099"},
        config={"api_key_in": "header", "api_key_name": "X-Key"},
    )
    issued = await issue(pool, row)
    signin = opened(issued, pool.grants[issued.grant_id]["ciphertext"]).signin
    assert (signin.key, signin.key_in, signin.key_name) == ("k-0099", "header", "X-Key")


async def test_connection_without_sign_in_seals_none(pool: Any) -> None:
    issued = await issue(pool, connection_row(auth_kind="none"))
    bundle = opened(issued, pool.grants[issued.grant_id]["ciphertext"])
    assert bundle.signin == SignIn(auth_kind="none")


async def test_child_grant_uses_parent_signin(pool: Any) -> None:
    parent = {
        "id": uuid.uuid4(),
        "kind": "ogc",
        "url": "https://geo.example.org/ows",
        "config": {"offers": [{"url": "https://features.example.org/wfs"}]},
    }
    child = connection_row(url="https://features.example.org/wfs", entry=parent)
    issued = await issue(pool, child)
    signin = opened(issued, pool.grants[issued.grant_id]["ciphertext"]).signin
    assert signin.username == "reader"
    # Only the child's own host, after the offer check.
    assert signin.hosts == ("features.example.org",)


async def test_user_who_may_not_read_the_connection_gets_no_grant(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, list[dict[str, str]]]] = []
    row = connection_row()

    async def deny(user_id: Any, entries: list[dict[str, str]]) -> list:
        asked.append((user_id, entries))
        return entries

    async def no_login(**_: Any) -> None:
        raise AssertionError("a login was created for a refused grant")

    monkeypatch.setattr("processes.services.access.denied_references", deny)
    monkeypatch.setattr(job_logins, "create_job_login", no_login)
    with pytest.raises(ConnectionNotAllowed):
        await issue(pool, row)
    assert asked == [
        (USER, [{"kind": "connection", "id": str(row["id"]), "action": "read"}])
    ]
    assert pool.grants == {}


async def test_a_childs_access_is_checked_on_its_entry(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in is the entry's, so the entry must be readable."""
    asked: list[list[dict[str, str]]] = []

    async def record(user_id: Any, entries: list[dict[str, str]]) -> list:
        asked.append(entries)
        return []

    monkeypatch.setattr("processes.services.access.denied_references", record)
    parent = {"id": uuid.uuid4(), "kind": "ogc", "url": "https://geo.example.org/"}
    await issue(pool, connection_row(url="https://geo.example.org/wfs", entry=parent))
    assert [e["id"] for e in asked[0]] == [str(parent["id"])]


async def test_a_typed_sign_in_for_a_connection_is_checked_too(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def deny(user_id: Any, entries: list[dict[str, str]]) -> list:
        return entries

    monkeypatch.setattr("processes.services.access.denied_references", deny)
    row = connection_row()
    pool.connections[row["id"]] = row
    typed = SignIn(
        auth_kind="basic", username="u", password="p", hosts=("geo.example.org",)
    )
    with pytest.raises(ConnectionNotAllowed):
        await issue_grant(
            pool,
            connection_id=row["id"],
            signin=typed,
            credentials=JobCredentials(db=False),
            user_id=USER,
        )


async def test_gone_connection_refused(pool: Any) -> None:
    with pytest.raises(ConnectionNotAllowed):
        await issue_grant(
            pool,
            connection_id=uuid.uuid4(),
            credentials=JobCredentials(),
            user_id=USER,
        )


async def test_unreadable_sign_in_refused_without_quoting_it(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = Fernet.generate_key().decode()
    monkeypatch.setattr(
        settings, "CONNECTION_SECRETS_KEY", type(settings.CONNECTION_SECRETS_KEY)(other)
    )
    row = connection_row()
    with pytest.raises(GrantIssueError) as refused:
        await issue(pool, row)
    assert str(refused.value) == "The connection's sign-in cannot be read"
    assert refused.value.__cause__ is None
    monkeypatch.setattr(
        settings, "CONNECTION_SECRETS_KEY", type(settings.CONNECTION_SECRETS_KEY)("")
    )
    with pytest.raises(GrantIssueError):
        await issue(pool, connection_row())
    assert pool.grants == {}


async def test_job_login_in_the_grant(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    login = DbLogin(user="goat_job_0123456789ab", password="pw-1", valid_until=NOW)

    async def create_job_login(**_: Any) -> DbLogin:
        return login

    monkeypatch.setattr(job_logins, "role_admin_login", lambda: object())
    monkeypatch.setattr(job_logins, "create_job_login", create_job_login)
    issued = await issue(pool)
    assert issued.db_user == login.user
    assert opened(issued, pool.grants[issued.grant_id]["ciphertext"]).db == login
    assert "pw-1" not in repr(issued)


async def test_without_role_admin_the_grant_carries_no_login(
    pool: Any,
) -> None:
    issued = await issue(pool)
    assert opened(issued, pool.grants[issued.grant_id]["ciphertext"]).db is None


async def test_a_failed_store_drops_the_login(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    login = DbLogin(user="goat_job_0123456789ab", password="pw-1", valid_until=NOW)
    dropped: list[str] = []

    async def create_job_login(**_: Any) -> DbLogin:
        return login

    async def drop(name: str) -> None:
        dropped.append(name)

    async def broken(sql: str, *args: Any) -> str:
        raise OSError("database gone")

    monkeypatch.setattr(job_logins, "role_admin_login", lambda: object())
    monkeypatch.setattr(job_logins, "create_job_login", create_job_login)
    monkeypatch.setattr(grants, "_drop_job_login", drop)
    monkeypatch.setattr(pool, "execute", broken)
    with pytest.raises(OSError):
        await issue(pool)
    assert dropped == [login.user]


async def test_discard_deletes_and_drops(
    pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped: list[str] = []

    async def drop(name: str) -> None:
        dropped.append(name)

    monkeypatch.setattr(grants, "_drop_job_login", drop)
    issued = await issue(pool)
    await discard_grant(
        pool, grants.IssuedGrant(issued.grant_id, issued.key, db_user="goat_job_x")
    )
    assert pool.grants == {}
    assert dropped == ["goat_job_x"]


async def test_unused_login_dropped_through_the_public_helper(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    dropped: list[str] = []

    async def drop_job_login(name: str) -> bool:
        dropped.append(name)
        return True

    monkeypatch.setattr(job_logins, "drop_job_login", drop_job_login)
    await grants._drop_job_login("goat_job_0123456789ab")
    assert dropped == ["goat_job_0123456789ab"]

    async def broken(name: str) -> bool:
        raise OSError("database gone")

    monkeypatch.setattr(job_logins, "drop_job_login", broken)
    await grants._drop_job_login("goat_job_0123456789ab")
    assert "could not be dropped" in caplog.text


# The host seal


def seal_row(url: str, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    own = uuid.uuid4()
    entry = entry or {}
    return {
        "id": own,
        "url": url,
        "entry_id": entry.get("id", own),
        "entry_kind": entry.get("kind", "wfs"),
        "entry_url": entry.get("url", url),
        "config": json.dumps(entry.get("config", {})),
    }


OFFERS = {
    "offers": [
        {"url": "https://features.example.org/wfs"},
        {"url": "https://tiles.example.org/{z}/{x}/{y}"},
        {"url": "https://bad.example.org\\@features.example.org/"},
        "not an offer",
        {"url": 7},
    ]
}


def test_seal_of_an_entry_is_its_host() -> None:
    assert sealed_hosts(seal_row("https://GEO.example.org:8443/wfs")) == (
        ("geo.example.org",),
        True,
    )
    assert sealed_hosts(seal_row("http://intranet.example.org/wfs")) == (
        ("intranet.example.org",),
        False,
    )


def test_seal_of_an_ogc_entry_adds_its_offer_hosts() -> None:
    row = seal_row("https://geo.example.org/ows", {"kind": "ogc", "config": OFFERS})
    hosts, _ = sealed_hosts(row)
    assert hosts == ("features.example.org", "geo.example.org", "tiles.example.org")


def test_offers_of_an_entry_the_server_did_not_write_are_ignored() -> None:
    """Only an OGC entry's offers are the server's (a job may write no OGC
    entry and no offers); offers on any other row name no host."""
    row = seal_row("https://geo.example.org/wfs", {"kind": "wfs", "config": OFFERS})
    assert sealed_hosts(row) == (("geo.example.org",), True)


@pytest.mark.parametrize(
    ("child_url", "hosts"),
    [
        ("https://geo.example.org/wfs", ("geo.example.org",)),
        ("https://features.example.org/other", ("features.example.org",)),
        # Scheme and port are not compared for the host (connection_child).
        ("http://features.example.org:8080/wfs", ("features.example.org",)),
    ],
)
def test_child_sealed_to_its_own_host(child_url: str, hosts: tuple[str, ...]) -> None:
    parent = {
        "id": uuid.uuid4(),
        "kind": "ogc",
        "url": "https://geo.example.org/ows",
        "config": OFFERS,
    }
    assert sealed_hosts(seal_row(child_url, parent)) == (hosts, True)


@pytest.mark.parametrize(
    "child_url",
    [
        "https://elsewhere.example.org/wfs",
        "https://geo.example.org.elsewhere.example.org/wfs",
        "https://geo.example.org@elsewhere.example.org/wfs",
        "https://elsewhere.example.org\\@geo.example.org/wfs",
        "https://geo.example.org/w fs",
        "https://geo.example.org/\x01",
    ],
)
def test_child_off_its_parents_hosts_refused(child_url: str) -> None:
    parent = {
        "id": uuid.uuid4(),
        "kind": "ogc",
        "url": "https://geo.example.org/ows",
        "config": OFFERS,
    }
    with pytest.raises(ConnectionNotAllowed):
        sealed_hosts(seal_row(child_url, parent))


def test_child_of_a_non_ogc_entry_with_offers_gets_the_entry_host_only() -> None:
    parent = {
        "id": uuid.uuid4(),
        "kind": "wfs",
        "url": "https://geo.example.org/ows",
        "config": OFFERS,
    }
    with pytest.raises(ConnectionNotAllowed):
        sealed_hosts(seal_row("https://features.example.org/wfs", parent))


# Redeeming


async def test_redeem_once(pool: Any, token_of: dict[str, Any]) -> None:
    issued = await issue(pool, connection_row())
    await attach_job(pool, issued.grant_id, JOB)
    ciphertext = await redeem(pool, issued.grant_id, "wm-token")
    assert opened(issued, ciphertext).signin.password == PASSWORD
    with pytest.raises(GrantNotFound):
        await redeem(pool, issued.grant_id, "wm-token")


async def test_redeem_compares_job_ids_as_uuids(
    pool: Any, token_of: dict[str, Any]
) -> None:
    issued = await issue(pool)
    await attach_job(pool, issued.grant_id, JOB)
    token_of["job"] = JOB.upper()
    assert await redeem(pool, issued.grant_id, "wm-token")


async def test_redeem_other_token_refused(pool: Any, token_of: dict[str, Any]) -> None:
    issued = await issue(pool)
    await attach_job(pool, issued.grant_id, JOB)
    token_of["job"] = OTHER_JOB
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert issued.grant_id in pool.grants
    # A token Windmill does not confirm at all.
    token_of["job"] = JOB
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "not-a-job-token")
    assert issued.grant_id in pool.grants


async def test_redeem_expired(pool: Any, token_of: dict[str, Any]) -> None:
    issued = await issue(pool)
    await attach_job(pool, issued.grant_id, JOB)
    pool.grants[issued.grant_id]["expired"] = True
    with pytest.raises(GrantExpiredError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert issued.grant_id not in pool.grants


async def test_foreign_token_on_an_expired_grant_learns_nothing(
    pool: Any, token_of: dict[str, Any]
) -> None:
    """Another running job's token gets 403, not 410, and deletes nothing:
    only the grant's own job may end its grant."""
    issued = await issue(pool)
    await attach_job(pool, issued.grant_id, JOB)
    pool.grants[issued.grant_id]["expired"] = True
    token_of["job"] = OTHER_JOB
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert issued.grant_id in pool.grants
    token_of["job"] = JOB
    with pytest.raises(GrantExpiredError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert issued.grant_id not in pool.grants


async def test_expired_unbound_grant_is_cleared_without_waiting(
    pool: Any, token_of: dict[str, Any]
) -> None:
    """A grant whose job id was never written and that expired: no wait for
    a job id that will not come; it goes."""
    issued = await issue(pool)
    pool.grants[issued.grant_id]["expired"] = True
    started = asyncio.get_running_loop().time()
    with pytest.raises(GrantExpiredError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert asyncio.get_running_loop().time() - started < 1
    assert issued.grant_id not in pool.grants


async def test_redeem_unknown_grant(pool: Any, token_of: dict[str, Any]) -> None:
    with pytest.raises(GrantNotFound):
        await redeem(pool, uuid.uuid4(), "wm-token")


async def test_redeem_waits_for_job_id(pool: Any, token_of: dict[str, Any]) -> None:
    assert REDEEM_WAIT_SECONDS == 5.0
    issued = await issue(pool)

    async def submitted_later() -> None:
        await asyncio.sleep(1)
        await attach_job(pool, issued.grant_id, JOB)

    later = asyncio.create_task(submitted_later())
    assert await redeem(pool, issued.grant_id, "wm-token")
    await later


async def test_redeem_gives_up_without_job_id(
    pool: Any, token_of: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grants, "REDEEM_WAIT_SECONDS", 0.3)
    issued = await issue(pool)
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert issued.grant_id in pool.grants


async def test_bad_token_refused_before_the_grant_is_read(
    pool: Any, token_of: dict[str, Any]
) -> None:
    """Without a job token nothing about the grant is told, not even that
    it expired."""
    issued = await issue(pool)
    pool.grants[issued.grant_id]["expired"] = True
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "not-a-job-token")
    assert issued.grant_id in pool.grants
