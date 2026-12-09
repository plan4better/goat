"""Connectors 2a data step (connectors phase 2 spec 7.6).

Every phase 1 WFS copy (a `connection_layer` row of a `wfs` connection whose
layer is a feature layer) counts as updated, its layer's `updated_at` as its
last successful refresh. Its schedule stays Off: nobody chose one, so none
starts on its own. Every connection was last reached when it was last
described.

Only rows not set yet are written, so a second run changes nothing. The
downgrade does nothing: the columns go with `0028_connectors_2a`.

Revision ID: 0029_connectors_2a_data
Revises: 0028_connectors_2a
"""

import sqlalchemy as sa
from alembic import op
from core.core.config import settings

revision = "0029_connectors_2a_data"
down_revision = "0028_connectors_2a"
branch_labels = None
depends_on = None

S = settings.SCHEMA


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            f"""UPDATE {S}.connection_layer cl
                SET refresh_status = 'updated', last_success_at = l.updated_at
                FROM {S}.connection c, {S}.layer l
                WHERE c.id = cl.connection_id
                  AND l.id = cl.layer_id
                  AND c.kind = 'wfs'
                  AND l.type = 'feature'
                  AND cl.refresh_status IS NULL"""
        )
    )
    conn.execute(
        sa.text(
            f"""UPDATE {S}.connection SET reached_at = described_at
                WHERE reached_at IS NULL AND described_at IS NOT NULL"""
        )
    )


def downgrade() -> None:
    pass
