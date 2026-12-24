"""Stripe's fee on each purchase, and the payments taken for memberships

Revision ID: b4e1f7a2c905
Revises: a7d3c9e5f218
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'b4e1f7a2c905'
down_revision = 'a7d3c9e5f218'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('purchase') as batch:
        batch.add_column(sa.Column('fee_cents', sa.Integer(), nullable=True))
    op.create_table(
        'membership_payment',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('garage_id', sa.Integer(), nullable=True),
        sa.Column('stripe_charge_id', sa.String(length=64), nullable=False),
        sa.Column('amount_cents', sa.Integer(), nullable=False),
        sa.Column('fee_cents', sa.Integer(), nullable=True),
        sa.Column('tier', sa.String(length=10), nullable=True),
        sa.Column('live', sa.Boolean(), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stripe_charge_id'),
    )
    op.create_index('ix_membership_payment_garage_id', 'membership_payment', ['garage_id'])
    op.create_index('ix_membership_payment_paid_at', 'membership_payment', ['paid_at'])


def downgrade():
    op.drop_index('ix_membership_payment_paid_at', table_name='membership_payment')
    op.drop_index('ix_membership_payment_garage_id', table_name='membership_payment')
    op.drop_table('membership_payment')
    with op.batch_alter_table('purchase') as batch:
        batch.drop_column('fee_cents')
