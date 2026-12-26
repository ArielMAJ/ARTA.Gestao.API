"""What each person did, things that can come back, and the currency of the company"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TENANT_ROLE = "gestao_tenant"
MOMENT = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("people", sa.Column("login", sa.String(64), nullable=True))
    op.add_column(
        "companies",
        sa.Column("currency", sa.String(3), server_default="BRL", nullable=False),
    )
    for table in ("companies", "services", "expenses"):
        op.add_column(table, sa.Column("deleted_at", MOMENT, nullable=True))
    op.drop_constraint("companies_cnpj_key", "companies", type_="unique")
    op.create_index(
        "ix_companies_cnpj_in_use",
        "companies",
        ["cnpj"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("module", sa.String(12), nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("target", sa.String(200), nullable=False),
        sa.Column(
            "details",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column(
            "created_at", MOMENT, server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_events_company_id"), "events", ["company_id"])
    op.create_index("ix_events_company_created", "events", ["company_id", "created_at"])
    begin_with_what_exists()
    # Added and read, and never changed or deleted
    op.execute(f"GRANT SELECT, INSERT ON events TO {TENANT_ROLE}")
    op.execute("ALTER TABLE events ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY only_this_company ON events
        USING (company_id = NULLIF(current_setting('app.company_id', true), '')::uuid)
        WITH CHECK
        (company_id = NULLIF(current_setting('app.company_id', true), '')::uuid)""")


def begin_with_what_exists() -> None:
    """Who made what is already there, so that the history doesn't begin empty."""
    into = """INSERT INTO events (id, company_id, person_id, module, action, target_id,
        target, details, source, created_at) SELECT gen_random_uuid(), """
    op.execute(f"""{into} s.company_id, s.created_by, 'services', 'created',
        s.id::text, left(concat_ws(' · ', f.name, p.name), 200),
        jsonb_build_object('total', s.total::text, 'date', s.date::text),
        s.source, s.created_at
        FROM services s JOIN forms f ON f.id = s.form_id
        LEFT JOIN partners p ON p.id = s.partner_id""")
    op.execute(f"""{into} e.company_id, e.created_by, 'expenses', 'created',
        e.id::text, left(concat_ws(' · ', coalesce((SELECT c->>'label' FROM settings t,
            jsonb_array_elements(t.categories) c WHERE t.company_id = e.company_id
            AND c->>'key' = e.category), e.category), nullif(e.supplier, '')), 200),
        jsonb_build_object('total', e.amount::text, 'date', e.date::text),
        e.source, e.created_at FROM expenses e""")  # noqa: S608
    op.execute(f"""{into} c.id, c.created_by, 'settings', 'created', c.id::text,
        left(c.name, 200), '{{}}'::jsonb, 'manual', c.created_at FROM companies c""")
    op.execute(f"""{into} m.company_id, m.person_id, 'team', 'joined',
        m.person_id::text, left(p.name, 200), jsonb_build_object('role', m.role),
        'manual', m.created_at FROM memberships m JOIN people p ON p.id = m.person_id
        JOIN companies c ON c.id = m.company_id WHERE m.person_id <> c.created_by""")
    op.execute(f"""{into} i.company_id, i.invited_by, 'team', 'invited', i.id::text,
        left(i.email, 200), jsonb_build_object('role', i.role), 'manual', i.created_at
        FROM invitations i""")


def downgrade() -> None:
    op.drop_table("events")
    op.drop_index("ix_companies_cnpj_in_use", table_name="companies")
    op.create_unique_constraint("companies_cnpj_key", "companies", ["cnpj"])
    for table in ("expenses", "services", "companies"):
        op.drop_column(table, "deleted_at")
    op.drop_column("companies", "currency")
    op.drop_column("people", "login")
