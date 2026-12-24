"""Lookups made from the home page by visitors without an account

Revision ID: d7a2c9e4b158
Revises: c6f9a1e4d837
Create Date: 2026-12-24 16:00:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd7a2c9e4b158'
down_revision = 'c6f9a1e4d837'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('vehicle_lookup', schema=None) as batch_op:
        batch_op.add_column(sa.Column('visitor_key', sa.String(length=32), nullable=True))
        batch_op.create_index('ix_vehicle_lookup_visitor_key', ['visitor_key'], unique=False)


def downgrade():
    with op.batch_alter_table('vehicle_lookup', schema=None) as batch_op:
        batch_op.drop_index('ix_vehicle_lookup_visitor_key')
        batch_op.drop_column('visitor_key')
