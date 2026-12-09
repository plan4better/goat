"""Job grants: USAGE on the schema PostGIS lives in, and a table's row group
size in DuckLake's options.

`goat_job_grants()` now grants the job role USAGE on the PostGIS extension's
schema (usually `public`), so jobs find ST_* functions where a deployment
takes that schema's USAGE away from PUBLIC. It also lets jobs INSERT into and
UPDATE the catalog's `ducklake_metadata`, held by a guard trigger
(`goat_job_metadata_guard`) to one row shape: a table's
`parquet_row_group_size`, which DuckLake inserts when a layer of large
geometries is written in Hilbert order (goatlib's `create_hilbert_table`) and
updates in place when the option is set again for that table. An update
changes the value only. Every catalog-wide option, and any delete, stays out
of reach.

The function lives in the database, so the revision re-applies its file, as
`0026_connections` re-applied `effective_role.sql`, and runs it, as
`0028_connectors_2a` does, which does nothing until processes has created the
`goat_job` role (processes runs it again at every start, naming its catalog
schema).

The downgrade drops the metadata guard with its triggers and takes INSERT and
UPDATE on those tables back from `goat_job`. The USAGE on the PostGIS schema stays: an
older body grants nothing in that schema it would conflict with.

Revision ID: 0030_job_grants_postgis
Revises: 0029_connectors_2a_data
"""

from pathlib import Path

import sqlalchemy as sa
from alembic import op
from core.core.config import settings

revision = "0030_job_grants_postgis"
down_revision = "0029_connectors_2a_data"
branch_labels = None
depends_on = None

S = settings.SCHEMA

GOAT_JOB_GRANTS_SQL = (
    Path(__file__).parents[2]
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
    / "goat_job_grants.sql"
)


def _has_goat_job_grants() -> bool:
    """A fresh database gets its functions from `initial_data`, after the chain."""
    return bool(
        op.get_bind().scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n "
                "ON n.oid = p.pronamespace WHERE n.nspname = :s "
                "AND p.proname = 'goat_job_grants')"
            ),
            {"s": S},
        )
    )


def upgrade() -> None:
    """Re-apply the file where the database holds `goat_job_grants`, as
    `0028_connectors_2a` installs it: bodies not checked for this revision's
    transaction and the setting put back right after (`initial_data`
    recreates every function, checked, after head)."""
    if not _has_goat_job_grants():
        return
    conn = op.get_bind()
    checked = conn.execute(
        sa.text("SELECT current_setting('check_function_bodies')")
    ).scalar_one()
    conn.execute(sa.text("SELECT set_config('check_function_bodies', 'off', true)"))
    sql = GOAT_JOB_GRANTS_SQL.read_text().replace("customer.", f"{S}.")
    conn.execute(sa.text(sql))
    conn.execute(
        sa.text("SELECT set_config('check_function_bodies', :checked, true)"),
        {"checked": checked},
    )
    conn.execute(sa.text(f"SELECT {S}.goat_job_grants()"))


def downgrade() -> None:
    conn = op.get_bind()
    guarded = conn.execute(
        sa.text(
            "SELECT quote_ident(t.tgname), "
            "format('%I.%I', n.nspname, c.relname) FROM pg_trigger t "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace pn ON pn.oid = p.pronamespace "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE pn.nspname = :s AND NOT t.tgisinternal "
            "AND p.proname = 'goat_job_metadata_guard'"
        ),
        {"s": S},
    ).all()
    role = conn.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = 'goat_job'"))
    # Not `sa.text`: a quoted name may hold a colon, which it would bind.
    for trigger, table in guarded:
        conn.exec_driver_sql(f"DROP TRIGGER {trigger} ON {table}")
        if role:
            conn.exec_driver_sql(f"REVOKE INSERT, UPDATE ON {table} FROM goat_job")
    conn.execute(sa.text(f"DROP FUNCTION IF EXISTS {S}.goat_job_metadata_guard()"))
