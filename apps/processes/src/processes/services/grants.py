"""Single-use grants: what a tools job gets its credentials through (spec 9.4).

When processes submits a tools job it seals, with a fresh one-time key, the
connection's sign-in (decrypted here, the only place outside core and geoapi
that holds CONNECTION_SECRETS_KEY), a database login of the job's own and
storage credentials scoped to what the job touches (goatlib's
`grants.GrantBundle`). The ciphertext goes into `connection_job_grant`; the
job's arguments carry only the grant's id and the key. At its start the job
redeems the grant once at `POST /internal/grants/{id}/redeem` with its own
Windmill job token, and processes hands the ciphertext over only when
Windmill confirms the token belongs to the job the grant was issued for.

Issuing checks what the job cannot check itself:

- the user the job runs for may read the connection (`customer.can`, the
  access check `execute_process` uses), since a job may link its own layer
  to any connection;
- the sign-in is sealed to the hosts it may be sent to: the entry's own
  host, plus for an OGC service entry the hosts its offers name. Offers are
  trusted only on an entry of kind `ogc`, which only the server writes: a
  job's login may not insert an OGC entry nor write offers
  (`connection_job_guard`), so offers on any other row could be a job's and
  name no host. A child of an OGC entry is sealed to its own host, after
  processes re-applies `connection_child`'s rule to it.

The grant's id, as `str(UUID)`, is the seal's associated data and the path
of the redeem route (goatlib's `enter_grant` canonicalizes it the same way).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from goatlib.connections.inspect import service_host
from goatlib.connections.refresh import MESSAGES, RunResult
from goatlib.connections.refresh_store import finish_run_of_job
from goatlib.grants import (
    GrantBundle,
    SignIn,
    StorageCredentials,
    encode_key,
    new_key,
    seal,
)
from goatlib.secrets import CredentialsUnreadable

from processes.config import default_tz, settings
from processes.services import access, job_logins
from processes.services.job_logins import JobCredentials
from processes.services.storage_credentials import storage_issuer
from processes.services.windmill_client import windmill_client

logger = logging.getLogger(__name__)

#: How long a grant waits to be redeemed: a job queued longer is skipped.
GRANT_TTL_SECONDS = 3600
#: How long a redemption waits for the job id to be written to the grant.
REDEEM_WAIT_SECONDS = 5.0
_REDEEM_POLL_SECONDS = 0.2

# What `connection_child` refuses in an address: a WHATWG parser reads a
# backslash as a slash, so the host reached could differ from the one read.
_UNSAFE_ADDRESS = re.compile(r"[\\\s\x00-\x1f\x7f]")


class GrantIssueError(Exception):
    """No grant can be issued for this job."""


class ConnectionNotAllowed(GrantIssueError):  # noqa: N818
    """The connection is gone, or the job's user may not read it."""


class GrantNotFound(Exception):  # noqa: N818
    """No such grant: never issued, already redeemed, or deleted after it
    expired. 404."""


class GrantExpiredError(Exception):
    """The grant expired before its job redeemed it (the row is deleted).
    410."""


class GrantBindingError(Exception):
    """The token is no job token of the job the grant was issued for. 403;
    the grant stays."""


@dataclass(frozen=True)
class IssuedGrant:
    """A stored grant: its id, the encoded one-time key (a job argument),
    and the database login it carries, which a failed submission drops."""

    grant_id: UUID
    key: str = field(repr=False)
    db_user: str | None = None


def _table() -> str:
    return f'"{settings.CUSTOMER_SCHEMA}".connection_job_grant'


def _json_object(value: object) -> dict[str, Any]:
    """A jsonb value as a dict (asyncpg hands jsonb back as text)."""
    if isinstance(value, str | bytes):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _host(address: object) -> str | None:
    """The host a sign-in for ``address`` goes to (``service_host``, the
    function the job compares with), or None for an address
    `connection_child` would refuse."""
    if not isinstance(address, str) or _UNSAFE_ADDRESS.search(address):
        return None
    return service_host(address) or None


def sealed_hosts(row: Any) -> tuple[tuple[str, ...], bool]:
    """The hosts the sign-in of the connection ``row`` may go to and
    whether it may go over https only. ``row`` holds the connection's own
    ``id`` and ``url`` and its entry's (``COALESCE(parent_id, id)``)
    ``entry_id``, ``entry_kind``, ``entry_url`` and ``config``.
    ``ConnectionNotAllowed`` when an address is unusable or a child is on a
    host its entry does not name."""
    entry_host = _host(row["entry_url"])
    if entry_host is None:
        raise ConnectionNotAllowed("The connection's address cannot be used")
    allowed = {entry_host}
    if row["entry_kind"] == "ogc":
        offers = _json_object(row["config"]).get("offers")
        for offer in offers if isinstance(offers, list) else []:
            host = _host(offer.get("url")) if isinstance(offer, dict) else None
            if host:
                allowed.add(host)
    https_only = urlsplit(row["entry_url"]).scheme.lower() == "https"
    if row["id"] == row["entry_id"]:
        return tuple(sorted(allowed)), https_only
    # A child: its host must be its parent's or one the parent's offers
    # name (connection_child's rule, applied again), and only that host is
    # sealed.
    child_host = _host(row["url"])
    if child_host is None or child_host not in allowed:
        raise ConnectionNotAllowed("The connection's address cannot be used")
    return (child_host,), https_only


async def readable_entry(pool: Any, connection_id: UUID, user_id: UUID) -> Any:
    """The row of ``connection_id`` joined to its entry (a child's parent,
    else itself), once ``user_id`` may read the entry: the access check of
    `execute_process` (`customer.can`), since the sign-in is the entry's.
    ``ConnectionNotAllowed`` for a connection that is gone or trashed, or
    that the user may not read."""
    row = await pool.fetchrow(
        f"SELECT c.id, c.url, e.id AS entry_id, e.kind AS entry_kind, "
        f"e.url AS entry_url, e.auth_kind, e.secret_encrypted, e.config "
        f'FROM "{settings.CUSTOMER_SCHEMA}".connection c '
        f'JOIN "{settings.CUSTOMER_SCHEMA}".connection e '
        "ON e.id = COALESCE(c.parent_id, c.id) "
        "WHERE c.id = $1 AND e.deleted_at IS NULL",
        connection_id,
    )
    if row is None:
        raise ConnectionNotAllowed("Connection not found")
    entry = {"kind": "connection", "id": str(row["entry_id"]), "action": "read"}
    if await access.denied_references(user_id, [entry]):
        raise ConnectionNotAllowed("Connection not found")
    return row


async def stored_signin(pool: Any, connection_id: UUID, user_id: UUID) -> SignIn:
    """The stored sign-in of ``connection_id`` (a child's is its entry's),
    decrypted and sealed to its hosts, once ``user_id`` may read the entry
    (``readable_entry``). ``ConnectionNotAllowed`` also for a connection on
    an unusable host; ``GrantIssueError`` when its sign-in cannot be
    decrypted."""
    row = await readable_entry(pool, connection_id, user_id)
    kind = row["auth_kind"]
    if kind not in ("basic", "api_key"):
        return SignIn(auth_kind="none")
    hosts, https_only = sealed_hosts(row)
    box = settings.connection_secret_box()
    token = row["secret_encrypted"]
    try:
        if box is None or not token:
            raise CredentialsUnreadable()
        values = box.decrypt(token)
    except CredentialsUnreadable:
        # Neither the token nor the keys go into the message.
        raise GrantIssueError("The connection's sign-in cannot be read") from None
    config = _json_object(row["config"])
    if kind == "basic":
        return SignIn(
            auth_kind="basic",
            username=values.get("username"),
            password=values.get("password"),
            hosts=hosts,
            https_only=https_only,
        )
    key_name = config.get("api_key_name")
    return SignIn(
        auth_kind="api_key",
        key=values.get("key"),
        key_in="header" if config.get("api_key_in") == "header" else "query",
        key_name=key_name if isinstance(key_name, str) and key_name else "apikey",
        hosts=hosts,
        https_only=https_only,
    )


async def _drop_job_login(name: str) -> None:
    """Drops a job login a failed submission leaves unused; logged, never
    raised (housekeeping drops it once expired)."""
    try:
        await job_logins.drop_job_login(name)
    except Exception as error:  # noqa: BLE001
        logger.error("The unused job login %s could not be dropped: %s", name, error)


async def issue_grant(
    pool: Any,
    *,
    connection_id: UUID | None,
    signin: SignIn | None = None,
    credentials: JobCredentials,
    user_id: UUID,
) -> IssuedGrant:
    """Seals and stores a grant for one job of ``user_id``.

    With ``connection_id`` the stored sign-in of that connection (see
    ``stored_signin``); with ``signin`` the one given (a sign-in typed into a
    form, sealed to its hosts by the caller). The database login is created
    when ``credentials.db`` and a role admin is configured (without one the
    workers still hold the static login, and the grant carries none);
    storage credentials come from the issuer for ``credentials.storage``.
    The row expires ``GRANT_TTL_SECONDS`` from now.
    """
    if connection_id is not None:
        if signin is None:
            signin = await stored_signin(pool, connection_id, user_id)
        else:
            await readable_entry(pool, connection_id, user_id)
    db = None
    if credentials.db:
        if job_logins.role_admin_login() is None:
            logger.debug("No role admin: the grant carries no database login")
        else:
            db = await job_logins.create_job_login(now=datetime.now(timezone.utc))
    try:
        storage: StorageCredentials | None = None
        if credentials.storage is not None:
            storage = await storage_issuer().issue(
                credentials.storage,
                expires_at=datetime.now(timezone.utc)
                + timedelta(seconds=job_logins.JOB_LOGIN_LIFETIME_SECONDS),
            )
        grant_id = uuid.uuid4()
        bundle = GrantBundle(
            connection_id=str(connection_id) if connection_id else None,
            signin=signin,
            db=db,
            storage=storage,
        )
        key = new_key()
        ciphertext = seal(bundle, key, grant_id=str(grant_id))
        await pool.execute(
            f"INSERT INTO {_table()} (id, connection_id, ciphertext, expires_at) "
            "VALUES ($1, $2, $3, now() + make_interval(secs => $4))",
            grant_id,
            connection_id,
            ciphertext,
            float(GRANT_TTL_SECONDS),
        )
    except BaseException:
        if db is not None:
            await _drop_job_login(db.user)
        raise
    return IssuedGrant(
        grant_id=grant_id, key=encode_key(key), db_user=db.user if db else None
    )


async def attach_job(pool: Any, grant_id: UUID, job_id: str) -> None:
    """Writes the Windmill job id the grant was issued for."""
    await pool.execute(
        f"UPDATE {_table()} SET job_id = $2 WHERE id = $1", grant_id, job_id
    )


async def discard_grant(pool: Any, issued: IssuedGrant) -> None:
    """Deletes a grant whose job was never submitted and drops its login.
    Storage credentials, once an issuer makes any, expire on their own and
    its `revoke_expired` removes them."""
    try:
        await pool.execute(f"DELETE FROM {_table()} WHERE id = $1", issued.grant_id)
    except Exception as error:  # noqa: BLE001
        logger.error("The grant %s could not be deleted: %s", issued.grant_id, error)
    if issued.db_user:
        await _drop_job_login(issued.db_user)


async def _end_waiting_run(pool: Any, job_id: str) -> bool:
    """Ends the refresh run of ``job_id``, if one is running, as a queue
    wait (not counted): its job started after its grant expired. False when
    the run could not be ended."""
    try:
        await finish_run_of_job(
            pool,
            settings.CUSTOMER_SCHEMA,
            job_id,
            RunResult(
                outcome="skipped", reason="queue_wait", message=MESSAGES["queue_wait"]
            ),
            now=datetime.now(timezone.utc),
            default_tz=default_tz(),
        )
    except Exception:
        logger.exception("the refresh run of job %s was not ended", job_id)
        return False
    return True


def _same_job(a: object, b: object) -> bool:
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except ValueError:
        return False


async def redeem(pool: Any, grant_id: UUID, wm_token: str) -> bytes:
    """The grant's ciphertext, deleted as it is handed over, for the job
    ``wm_token`` belongs to.

    ``GrantBindingError`` (the grant stays) unless Windmill confirms the
    token is a job token of a queued or running job, and that job is the
    grant's. Only the grant's own job learns more: ``GrantExpiredError``
    for an expired grant, which is then deleted once the refresh run of its
    job, if any, ended as a queue wait (a grant whose job id was never
    written expired unbound, and any job token may clear it), and
    ``GrantNotFound`` for no grant. The job id is waited for up to
    ``REDEEM_WAIT_SECONDS`` while the grant is live, since the job may
    start before processes wrote it.
    """
    token_job = await windmill_client.job_of_token(wm_token)
    if token_job is None:
        raise GrantBindingError()
    deadline = time.monotonic() + REDEEM_WAIT_SECONDS
    while True:
        row = await pool.fetchrow(
            f"SELECT job_id, expires_at <= now() AS expired FROM {_table()} "
            "WHERE id = $1",
            grant_id,
        )
        if row is None:
            raise GrantNotFound()
        job_id = row["job_id"]
        # Another job's token learns nothing, not even that the grant
        # expired, and deletes nothing.
        if job_id is not None and not _same_job(token_job, job_id):
            raise GrantBindingError()
        if row["expired"]:
            if job_id is not None and not await _end_waiting_run(pool, job_id):
                # Left for housekeeping, which deletes the grant and ends
                # the run as a queue wait.
                raise GrantExpiredError()
            deleted = await pool.fetchval(
                f"DELETE FROM {_table()} "
                "WHERE id = $1 AND job_id IS NOT DISTINCT FROM $2 RETURNING id",
                grant_id,
                job_id,
            )
            if deleted is None:
                # Changed under us: redeemed, cleared, or just bound.
                raise GrantNotFound()
            raise GrantExpiredError()
        if job_id is not None:
            break
        if time.monotonic() >= deadline:
            raise GrantBindingError()
        await asyncio.sleep(_REDEEM_POLL_SECONDS)
    ciphertext = await pool.fetchval(
        f"DELETE FROM {_table()} WHERE id = $1 AND job_id = $2 "
        "AND expires_at > now() RETURNING ciphertext",
        grant_id,
        job_id,
    )
    if ciphertext is None:
        # Redeemed by a concurrent call, or expired a moment ago.
        raise GrantNotFound()
    return bytes(ciphertext)
