"""The Help Center stays quick with years of articles and reads. Also removes copies of help articles that
the bot had learned twice (published twice in a row): nothing pointed at them any more, so they
stayed after the article was changed or taken offline, and the bot kept using the old text.

Revision ID: 055_help_center_speed
Revises: 054_flow_history_speed
"""

import sqlalchemy as sa

from alembic import op

revision = "055_help_center_speed"
down_revision = "054_flow_history_speed"
branch_labels = None
depends_on = None

# A help article's copy: read, never fetched from a website (that leaves a content_hash).
LEFT_OVER = (
    "status = 'ready' AND content_hash IS NULL AND site_id IS NULL AND NOT whole_site "
    "AND source_url LIKE '%/help/%/articles/%' "
    "AND NOT EXISTS (SELECT 1 FROM help_articles a WHERE a.knowledge_doc_id = knowledge_docs.id)"
)


def upgrade() -> None:
    op.add_column(
        "projects", sa.Column("help_version", sa.Integer(), server_default="0", nullable=False)
    )
    op.create_index("idx_help_article_views_day", "help_article_views", ["project_id", "day"])
    op.execute(
        "UPDATE projects SET knowledge_version = knowledge_version + 1 "
        f"WHERE id IN (SELECT project_id FROM knowledge_docs WHERE {LEFT_OVER})"
    )
    op.execute(f"DELETE FROM knowledge_docs WHERE {LEFT_OVER}")


def downgrade() -> None:
    op.drop_column("projects", "help_version")
    op.drop_index("idx_help_article_views_day", table_name="help_article_views")
