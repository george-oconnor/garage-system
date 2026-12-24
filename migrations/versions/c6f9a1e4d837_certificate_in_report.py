"""Whether a test's uploaded report already holds its certificate

Revision ID: c6f9a1e4d837
Revises: b5e8f0d3c726
Create Date: 2026-12-24 01:00:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c6f9a1e4d837'
down_revision = 'b5e8f0d3c726'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.add_column(sa.Column('certificate_in_report', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.drop_column('certificate_in_report')
