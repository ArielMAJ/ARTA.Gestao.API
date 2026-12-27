"""What the plan of each company allows, and events that end with it

Nothing runs by itself: each event that is written takes some of the old ones away, of any
company. Who writes them still can't delete any, as only the function can.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

MOMENT = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "company_plans",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("plan", sa.String(40), nullable=False),
        sa.Column("limits", postgresql.JSONB(), nullable=False),
        sa.Column("history_days", sa.Integer(), nullable=True),
        sa.Column("before_days", sa.Integer(), nullable=True),
        sa.Column("lowered_at", MOMENT, nullable=True),
        sa.Column("checked_at", MOMENT, nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("company_id"),
    )
    op.execute("""
        CREATE FUNCTION forget_old_events() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
        BEGIN
            DELETE FROM events WHERE id IN (
                SELECT gone.id FROM (
                    -- Some of them each time, so that writing stays fast with many
                    SELECT company_id, CASE
                        WHEN lowered_at > now() - interval '14 days'
                        THEN before_days ELSE history_days END AS days
                    FROM company_plans WHERE history_days IS NOT NULL
                    ORDER BY random() LIMIT 20
                ) plan
                CROSS JOIN LATERAL (
                    SELECT id FROM events
                    WHERE company_id = plan.company_id
                    AND created_at < now() - make_interval(days => plan.days)
                    ORDER BY created_at LIMIT 50 FOR UPDATE SKIP LOCKED
                ) gone
                LIMIT 50
            );
            RETURN NULL;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION forget_old_events() FROM PUBLIC")
    op.execute("""CREATE TRIGGER forget_old_events AFTER INSERT ON events
        FOR EACH STATEMENT EXECUTE FUNCTION forget_old_events()""")


def downgrade() -> None:
    op.execute("DROP TRIGGER forget_old_events ON events")
    op.execute("DROP FUNCTION forget_old_events()")
    op.drop_table("company_plans")
