"""Email verification for accounts

Revision ID: b7e2f4a91c06
Revises: a4d19c7e52b3
Create Date: 2026-12-22 13:00:00

Accounts that exist already were created by hand, before sign-up was public,
so they count as verified. Emails are stored lower-case from now on.
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b7e2f4a91c06'
down_revision = 'a4d19c7e52b3'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('email_verified_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('verification_sent_at', sa.DateTime(), nullable=True))
    bind = op.get_bind()
    bind.execute(sa.text('UPDATE "user" SET email_verified_at = :now, email = lower(email)'),
                 {'now': datetime.utcnow()})


def downgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('verification_sent_at')
        batch_op.drop_column('email_verified_at')
