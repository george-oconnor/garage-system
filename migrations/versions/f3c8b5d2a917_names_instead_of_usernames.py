"""Names instead of usernames: people log in with their email

Revision ID: f3c8b5d2a917
Revises: e2b7a4c91d36
Create Date: 2026-12-23 15:30:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f3c8b5d2a917'
down_revision = 'e2b7a4c91d36'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('first_name', sa.String(length=60), server_default='', nullable=False))
        batch_op.add_column(sa.Column('last_name', sa.String(length=60), server_default='', nullable=False))

    # A username that wasn't just the email address is the nearest thing to a
    # name these accounts have. Anyone can correct it on their Account page.
    op.execute("UPDATE user SET first_name = substr(username, 1, 60) WHERE instr(username, '@') = 0")

    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_constraint('uq_user_username', type_='unique')
        batch_op.drop_column('username')


def downgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('username', sa.String(length=50), nullable=True))
    # Usernames must be unique and present; the email address is both.
    op.execute('UPDATE user SET username = substr(email, 1, 50)')
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.alter_column('username', existing_type=sa.String(length=50), nullable=False)
        batch_op.create_unique_constraint('uq_user_username', ['username'])
        batch_op.drop_column('last_name')
        batch_op.drop_column('first_name')
