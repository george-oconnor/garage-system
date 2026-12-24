"""Sharing a garage: invitations, and the garage a person is working in

Revision ID: d2b6e4a9c173
Revises: c5a1f8e3d927
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'd2b6e4a9c173'
down_revision = 'c5a1f8e3d927'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'garage_invite',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('garage_id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=120), nullable=False),
        sa.Column('token', sa.String(length=64), nullable=False),
        sa.Column('invited_by', sa.Integer(), nullable=True),
        sa.Column('accepted_at', sa.DateTime(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id']),
        sa.ForeignKeyConstraint(['invited_by'], ['user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token'),
    )
    with op.batch_alter_table('garage_invite') as batch:
        batch.create_index('ix_garage_invite_garage_id', ['garage_id'])
    with op.batch_alter_table('user') as batch:
        batch.add_column(sa.Column('current_garage_id', sa.Integer(), nullable=True))


def downgrade():
    with op.batch_alter_table('user') as batch:
        batch.drop_column('current_garage_id')
    op.drop_table('garage_invite')
