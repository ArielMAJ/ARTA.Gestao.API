"""What was said in an audio, to compare with what was understood"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "captures", sa.Column("heard", sa.Text(), server_default="", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("captures", "heard")
