"""order management fields, durable task queue, settings

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    with op.batch_alter_table("jobs") as b:
        for name, typ in [("customer_name", sa.String(200)), ("customer_email", sa.String(200)),
                          ("channel", sa.String(40)), ("external_id", sa.String(100)),
                          ("chosen_design", sa.String(300))]:
            b.add_column(sa.Column(name, typ, nullable=False, server_default=""))
        b.add_column(sa.Column("notes", sa.Text, nullable=False, server_default=""))
        b.add_column(sa.Column("price", sa.Float, nullable=True))
        b.add_column(sa.Column("providers", sa.JSON, nullable=False, server_default=sa.text("'{}'")))
        b.add_column(sa.Column("costs", sa.JSON, nullable=False, server_default=sa.text("'[]'")))
        b.add_column(sa.Column("designs", sa.JSON, nullable=False, server_default=sa.text("'[]'")))
    op.create_index("ix_jobs_created_at", "jobs", ["created_at"])
    op.create_index("ix_jobs_status", "jobs", ["status"])
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.String(64), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("params", sa.JSON, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("stage", sa.Integer, nullable=False),
        sa.Column("note", sa.Text, nullable=False),
        sa.Column("progress", sa.JSON, nullable=False),
        sa.Column("checkpoint", sa.JSON, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "settings",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", sa.JSON, nullable=False),
    )


def downgrade():
    op.drop_table("settings")
    op.drop_table("tasks")
    op.drop_index("ix_jobs_status", "jobs")
    op.drop_index("ix_jobs_created_at", "jobs")
    with op.batch_alter_table("jobs") as b:
        for c in ["customer_name", "customer_email", "channel", "external_id", "chosen_design", "notes",
                  "price", "providers", "costs", "designs"]:
            b.drop_column(c)
