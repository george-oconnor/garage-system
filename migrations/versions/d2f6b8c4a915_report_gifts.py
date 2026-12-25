"""Free reports set aside for people who haven't signed up yet

Revision ID: d2f6b8c4a915
Revises: c5d9a3f7e182
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'd2f6b8c4a915'
down_revision = 'c5d9a3f7e182'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'report_gift',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=120), nullable=False),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email', 'kind', name='uq_report_gift_once'),
    )


def downgrade():
    op.drop_table('report_gift')
