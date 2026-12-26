"""Where each conversation began"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, length in (("about", 60), ("about_name", 120)):
        op.add_column(
            "chats",
            sa.Column(name, sa.String(length), server_default="", nullable=False),
        )


def downgrade() -> None:
    op.drop_column("chats", "about_name")
    op.drop_column("chats", "about")
