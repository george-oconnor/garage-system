"""A switch for each kind of notification and email

Revision ID: c9f2a7b3e481
Revises: b6e1f4a8d275
Create Date: 2026-12-29

"""
from alembic import op
import sqlalchemy as sa

revision = 'c9f2a7b3e481'
down_revision = 'b6e1f4a8d275'
branch_labels = None
depends_on = None

NEW = ('reminder_push', 'report_push', 'gift_push', 'report_emails')


def upgrade():
    with op.batch_alter_table('user') as batch:
        for name in NEW:
            batch.add_column(sa.Column(name, sa.Boolean(), nullable=False, server_default='1'))


def downgrade():
    with op.batch_alter_table('user') as batch:
        for name in reversed(NEW):
            batch.drop_column(name)
