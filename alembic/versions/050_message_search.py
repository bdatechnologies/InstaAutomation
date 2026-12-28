"""An index for searching words in messages: without it, a search reads every message there is.

With a million messages a rare word took 1.7 seconds, and with it a few milliseconds.

Revision ID: 050_message_search
Revises: 049_security
"""

from alembic import op

revision = "050_message_search"
down_revision = "049_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Search works without it, only slower: a database that doesn't have or allow the extension
    # must not keep the app from starting.
    op.execute(
        """
        DO $$
        BEGIN
            CREATE EXTENSION IF NOT EXISTS pg_trgm;
            CREATE INDEX IF NOT EXISTS idx_messages_text_trgm
                ON messages USING gin (text gin_trgm_ops);
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'No search index for messages: %', SQLERRM;
        END $$
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_messages_text_trgm")
