"""rename legacy status 'done' -> 'ready'

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("UPDATE jobs SET status = 'ready' WHERE status = 'done'")


def downgrade():
    op.execute("UPDATE jobs SET status = 'done' WHERE status = 'ready'")
