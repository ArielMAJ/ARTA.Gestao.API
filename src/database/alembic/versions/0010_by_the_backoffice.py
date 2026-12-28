"""The backoffice changes the limits, and it isn't someone who uses the app"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("platform_limits", "changed_by", nullable=True)
    op.add_column("platform_limits", sa.Column("by", sa.String(60), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM platform_limits WHERE changed_by IS NULL")
    op.drop_column("platform_limits", "by")
    op.alter_column("platform_limits", "changed_by", nullable=False)
