"""Each project's own limits (Settings, Limits). Empty: the usual ones.

Revision ID: 058_limits
Revises: 057_bell_speed
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "058_limits"
down_revision = "057_bell_speed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    kind = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column("projects", sa.Column("limits", kind, nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("projects", "limits")
