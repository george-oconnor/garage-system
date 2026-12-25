"""Sales made in the phone app, and Apple's purchase tokens

Revision ID: d1a7e3b9c452
Revises: c8f2a6d1e340
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'd1a7e3b9c452'
down_revision = 'c8f2a6d1e340'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'apple_token',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('external_purchase_id', sa.String(length=80), nullable=False),
        sa.Column('token_type', sa.String(length=20), nullable=True),
        sa.Column('sandbox', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('external_purchase_id'),
    )
    op.create_index('ix_apple_token_user_id', 'apple_token', ['user_id'])
    with op.batch_alter_table('purchase') as batch:
        batch.add_column(sa.Column('channel', sa.String(length=10), nullable=True))
        batch.add_column(sa.Column('apple_token_id', sa.Integer(), nullable=True))
        batch.create_index('ix_purchase_channel', ['channel'])
    with op.batch_alter_table('membership_payment') as batch:
        batch.add_column(sa.Column('channel', sa.String(length=10), nullable=True))
        batch.add_column(sa.Column('apple_token_id', sa.Integer(), nullable=True))
        batch.create_index('ix_membership_payment_channel', ['channel'])
    with op.batch_alter_table('garage') as batch:
        batch.add_column(sa.Column('sub_channel', sa.String(length=10), nullable=True))
        batch.add_column(sa.Column('sub_apple_token_id', sa.Integer(), nullable=True))
    with op.batch_alter_table('device') as batch:
        batch.add_column(sa.Column('web_nonce', sa.String(length=32), nullable=True))


def downgrade():
    with op.batch_alter_table('device') as batch:
        batch.drop_column('web_nonce')
    with op.batch_alter_table('garage') as batch:
        batch.drop_column('sub_apple_token_id')
        batch.drop_column('sub_channel')
    with op.batch_alter_table('membership_payment') as batch:
        batch.drop_index('ix_membership_payment_channel')
        batch.drop_column('apple_token_id')
        batch.drop_column('channel')
    with op.batch_alter_table('purchase') as batch:
        batch.drop_index('ix_purchase_channel')
        batch.drop_column('apple_token_id')
        batch.drop_column('channel')
    op.drop_index('ix_apple_token_user_id', table_name='apple_token')
    op.drop_table('apple_token')
