"""The bot always answers from the Knowledge: "Bot replies to customers" is gone.

A project that had it off gets AI off in the chatbot instead, so its bot answers only in the
saved words. The old `ai_enabled` column stays, unused, so the previous version can still run.

Revision ID: 052_bot_always_answers
Revises: 051_ai_switches
"""

from alembic import op

revision = "052_bot_always_answers"
down_revision = "051_ai_switches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE projects SET ai_chatbot = false WHERE NOT ai_enabled")


def downgrade() -> None:
    pass
