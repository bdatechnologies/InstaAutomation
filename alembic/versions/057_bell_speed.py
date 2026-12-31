"""The bell stays quick with thousands of entries, and with a big team.

Revision ID: 057_bell_speed
Revises: 056_banner_emails
"""

from alembic import op

revision = "057_bell_speed"
down_revision = "056_banner_emails"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_notifications_newest", "notifications", ["username", "created_at_ms"])
    op.create_index("idx_notifications_chat", "notifications", ["project_id", "subscriber_id"])


def downgrade() -> None:
    op.drop_index("idx_notifications_chat", table_name="notifications")
    op.drop_index("idx_notifications_newest", table_name="notifications")
