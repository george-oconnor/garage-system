"""A garage's paid membership

Revision ID: a4d9e7c1b352
Revises: f3c8d2a6b471
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'a4d9e7c1b352'
down_revision = 'f3c8d2a6b471'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('garage') as batch:
        batch.add_column(sa.Column('stripe_customer_id', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('stripe_subscription_id', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('stripe_live', sa.Boolean(), nullable=True))
        batch.add_column(sa.Column('sub_status', sa.String(length=20), nullable=True))
        batch.add_column(sa.Column('sub_interval', sa.String(length=5), nullable=True))
        batch.add_column(sa.Column('sub_renews_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('sub_ending', sa.Boolean(), nullable=True))
        batch.create_index('ix_garage_stripe_customer_id', ['stripe_customer_id'])
        batch.create_index('ix_garage_stripe_subscription_id', ['stripe_subscription_id'])


def downgrade():
    with op.batch_alter_table('garage') as batch:
        batch.drop_index('ix_garage_stripe_subscription_id')
        batch.drop_index('ix_garage_stripe_customer_id')
        for name in ('sub_ending', 'sub_renews_at', 'sub_interval', 'sub_status', 'stripe_live',
                     'stripe_subscription_id', 'stripe_customer_id'):
            batch.drop_column(name)
