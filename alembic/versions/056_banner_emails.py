"""Each email once per banner, found right away however many there are.

Revision ID: 056_banner_emails
Revises: 055_help_center_speed
"""

from alembic import op

revision = "056_banner_emails"
down_revision = "055_help_center_speed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The same email sent twice at the same moment could be saved twice: the first one stays.
    op.execute(
        "DELETE FROM banner_signups WHERE id IN (SELECT id FROM (SELECT id, row_number() OVER "
        "(PARTITION BY banner_id, email ORDER BY id) AS n FROM banner_signups) x WHERE n > 1)"
    )
    op.create_index(
        "uq_banner_signups_email", "banner_signups", ["banner_id", "email"], unique=True
    )
    op.create_index("idx_banner_signups_newest", "banner_signups", ["banner_id", "id"])
    op.drop_index("idx_banner_signups_banner", table_name="banner_signups")


def downgrade() -> None:
    op.create_index("idx_banner_signups_banner", "banner_signups", ["banner_id"])
    op.drop_index("idx_banner_signups_newest", table_name="banner_signups")
    op.drop_index("uq_banner_signups_email", table_name="banner_signups")
