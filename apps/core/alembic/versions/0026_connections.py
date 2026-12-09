"""Saved connections: the connection items, each user's pins and last use, and
what each connection layer shows (connections spec section 6).

`connection` is a content item like a layer (space, folder, Restricted, trash)
holding a service's address, its delivery, the encrypted sign-in and the last
service description geoapi read. `connection_user` keeps each user's pin and
last use for the rail. `connection_layer` links a `layer` row to the connection
it draws from, with the resource it shows; purging the connection keeps the row
with `connection_id` NULL. `layer` itself gets no column.

Follows `0025_assistant_documents`. A fresh database gets the tables from
the models (``init``), so every step checks the catalog first, like every
revision since the squashed baseline.

Revision ID: 0026_connections
Revises: 0025_assistant_documents
"""

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from core.core.config import settings
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as UUID_PG

_ALEMBIC_DIR = str(Path(__file__).resolve().parents[1])
if _ALEMBIC_DIR not in sys.path:
    sys.path.append(_ALEMBIC_DIR)

import helpers as h  # noqa: E402

revision = "0026_connections"
down_revision = "0025_assistant_documents"
branch_labels = None
depends_on = None

S = settings.SCHEMA

#: This revision adds the `connection` resource type, which `effective_role`
#: must know, so the revision re-applies the file (as `0024_catalog_bundles`
#: re-applied it for the bundle columns).
EFFECTIVE_ROLE_SQL = (
    Path(__file__).parents[2]
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "authz"
    / "effective_role.sql"
)


def _has_effective_role() -> bool:
    """A fresh database gets its functions from `initial_data`, after the chain."""
    return bool(
        op.get_bind().scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n "
                "ON n.oid = p.pronamespace WHERE n.nspname = :s "
                "AND p.proname = 'effective_role')"
            ),
            {"s": S},
        )
    )


def _apply_effective_role() -> None:
    """Re-apply the file where the database holds `effective_role`, as
    `0028_connectors_2a` installs its functions: bodies not checked for this
    revision's transaction and the setting put back right after, since the
    current file may name tables a later revision adds (`initial_data`
    recreates every function, checked, after head)."""
    if not _has_effective_role():
        return
    conn = op.get_bind()
    checked = conn.execute(
        sa.text("SELECT current_setting('check_function_bodies')")
    ).scalar_one()
    conn.execute(sa.text("SELECT set_config('check_function_bodies', 'off', true)"))
    sql = EFFECTIVE_ROLE_SQL.read_text().replace("customer.", f"{S}.")
    conn.execute(sa.text(sql))
    conn.execute(
        sa.text("SELECT set_config('check_function_bodies', :checked, true)"),
        {"checked": checked},
    )


#: `DateTimeBase.created_at`'s default, as `init` creates it.
_CREATED_AT_DEFAULT = sa.text(
    "to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', "
    "'YYYY-MM-DD\"T\"HH24:MI:SSOF')::timestamptz"
)


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, TIMESTAMP(timezone=True), nullable=True)


def upgrade() -> None:
    if not h.table_exists("connection", S):
        op.create_table(
            "connection",
            sa.Column(
                "id",
                UUID_PG(as_uuid=True),
                primary_key=True,
                nullable=False,
                server_default=sa.text("uuid_generate_v4()"),
            ),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("kind", sa.Text(), nullable=False),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column(
                "config",
                JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column("delivery", sa.Text(), nullable=False),
            sa.Column("auth_kind", sa.Text(), nullable=False, server_default="none"),
            sa.Column("secret_encrypted", sa.Text(), nullable=True),
            sa.Column("secret_hint", JSONB(), nullable=True),
            sa.Column(
                "allow_public",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
            sa.Column(
                "restricted",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
            sa.Column("status", sa.Text(), nullable=False, server_default="unknown"),
            sa.Column("status_detail", sa.Text(), nullable=True),
            _timestamp("checked_at"),
            _timestamp("failing_since"),
            sa.Column("gallery_id", sa.Text(), nullable=True),
            sa.Column(
                "user_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "space_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.space.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "folder_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.folder.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("updated_at", TIMESTAMP(timezone=True), nullable=False),
            sa.Column(
                "created_at",
                TIMESTAMP(timezone=True),
                nullable=False,
                server_default=_CREATED_AT_DEFAULT,
            ),
            _timestamp("deleted_at"),
            sa.Column("service_description", JSONB(), nullable=True),
            _timestamp("described_at"),
            schema=S,
        )
    h.create_index_if_missing("ix_connection_space_id", "connection", ["space_id"], S)

    if not h.table_exists("connection_user", S):
        op.create_table(
            "connection_user",
            sa.Column(
                "connection_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.connection.id", ondelete="CASCADE"),
                primary_key=True,
                nullable=False,
            ),
            sa.Column(
                "user_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.user.id", ondelete="CASCADE"),
                primary_key=True,
                nullable=False,
            ),
            _timestamp("pinned_at"),
            _timestamp("last_used_at"),
            schema=S,
        )

    if not h.table_exists("connection_layer", S):
        op.create_table(
            "connection_layer",
            sa.Column(
                "layer_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.layer.id", ondelete="CASCADE"),
                primary_key=True,
                nullable=False,
            ),
            sa.Column(
                "connection_id",
                UUID_PG(as_uuid=True),
                sa.ForeignKey(f"{S}.connection.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("resource", JSONB(), nullable=False),
            sa.Column("legend_urls", ARRAY(sa.Text()), nullable=True),
            sa.Column("styles", JSONB(), nullable=True),
            sa.Column("state", sa.Text(), nullable=False, server_default="ok"),
            sa.Column(
                "updated_at",
                TIMESTAMP(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            schema=S,
        )
    # Purging a connection looks up the layers that name it.
    h.create_index_if_missing(
        "ix_connection_layer_connection_id", "connection_layer", ["connection_id"], S
    )
    _apply_effective_role()


def downgrade() -> None:
    h.drop_table_if_present("connection_layer", S)
    h.drop_table_if_present("connection_user", S)
    h.drop_table_if_present("connection", S)
    # Re-applying keeps one source of truth. The file still names the
    # `connection` table, but only in plpgsql branches that run for that type
    # alone, so every other type keeps working; asking about a connection
    # would raise, and nothing does once the tables are gone.
    _apply_effective_role()
