"""Card payments for reports

Revision ID: f3c8d2a6b471
Revises: e1b4f7a3c260
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'f3c8d2a6b471'
down_revision = 'e1b4f7a3c260'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'purchase',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('garage_id', sa.Integer(), nullable=True),
        sa.Column('car_id', sa.Integer(), nullable=True),
        sa.Column('report_id', sa.Integer(), nullable=True),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('amount_cents', sa.Integer(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False, server_default='eur'),
        sa.Column('status', sa.String(length=12), nullable=False, server_default='created'),
        sa.Column('live', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('stripe_session_id', sa.String(length=255), nullable=True),
        sa.Column('stripe_payment_intent', sa.String(length=255), nullable=True),
        sa.Column('error', sa.String(length=300), nullable=True),
        sa.Column('agreed_at', sa.DateTime(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.Column('done_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['car_id'], ['car.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['report_id'], ['car_report.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stripe_session_id'),
    )
    with op.batch_alter_table('purchase') as batch:
        batch.create_index('ix_purchase_user_id', ['user_id'])
        batch.create_index('ix_purchase_garage_id', ['garage_id'])
        batch.create_index('ix_purchase_report_id', ['report_id'])
        batch.create_index('ix_purchase_status', ['status'])
        batch.create_index('ix_purchase_stripe_payment_intent', ['stripe_payment_intent'])
        batch.create_index('ix_purchase_date_added', ['date_added'])


def downgrade():
    op.drop_table('purchase')
