"""Connectors 2a: keep updated, job grants and OGC service entries
(connectors phase 2 spec 7.1, 7.3, 7.4).

`connection` gets `parent_id` (an OGC service entry's children point at it),
`default_schedule` and `reached_at`. `connection_layer` gets a copy's
schedule and refresh state. New tables: `connection_refresh_run` (the refresh
log, whose unique partial index on running runs keeps two runs of one layer
from overlapping), `connection_job_grant` (a sign-in sealed for one tools
job), `child_job_parent` (the jobs processes submitted that may start jobs of
their own) and `connector_request` ("Ask for it").

The revision then installs the two functions of `functions/connections/`
itself, as `0005_home_templates` installs the authz functions (bodies not
checked, the `customer.` prefix replaced by the schema; `initial_data`
reinstalls every function after head), and calls `goat_job_grants()`, which
does nothing until processes has created the `goat_job` role.

The downgrade refuses while an OGC service entry has children: dropping
`parent_id` would leave each child a standalone item without its sign-in.

Follows `0027_connection_backfill`. A fresh database gets the tables and
columns from the models (``init``), so every step checks the catalog first.

Revision ID: 0028_connectors_2a
Revises: 0027_connection_backfill
"""

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from core.core.config import settings
from sqlalchemy.dialects.postgresql import BYTEA, JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as UUID_PG

_ALEMBIC_DIR = str(Path(__file__).resolve().parents[1])
if _ALEMBIC_DIR not in sys.path:
    sys.path.append(_ALEMBIC_DIR)

import helpers as h  # noqa: E402

revision = "0028_connectors_2a"
down_revision = "0027_connection_backfill"
branch_labels = None
depends_on = None

S = settings.SCHEMA

#: Installed in this order: goat_job_grants grants EXECUTE on connection_child.
SQL_FILES = ["connection_child.sql", "goat_job_grants.sql"]
SQL_DIR = (
    Path(__file__).parents[2]
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
)
#: What the downgrade drops, with the signatures the files create.
FUNCTIONS = (
    "connection_child(uuid, text, text, text)",
    "goat_job_grants(text)",
)

#: `connection_layer`'s CHECK constraints, as the model declares them.
LAYER_CHECKS = {
    "ck_connection_layer_schedule_freq": (
        "schedule_freq IN ('off', 'hourly', 'daily', 'weekly', 'monthly')"
    ),
    "ck_connection_layer_schedule_time": (
        "schedule_time IN ('06:00', '12:00', '18:00')"
    ),
    "ck_connection_layer_schedule_weekday": "schedule_weekday BETWEEN 1 AND 7",
    "ck_connection_layer_schedule_monthday": (
        "schedule_monthday IN (1, 5, 10, 15, 20, 28)"
    ),
    "ck_connection_layer_refresh_status": (
        "refresh_status IN ('updated', 'refreshing', 'paused', 'needs_review')"
    ),
    "ck_connection_layer_waive_check": (
        "waive_check IN ('column_removed', 'zero_rows')"
    ),
}


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, TIMESTAMP(timezone=True), nullable=True)


def _id() -> sa.Column:
    return sa.Column(
        "id",
        UUID_PG(as_uuid=True),
        primary_key=True,
        nullable=False,
        server_default=sa.text("uuid_generate_v4()"),
    )


def _connection_columns() -> list[sa.Column]:
    return [
        sa.Column("parent_id", UUID_PG(as_uuid=True), nullable=True),
        sa.Column("default_schedule", JSONB(), nullable=True),
        _timestamp("reached_at"),
    ]


def _layer_columns() -> list[sa.Column]:
    return [
        sa.Column("schedule_freq", sa.Text(), nullable=False, server_default="off"),
        sa.Column("schedule_time", sa.Time(), nullable=True),
        sa.Column("schedule_weekday", sa.SmallInteger(), nullable=True),
        sa.Column("schedule_monthday", sa.SmallInteger(), nullable=True),
        sa.Column("schedule_tz", sa.Text(), nullable=True),
        _timestamp("next_refresh_at"),
        sa.Column("refresh_status", sa.Text(), nullable=True),
        sa.Column(
            "failure_count",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        _timestamp("last_refresh_at"),
        _timestamp("last_success_at"),
        sa.Column("review", JSONB(), nullable=True),
        sa.Column("source_version", sa.Text(), nullable=True),
        sa.Column("waive_check", sa.Text(), nullable=True),
    ]


def _connection() -> None:
    for column in _connection_columns():
        h.add_column_if_missing("connection", column, S)
    h.ensure_fk(
        "connection_parent_id_fkey",
        "connection",
        "connection",
        ["parent_id"],
        ["id"],
        S,
        ondelete="CASCADE",
    )
    h.create_index_if_missing("ix_connection_parent_id", "connection", ["parent_id"], S)
    # One child per kind of an OGC service entry (connection_child).
    h.create_index_if_missing(
        "ux_connection_parent_kind",
        "connection",
        ["parent_id", "kind"],
        S,
        unique=True,
        postgresql_where=sa.text("parent_id IS NOT NULL"),
    )


def _connection_layer() -> None:
    for column in _layer_columns():
        h.add_column_if_missing("connection_layer", column, S)
    for name, condition in LAYER_CHECKS.items():
        if not h.constraint_exists("connection_layer", name, S):
            op.create_check_constraint(name, "connection_layer", condition, schema=S)
    # The dispatcher's due copies; a copy queued by "Refresh all now" can be
    # Off, so the predicate is the time, not the schedule.
    h.create_index_if_missing(
        "ix_connection_layer_due",
        "connection_layer",
        ["next_refresh_at"],
        S,
        postgresql_where=sa.text("next_refresh_at IS NOT NULL"),
    )


def _refresh_run() -> None:
    if not h.table_exists("connection_refresh_run", S):
        op.create_table(
            "connection_refresh_run",
            _id(),
            sa.Column(
                "layer_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.layer.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "connection_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.connection.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("batch_id", UUID_PG(as_uuid=True), nullable=False),
            sa.Column("trigger", sa.Text(), nullable=False),
            sa.Column(
                "started_at",
                TIMESTAMP(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            _timestamp("finished_at"),
            sa.Column("outcome", sa.Text(), nullable=False, server_default="running"),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("message", sa.Text(), nullable=True),
            sa.Column("rows", sa.BigInteger(), nullable=True),
            sa.Column("bytes", sa.BigInteger(), nullable=True),
            sa.Column("pages", sa.BigInteger(), nullable=True),
            sa.Column(
                "capped",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
            sa.Column("job_id", sa.Text(), nullable=True),
            sa.Column("requested_by", UUID_PG(as_uuid=True), nullable=True),
            sa.CheckConstraint(
                "char_length(message) <= 500",
                name="ck_connection_refresh_run_message",
            ),
            schema=S,
        )
    # The overlap guard: at most one running run per layer.
    h.create_index_if_missing(
        "ux_connection_refresh_run_running",
        "connection_refresh_run",
        ["layer_id"],
        S,
        unique=True,
        postgresql_where=sa.text("outcome = 'running'"),
    )
    h.create_index_if_missing(
        "ix_connection_refresh_run_connection",
        "connection_refresh_run",
        ["connection_id", sa.text("started_at DESC")],
        S,
    )


def _job_grant() -> None:
    if not h.table_exists("connection_job_grant", S):
        op.create_table(
            "connection_job_grant",
            _id(),
            sa.Column("connection_id", UUID_PG(as_uuid=True), nullable=True),
            sa.Column("job_id", sa.Text(), nullable=True),
            sa.Column("ciphertext", BYTEA(), nullable=False),
            sa.Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
            schema=S,
        )
    h.create_index_if_missing(
        "ix_connection_job_grant_expires_at",
        "connection_job_grant",
        ["expires_at"],
        S,
    )


def _child_job_parent() -> None:
    if not h.table_exists("child_job_parent", S):
        op.create_table(
            "child_job_parent",
            sa.Column("job_id", sa.Text(), primary_key=True, nullable=False),
            sa.Column("script_path", sa.Text(), nullable=False),
            sa.Column("user_id", UUID_PG(as_uuid=True), nullable=False),
            sa.Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
            schema=S,
        )
    h.create_index_if_missing(
        "ix_child_job_parent_expires_at",
        "child_job_parent",
        ["expires_at"],
        S,
    )


def _connector_request() -> None:
    if not h.table_exists("connector_request", S):
        op.create_table(
            "connector_request",
            _id(),
            sa.Column("connector", sa.Text(), nullable=False),
            sa.Column("user_id", UUID_PG(as_uuid=True), nullable=True),
            sa.Column("organization_id", UUID_PG(as_uuid=True), nullable=True),
            sa.Column(
                "created_at",
                TIMESTAMP(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("text", sa.Text(), nullable=True),
            sa.CheckConstraint(
                'char_length("text") <= 1000', name="ck_connector_request_text"
            ),
            schema=S,
        )


def _install_functions(conn: sa.engine.Connection) -> None:
    """Install the connection functions, as `0005_home_templates` installs
    the authz ones: the files' `customer.` prefix replaced by the schema
    (plain string replace, as create_functions.py does), bodies not checked
    for this revision's transaction and the setting put back right after."""
    checked = conn.execute(
        sa.text("SELECT current_setting('check_function_bodies')")
    ).scalar_one()
    conn.execute(sa.text("SELECT set_config('check_function_bodies', 'off', true)"))
    for name in SQL_FILES:
        sql_text = (SQL_DIR / name).read_text().replace("customer.", f"{S}.")
        conn.execute(sa.text(sql_text))
    conn.execute(
        sa.text("SELECT set_config('check_function_bodies', :checked, true)"),
        {"checked": checked},
    )


def upgrade() -> None:
    _connection()
    _connection_layer()
    _refresh_run()
    _job_grant()
    _child_job_parent()
    _connector_request()
    conn = op.get_bind()
    _install_functions(conn)
    conn.execute(sa.text(f"SELECT {S}.goat_job_grants()"))


#: The guard trigger functions `goat_job_grants()` creates in this schema,
#: with their triggers on tables that outlive this revision (0026's and the
#: DuckLake catalog's), so the downgrade finds the triggers by function. The
#: upgrade installs the current file, so every guard it creates is named.
GUARD_FUNCTIONS = (
    "connection_job_guard",
    "goat_job_path_guard",
    "goat_job_metadata_guard",
)


def _drop_job_guards(conn: sa.engine.Connection) -> None:
    statements = conn.execute(
        sa.text(
            "SELECT format('DROP TRIGGER %I ON %I.%I', "
            "t.tgname, n.nspname, c.relname) FROM pg_trigger t "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace pn ON pn.oid = p.pronamespace "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE pn.nspname = :s AND NOT t.tgisinternal "
            "AND p.proname = ANY(:functions)"
        ),
        {"s": S, "functions": list(GUARD_FUNCTIONS)},
    ).scalars()
    # Not `sa.text`: a quoted name may hold a colon, which it would bind.
    # psycopg still rewrites `%` in driver-level SQL, which no schema or
    # trigger name here holds (they are fixed or come from settings).
    for statement in list(statements):
        conn.exec_driver_sql(statement)
    for name in GUARD_FUNCTIONS:
        conn.execute(sa.text(f"DROP FUNCTION IF EXISTS {S}.{name}()"))


def downgrade() -> None:
    if h.column_exists("connection", "parent_id", S):
        children = (
            op.get_bind()
            .execute(
                sa.text(
                    f"SELECT count(*) FROM {S}.connection WHERE parent_id IS NOT NULL"
                )
            )
            .scalar_one()
        )
        if children:
            raise RuntimeError(
                f"Refusing to downgrade: {children} OGC service connections have "
                "a parent_id; delete their OGC services entries first"
            )
    _drop_job_guards(op.get_bind())
    for function in FUNCTIONS:
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS {S}.{function}"))
    h.drop_table_if_present("connector_request", S)
    h.drop_table_if_present("child_job_parent", S)
    h.drop_table_if_present("connection_job_grant", S)
    h.drop_table_if_present("connection_refresh_run", S)
    h.drop_index_if_present("ix_connection_layer_due", "connection_layer", S)
    for name in LAYER_CHECKS:
        h.drop_constraint_if_present(name, "connection_layer", S, type_="check")
    for column in _layer_columns():
        h.drop_column_if_present("connection_layer", column.name, S)
    h.drop_index_if_present("ux_connection_parent_kind", "connection", S)
    h.drop_index_if_present("ix_connection_parent_id", "connection", S)
    for column in _connection_columns():
        h.drop_column_if_present("connection", column.name, S)
