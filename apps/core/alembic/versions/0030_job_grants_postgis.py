"""Job grants: USAGE on the schema PostGIS lives in.

`goat_job_grants()` now grants the job role USAGE on the PostGIS extension's
schema (usually `public`), so jobs find ST_* functions where a deployment
takes that schema's USAGE away from PUBLIC. The function lives in the
database, so the revision re-applies its file, as `0026_connections`
re-applied `effective_role.sql`, and runs it, as `0028_connectors_2a` does,
which does nothing until processes has created the `goat_job` role.

The downgrade does nothing: an older body grants a subset of this one, and
processes runs the function again at every start.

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
    pass
