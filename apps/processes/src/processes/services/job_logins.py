"""A database login of its own for each tools job (spec 9.4).

The role admin (JOB_ROLE_ADMIN_USER, CREATEROLE) creates the group role
`goat_job` once and, per job, a login `goat_job_<12 hex>`: a member of the
group, `VALID UNTIL` the job's limit plus a margin, with the group as its
default role (`ALTER ROLE ... SET role`, which a transaction pooler cannot
drop the way it drops startup options), so the login acts as the group. Its
password reaches the server only as a SCRAM-SHA-256 verifier, so the
plaintext is in no statement the server logs. What the group may touch is
`customer.goat_job_grants()`, which processes runs at every start as the
schemas' owner.

`VALID UNTIL` stops new connections only, so housekeeping
(`drop_expired_job_logins`) ends an expired login's open sessions before it
drops the login. PostgreSQL 16 and later give the admin ADMIN on the roles it
creates but not their privileges, so it grants itself the login first: that
lets it end the login's sessions and, should the login own something after
all, hand that to the group (REASSIGN OWNED, then DROP OWNED) before DROP
ROLE.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import asyncpg
from goatlib.config.postgres import asyncpg_connect_args
from goatlib.grants import DbLogin

from processes.config import settings
from processes.services.storage_scopes import StorageScope

logger = logging.getLogger(__name__)

JOB_GROUP_ROLE = "goat_job"
# The tools worker's JOB_DEFAULT_TIMEOUT plus a margin for the queue.
JOB_LOGIN_LIFETIME_SECONDS = 2500 + 600

# Role names go into DDL: lower-case identifiers only, so they need no
# quoting rules beyond the double quotes they get anyway.
_ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_APPLICATION_NAME = "goat-processes-job-logins"
_CONNECT_TIMEOUT = 10
# How long ending a session may take before the drop goes on regardless.
_TERMINATE_WAIT_MS = 5000


@dataclass
class JobCredentials:
    """What a job's grant carries besides the connection's sign-in: a
    database login of its own, and storage credentials for `storage`."""

    db: bool = True
    storage: StorageScope | None = None


@dataclass(frozen=True)
class PgLogin:
    """Where and as whom processes connects for role work."""

    user: str
    password: str = field(repr=False)
    host: str
    port: int
    database: str
    transaction_pooler: bool = False


def role_admin_login() -> PgLogin | None:
    """The role admin from the settings; None without its password."""
    password = settings.JOB_ROLE_ADMIN_PASSWORD.get_secret_value()
    if not password:
        return None
    return PgLogin(
        user=settings.JOB_ROLE_ADMIN_USER,
        password=password,
        host=settings.POSTGRES_SERVER,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        transaction_pooler=settings.POSTGRES_TRANSACTION_POOLER,
    )


def app_login() -> PgLogin:
    """The app's own database user, which owns the schemas."""
    return PgLogin(
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        host=settings.POSTGRES_SERVER,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        transaction_pooler=settings.POSTGRES_TRANSACTION_POOLER,
    )


def _role(name: str) -> str:
    """`name` (a role or schema name) double-quoted for SQL, or ValueError."""
    if not isinstance(name, str) or not _ROLE_NAME.fullmatch(name):
        raise ValueError(f"not a name processes manages: {name!r}")
    return f'"{name}"'


def scram_verifier(password: str, iterations: int = 4096) -> str:
    """The SCRAM-SHA-256 verifier PostgreSQL stores for `password`
    (RFC 5802, RFC 7677), with a fresh salt."""
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", "sha256").digest()

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode()

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def create_login_statements(
    name: str, password: str, *, valid_until: datetime, group: str
) -> list[str]:
    """The DDL that creates a job login; it holds the verifier, never the
    password."""
    if valid_until.tzinfo is None:
        raise ValueError("valid_until needs a time zone")
    login, group_role = _role(name), _role(group)
    return [
        f"CREATE ROLE {login} LOGIN PASSWORD '{scram_verifier(password)}' "
        f"VALID UNTIL '{valid_until.isoformat()}' IN ROLE {group_role}",
        f"ALTER ROLE {login} SET role = '{group}'",
    ]


async def _connect(login: PgLogin) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=login.host,
        port=login.port,
        user=login.user,
        password=login.password,
        database=login.database,
        timeout=_CONNECT_TIMEOUT,
        **asyncpg_connect_args(_APPLICATION_NAME, login.transaction_pooler),
    )


def _admin(admin: PgLogin | None) -> PgLogin:
    admin = admin or role_admin_login()
    if admin is None:
        raise RuntimeError("JOB_ROLE_ADMIN_PASSWORD is not set: no job logins")
    return admin


async def ensure_job_group(
    group: str = JOB_GROUP_ROLE, *, admin: PgLogin | None = None
) -> bool:
    """Creates the NOLOGIN group as the role admin when missing (which gives
    the admin ADMIN on it); True when it created it."""
    group_role = _role(group)
    con = await _connect(_admin(admin))
    try:
        if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", group):
            return False
        try:
            await con.execute(f"CREATE ROLE {group_role} NOLOGIN")
        except asyncpg.DuplicateObjectError:
            return False  # another processes replica was first
        return True
    finally:
        await con.close()


async def admin_holds_group(
    group: str = JOB_GROUP_ROLE, *, admin: PgLogin | None = None
) -> bool:
    """Whether the role admin may make members of `group`: ADMIN on it, which
    it holds when it created the group itself (PostgreSQL 16 and later)."""
    _role(group)
    con = await _connect(_admin(admin))
    try:
        return bool(
            await con.fetchval(
                "SELECT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) "
                "OR EXISTS (SELECT 1 FROM pg_auth_members m "
                "JOIN pg_roles g ON g.oid = m.roleid AND g.rolname = $1 "
                "JOIN pg_roles a ON a.oid = m.member AND a.rolname = current_user "
                "WHERE m.admin_option)",
                group,
            )
        )
    finally:
        await con.close()


async def run_job_grants(
    *,
    group: str = JOB_GROUP_ROLE,
    login: PgLogin | None = None,
    schema: str | None = None,
    catalog_schema: str | None = None,
) -> None:
    """Runs `<schema>.goat_job_grants(group)` as the schemas' owner, with the
    DuckLake catalog schema in `goat.ducklake_catalog_schema`. Setting and
    call share one transaction, so a transaction pooler keeps them together
    and the setting ends with it."""
    _role(group)
    schema = schema or settings.CUSTOMER_SCHEMA
    catalog_schema = catalog_schema or settings.DUCKLAKE_CATALOG_SCHEMA
    con = await _connect(login or app_login())
    try:
        async with con.transaction():
            await con.execute(
                "SELECT set_config('goat.ducklake_catalog_schema', $1, true)",
                catalog_schema,
            )
            await con.execute(f"SELECT {_role(schema)}.goat_job_grants($1)", group)
    finally:
        await con.close()


async def create_job_login(
    *,
    now: datetime,
    group: str = JOB_GROUP_ROLE,
    admin: PgLogin | None = None,
) -> DbLogin:
    """A new login for one job, valid until `now` plus the job's lifetime."""
    name = f"{group}_{secrets.token_hex(6)}"
    password = secrets.token_urlsafe(32)
    valid_until = now + timedelta(seconds=JOB_LOGIN_LIFETIME_SECONDS)
    statements = create_login_statements(
        name, password, valid_until=valid_until, group=group
    )
    con = await _connect(_admin(admin))
    try:
        async with con.transaction():
            for statement in statements:
                await con.execute(statement)
    finally:
        await con.close()
    return DbLogin(user=name, password=password, role=group, valid_until=valid_until)


async def _drop_login(con: asyncpg.Connection, name: str, group: str) -> bool:
    """Ends the login's sessions and drops it; what it owns goes to the
    group. False when the login was already gone (a concurrent sweep)."""
    login, group_role = _role(name), _role(group)
    # On its own, so it stays when the drop below fails: NOLOGIN also takes
    # the login out of pg_shadow, which a pooler's auth_query reads.
    try:
        await con.execute(f"ALTER ROLE {login} NOLOGIN")
    except asyncpg.UndefinedObjectError:
        return False
    # Holding the login's privileges is what lets the admin end its sessions
    # and reassign what it owns. The grant lives only in this transaction: a
    # failed drop rolls it back, so the admin never stays a member of the
    # login (and through it of the group).
    async with con.transaction():
        await con.execute(f"GRANT {login} TO CURRENT_USER")
        await con.execute(
            "SELECT pg_terminate_backend(pid, $2) FROM pg_stat_activity "
            "WHERE usename = $1",
            name,
            _TERMINATE_WAIT_MS,
        )
        try:
            async with con.transaction():
                await con.execute(f"DROP ROLE {login}")
        except asyncpg.DependentObjectsStillExistError:
            # REASSIGN and DROP OWNED act on this database only.
            await con.execute(f"REASSIGN OWNED BY {login} TO {group_role}")
            await con.execute(f"DROP OWNED BY {login}")
            await con.execute(f"DROP ROLE {login}")
    return True


async def drop_job_login(
    name: str, *, group: str = JOB_GROUP_ROLE, admin: PgLogin | None = None
) -> bool:
    """Drops one job login now, its open sessions ended first (a login whose
    job was never submitted); False when it was already gone."""
    _role(name)
    con = await _connect(_admin(admin))
    try:
        return await _drop_login(con, name, group)
    finally:
        await con.close()


async def drop_expired_job_logins(
    *,
    now: datetime,
    group: str = JOB_GROUP_ROLE,
    admin: PgLogin | None = None,
) -> int:
    """Drops the group's logins whose `VALID UNTIL` is before `now`, open
    sessions ended first; how many it dropped. A login it cannot drop is
    logged and left for the next run."""
    _role(group)
    if now.tzinfo is None:
        raise ValueError("now needs a time zone")
    con = await _connect(_admin(admin))
    try:
        expired = await con.fetch(
            "SELECT r.rolname FROM pg_roles r "
            "JOIN pg_auth_members m ON m.member = r.oid "
            "JOIN pg_roles g ON g.oid = m.roleid AND g.rolname = $1 "
            "WHERE r.rolvaliduntil < $2 AND r.rolname ~ ('^' || $1::text || '_[0-9a-f]{12}$') "
            "ORDER BY r.rolvaliduntil",
            group,
            now,
        )
        dropped = 0
        for row in expired:
            try:
                if await _drop_login(con, row["rolname"], group):
                    dropped += 1
            except asyncpg.PostgresError as error:
                logger.error(
                    "The expired job login %s could not be dropped: %s",
                    row["rolname"],
                    error,
                )
        return dropped
    finally:
        await con.close()


async def prepare_job_roles(*, admin: PgLogin | None = None) -> None:
    """At start: the group when missing (as the role admin), then the grants
    (as the owner). Each failure is logged, never raised: processes starts
    either way, and the next start tries again."""
    admin = admin or role_admin_login()
    if admin is None:
        logger.warning(
            "JOB_ROLE_ADMIN_PASSWORD is not set: processes creates no job "
            "logins and does not create the %s role",
            JOB_GROUP_ROLE,
        )
    else:
        try:
            if await ensure_job_group(JOB_GROUP_ROLE, admin=admin):
                logger.info("Created the %s role", JOB_GROUP_ROLE)
            elif not await admin_holds_group(JOB_GROUP_ROLE, admin=admin):
                # Someone else created the group: every job login would fail.
                logger.error(
                    "%s does not hold ADMIN on the %s role, so it cannot create "
                    "job logins. As a superuser run: GRANT %s TO %s WITH ADMIN OPTION",
                    admin.user,
                    JOB_GROUP_ROLE,
                    JOB_GROUP_ROLE,
                    admin.user,
                )
        except Exception as error:  # noqa: BLE001
            logger.error(
                "The %s role could not be created as %s: %s",
                JOB_GROUP_ROLE,
                admin.user,
                error,
            )
    try:
        await run_job_grants(
            group=JOB_GROUP_ROLE, catalog_schema=settings.DUCKLAKE_CATALOG_SCHEMA
        )
        logger.info("Granted the %s role its privileges", JOB_GROUP_ROLE)
    except Exception as error:  # noqa: BLE001
        logger.error("goat_job_grants() failed: %s", error)
