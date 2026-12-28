"""Kilometres or miles, and L/100 km or mpg, for each person

Revision ID: f3c8a5d17b42
Revises: e7a1c9d3b526
Create Date: 2026-12-28

"""
from alembic import op
import sqlalchemy as sa

revision = 'f3c8a5d17b42'
down_revision = 'e7a1c9d3b526'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user') as batch:
        batch.add_column(sa.Column('distance_unit', sa.String(length=5), nullable=False, server_default='km'))
        batch.add_column(sa.Column('economy_unit', sa.String(length=5), nullable=False, server_default='l100'))


def downgrade():
    with op.batch_alter_table('user') as batch:
        batch.drop_column('economy_unit')
        batch.drop_column('distance_unit')
