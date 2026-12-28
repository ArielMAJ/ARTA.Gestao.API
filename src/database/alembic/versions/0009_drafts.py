"""What the AI prepares are drafts, and what nobody reads of them isn't kept"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

NAMES = (("captures", "drafts"), ("capture_reviews", "draft_reviews"))
INDEXES = (
    ("ix_captures_company_id", "ix_drafts_company_id"),
    ("ix_captures_created_at", "ix_drafts_created_at"),
    ("ix_capture_reviews_company_id", "ix_draft_reviews_company_id"),
)


def upgrade() -> None:
    op.drop_column("captures", "kind")
    op.drop_column("captures", "heard")
    for old, new in NAMES:
        op.rename_table(old, new)
    for old, new in INDEXES:
        op.execute(f"ALTER INDEX {old} RENAME TO {new}")


def downgrade() -> None:
    for old, new in INDEXES:
        op.execute(f"ALTER INDEX {new} RENAME TO {old}")
    for old, new in NAMES:
        op.rename_table(new, old)
    op.add_column(
        "captures", sa.Column("heard", sa.Text(), server_default="", nullable=False)
    )
    op.add_column(
        "captures",
        sa.Column("kind", sa.String(10), server_default="text", nullable=False),
    )
