"""Phones signed in to the app

Revision ID: c8f2a6d1e340
Revises: b4e1f7a2c905
Create Date: 2026-12-25 00:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c8f2a6d1e340'
down_revision = 'b4e1f7a2c905'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'device',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('key_hash', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=100), server_default='', nullable=False),
        sa.Column('model', sa.String(length=50), nullable=True),
        sa.Column('app_version', sa.String(length=20), nullable=True),
        sa.Column('push_token', sa.String(length=200), nullable=True),
        sa.Column('push_sandbox', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.Column('last_seen', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('key_hash'),
    )
    op.create_index('ix_device_user_id', 'device', ['user_id'])
    op.create_index('ix_device_push_token', 'device', ['push_token'])


def downgrade():
    op.drop_index('ix_device_push_token', table_name='device')
    op.drop_index('ix_device_user_id', table_name='device')
    op.drop_table('device')
