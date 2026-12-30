"""Inbox chat themes belong to one project: a theme picked in one showed in all of them.

Everyone keeps the look they have now: it is copied to every project there is, and from then on
changing it in one leaves the others alone. A project made later starts with the default look.

Revision ID: 053_chat_theme_per_project
Revises: 052_bot_always_answers
"""

from alembic import op

revision = "053_chat_theme_per_project"
down_revision = "052_bot_always_answers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 'chat_theme:uid:7' -> 'chat_theme_in:3:uid:7' for project 3, and so on.
    op.execute(
        "INSERT INTO settings (key, value) "
        "SELECT 'chat_theme_in:' || p.id || ':' || substr(s.key, 12), s.value "
        "FROM settings s CROSS JOIN projects p WHERE substr(s.key, 1, 11) = 'chat_theme:'"
    )
    op.execute("DELETE FROM settings WHERE substr(key, 1, 11) = 'chat_theme:'")


def downgrade() -> None:
    op.execute(
        "INSERT INTO settings (key, value) "
        "SELECT 'chat_theme:' || substr(s.key, length('chat_theme_in:' || p.id || ':') + 1), "
        "s.value FROM settings s JOIN projects p "
        "ON substr(s.key, 1, length('chat_theme_in:' || p.id || ':')) "
        "= 'chat_theme_in:' || p.id || ':' "
        "WHERE p.id = (SELECT min(id) FROM projects)"
    )
    op.execute("DELETE FROM settings WHERE substr(key, 1, 14) = 'chat_theme_in:'")
