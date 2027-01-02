"""Unread news in the bell about chats that were read, or are gone, counts as read.

It made the red number on Inbox say 3 while no chat in the list was unread. Nothing is deleted.

Revision ID: 059_bell_matches_inbox
Revises: 058_limits
"""

from alembic import op

revision = "059_bell_matches_inbox"
down_revision = "058_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE notifications SET is_read = true
        WHERE kind = 'message' AND NOT is_read AND (
            NOT EXISTS (
                SELECT 1 FROM leads l WHERE l.project_id = notifications.project_id
                AND l.subscriber_id = notifications.subscriber_id
            ) OR EXISTS (
                SELECT 1 FROM inbox_reads r WHERE r.project_id = notifications.project_id
                AND r.subscriber_id = notifications.subscriber_id
                AND r.username = notifications.username
                AND r.read_at_ms >= notifications.created_at_ms
            )
        )
    """)


def downgrade() -> None:
    """Nothing to put back."""
