"""What each plan has had fetched for its cars

Revision ID: c5a1f8e3d927
Revises: b7e2c9d4a618
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'c5a1f8e3d927'
down_revision = 'b7e2c9d4a618'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'plan_fetch',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('garage_id', sa.Integer(), nullable=False),
        sa.Column('registration', sa.String(length=20), nullable=False),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('cost_cents', sa.Integer(), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('plan_fetch') as batch:
        batch.create_index('ix_plan_fetch_garage_id', ['garage_id'])
        batch.create_index('ix_plan_fetch_date_added', ['date_added'])


def downgrade():
    op.drop_table('plan_fetch')
