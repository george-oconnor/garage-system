"""Reminder emails: a switch per account and a record of what was sent

Revision ID: e2b7a4c91d36
Revises: d9f1b6c3e845
Create Date: 2026-12-23 14:00:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e2b7a4c91d36'
down_revision = 'd9f1b6c3e845'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('reminder_emails', sa.Boolean(), server_default='1', nullable=False))

    op.create_table(
        'reminder_sent',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('source_key', sa.String(length=120), nullable=False),
        sa.Column('stage', sa.String(length=10), nullable=False),
        sa.Column('sent_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=op.f('fk_reminder_sent_user_id_user')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_reminder_sent')),
        sa.UniqueConstraint('user_id', 'source_key', 'stage', name=op.f('uq_reminder_sent_user_id')),
    )
    with op.batch_alter_table('reminder_sent', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_reminder_sent_user_id'), ['user_id'], unique=False)


def downgrade():
    with op.batch_alter_table('reminder_sent', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_reminder_sent_user_id'))
    op.drop_table('reminder_sent')
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('reminder_emails')
