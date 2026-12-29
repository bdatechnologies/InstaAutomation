"""Where a project uses AI: the chatbot, the Inbox, and writing (Knowledge and Help Center).

All on, as before.

Revision ID: 051_ai_switches
Revises: 050_message_search
"""

import sqlalchemy as sa

from alembic import op

revision = "051_ai_switches"
down_revision = "050_message_search"
branch_labels = None
depends_on = None

COLUMNS = ("ai_chatbot", "ai_inbox", "ai_writing")


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column(
            "projects", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true())
        )


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column("projects", name)
