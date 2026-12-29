"""Which cars stay open when a garage has more than its plan covers

Revision ID: a4d7e2c9b613
Revises: f3c8a5d17b42
Create Date: 2026-12-29

"""
from alembic import op
import sqlalchemy as sa

revision = 'a4d7e2c9b613'
down_revision = 'f3c8a5d17b42'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('car') as batch:
        batch.add_column(sa.Column('opened_at', sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table('car') as batch:
        batch.drop_column('opened_at')
