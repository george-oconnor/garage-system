"""What Apple is told of the sales made in the app

Revision ID: e5b9c2f4a718
Revises: d1a7e3b9c452
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'e5b9c2f4a718'
down_revision = 'd1a7e3b9c452'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'apple_line',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('line_item_id', sa.String(length=36), nullable=False),
        sa.Column('apple_token_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('purchase_id', sa.Integer(), nullable=True),
        sa.Column('membership_payment_id', sa.Integer(), nullable=True),
        sa.Column('amount_cents', sa.Integer(), nullable=False),
        sa.Column('happened_at', sa.DateTime(), nullable=False),
        sa.Column('reported_at', sa.DateTime(), nullable=True),
        sa.Column('request_identifier', sa.String(length=36), nullable=True),
        sa.Column('error', sa.String(length=500), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['apple_token_id'], ['apple_token.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('line_item_id'),
    )
    op.create_index('ix_apple_line_apple_token_id', 'apple_line', ['apple_token_id'])
    op.create_index('ix_apple_line_purchase_id', 'apple_line', ['purchase_id'])
    op.create_index('ix_apple_line_membership_payment_id', 'apple_line', ['membership_payment_id'])
    with op.batch_alter_table('apple_token') as batch:
        batch.add_column(sa.Column('reported_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('request_identifier', sa.String(length=36), nullable=True))
        batch.add_column(sa.Column('error', sa.String(length=500), nullable=True))
    with op.batch_alter_table('membership_payment') as batch:
        batch.add_column(sa.Column('subscription_id', sa.String(length=64), nullable=True))


def downgrade():
    with op.batch_alter_table('membership_payment') as batch:
        batch.drop_column('subscription_id')
    with op.batch_alter_table('apple_token') as batch:
        batch.drop_column('error')
        batch.drop_column('request_identifier')
        batch.drop_column('reported_at')
    op.drop_index('ix_apple_line_membership_payment_id', table_name='apple_line')
    op.drop_index('ix_apple_line_purchase_id', table_name='apple_line')
    op.drop_index('ix_apple_line_apple_token_id', table_name='apple_line')
    op.drop_table('apple_line')
