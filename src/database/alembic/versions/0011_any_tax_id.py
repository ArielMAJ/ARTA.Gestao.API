"""The tax ID is of any country, optional, and more than one can have the same"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_companies_cnpj_in_use", table_name="companies")
    op.alter_column(
        "companies",
        "cnpj",
        new_column_name="tax_id",
        type_=sa.String(40),
        server_default="",
    )
    op.add_column(
        "companies",
        sa.Column("kind", sa.String(10), server_default="company", nullable=False),
    )


def downgrade() -> None:
    """What the old rule refuses, as it is empty, repeated or too long, gets a number of
    its own instead, so that going back is always possible."""
    op.drop_column("companies", "kind")
    op.execute("""UPDATE companies c SET tax_id = upper(left(md5(c.id::text), 14))
        WHERE c.tax_id = '' OR length(c.tax_id) > 14 OR (c.deleted_at IS NULL AND EXISTS
            (SELECT 1 FROM companies o WHERE o.tax_id = c.tax_id AND o.id < c.id
             AND o.deleted_at IS NULL))""")
    op.alter_column(
        "companies",
        "tax_id",
        new_column_name="cnpj",
        type_=sa.String(14),
        server_default=None,
    )
    op.create_index(
        "ix_companies_cnpj_in_use",
        "companies",
        ["cnpj"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
