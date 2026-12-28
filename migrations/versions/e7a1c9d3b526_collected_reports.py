"""Reports finished in the background, and who is still to be told

Revision ID: e7a1c9d3b526
Revises: d2f6b8c4a915
Create Date: 2026-12-28

"""
from alembic import op
import sqlalchemy as sa

revision = 'e7a1c9d3b526'
down_revision = 'd2f6b8c4a915'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('car_report') as batch:
        batch.add_column(sa.Column('asked_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('tell', sa.String(length=10), nullable=True))
        batch.create_index(batch.f('ix_car_report_tell'), ['tell'], unique=False)


def downgrade():
    with op.batch_alter_table('car_report') as batch:
        batch.drop_index(batch.f('ix_car_report_tell'))
        batch.drop_column('tell')
        batch.drop_column('asked_at')
