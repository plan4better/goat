"""AI assistant: files attached to a conversation (scratch files).

Kept in the assistant's schema, not as assets in My Content: an attached PDF
belongs to its conversation and goes with it. Idempotent like the revisions
before it.

Revision ID: 0025_assistant_documents
Revises: 0024_catalog_bundles
"""

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from core.core.config import settings

_ALEMBIC_DIR = str(Path(__file__).resolve().parents[1])
if _ALEMBIC_DIR not in sys.path:
    sys.path.append(_ALEMBIC_DIR)

import helpers as h  # noqa: E402

revision = "0025_assistant_documents"
down_revision = "0024_catalog_bundles"
branch_labels = None
depends_on = None

A = settings.ASSISTANT_SCHEMA


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.TIMESTAMP(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def upgrade() -> None:
    if not h.table_exists("document", A):
        op.create_table(
            "document",
            sa.Column(
                "id",
                sa.UUID(),
                server_default=sa.text("gen_random_uuid()"),
                nullable=False,
            ),
            sa.Column("conversation_id", sa.UUID(), nullable=False),
            sa.Column("user_id", sa.UUID(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("media_type", sa.Text(), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.Text(), nullable=False),
            sa.Column("data", sa.LargeBinary(), nullable=False),
            sa.Column(
                "page_count", sa.Integer(), server_default=sa.text("0"), nullable=False
            ),
            sa.Column(
                "pages",
                postgresql.JSONB(astext_type=sa.Text()),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            _timestamp("created_at"),
            _timestamp("last_used_at"),
            sa.CheckConstraint("size_bytes > 0", name="ck_assistant_document_size"),
            sa.ForeignKeyConstraint(
                ["conversation_id"], [f"{A}.conversation.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
            schema=A,
        )
    h.create_index_if_missing(
        "ix_assistant_document_conversation",
        "document",
        ["conversation_id", "created_at"],
        A,
    )
    h.create_index_if_missing(
        "ix_assistant_document_last_used", "document", ["last_used_at"], A
    )


def downgrade() -> None:
    h.drop_table_if_present("document", A)
