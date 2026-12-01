"""Record whether motor tax was paid at the personal or commercial rate

Revision ID: 5c1e8a7f2d90
Revises: 3b6f2c9d41e7
Create Date: 2026-11-30 21:00:00

Tax events now carry a tax class ('Personal' or 'Commercial'). A car whose
latest motor tax is commercial takes the CVRT instead of the NCT.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '5c1e8a7f2d90'
down_revision = '3b6f2c9d41e7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.add_column(sa.Column('tax_class', sa.String(length=20), nullable=True))


def downgrade():
    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.drop_column('tax_class')
