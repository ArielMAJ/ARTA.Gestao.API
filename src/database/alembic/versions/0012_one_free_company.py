"""One free company for each person, and the others begin with a plan"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """The companies that exist stay as they are."""
    op.add_column(
        "companies",
        sa.Column("needs_plan", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(
        "people",
        sa.Column(
            "erased_kinds",
            postgresql.JSONB(),
            server_default="[]",
            nullable=False,
        ),
    )
    op.add_column(
        "company_plans",
        sa.Column("is_paid", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("company_plans", sa.Column("began_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("company_plans", "began_at")
    op.drop_column("company_plans", "is_paid")
    op.drop_column("people", "erased_kinds")
    op.drop_column("companies", "needs_plan")
