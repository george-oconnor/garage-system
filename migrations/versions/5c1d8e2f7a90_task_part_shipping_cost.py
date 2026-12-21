"""Shipping cost on whiteboard job parts

Revision ID: 5c1d8e2f7a90
Revises: 3b6f2c9d41e7
Create Date: 2026-12-21 15:00:00

Carried over to the line item's shipping cost when the job is logged as a
service event.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '5c1d8e2f7a90'
down_revision = '3b6f2c9d41e7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('task_part', schema=None) as batch_op:
        batch_op.add_column(sa.Column('shipping_cost', sa.Float(), nullable=True))


def downgrade():
    with op.batch_alter_table('task_part', schema=None) as batch_op:
        batch_op.drop_column('shipping_cost')
