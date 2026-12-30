"""Automation history stays quick with years of runs: find the newest ones without reading all.

Revision ID: 054_flow_history_speed
Revises: 053_chat_theme_per_project
"""

import sqlalchemy as sa

from alembic import op

revision = "054_flow_history_speed"
down_revision = "053_chat_theme_per_project"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_flow_logs_newest", "flow_logs", ["flow_id", "id"])
    op.create_index(
        "idx_flow_logs_problems",
        "flow_logs",
        ["flow_id", "id"],
        postgresql_where=sa.text("status IN ('error', 'stop')"),
    )
    op.create_index("idx_flow_runs_person", "flow_runs", ["flow_id", "subscriber_id"])


def downgrade() -> None:
    op.drop_index("idx_flow_runs_person", table_name="flow_runs")
    op.drop_index("idx_flow_logs_problems", table_name="flow_logs")
    op.drop_index("idx_flow_logs_newest", table_name="flow_logs")
