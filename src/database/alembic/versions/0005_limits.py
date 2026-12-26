"""What can be sent to the AI, chosen by who takes care of the platform"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Without permissions for the role of the companies
    op.create_table(
        "platform_limits",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column(
            "changed_by", sa.Integer(), sa.ForeignKey("people.id"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("platform_limits")
