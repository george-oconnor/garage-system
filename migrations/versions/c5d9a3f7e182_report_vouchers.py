"""Free reports given to people by an administrator

Revision ID: c5d9a3f7e182
Revises: b3e8f5a2c741
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'c5d9a3f7e182'
down_revision = 'b3e8f5a2c741'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'report_voucher',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('report_id', sa.Integer(), nullable=True),
        sa.Column('used_at', sa.DateTime(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['report_id'], ['car_report.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_report_voucher_user_id', 'report_voucher', ['user_id'])
    op.create_index('ix_report_voucher_report_id', 'report_voucher', ['report_id'])


def downgrade():
    op.drop_index('ix_report_voucher_report_id', table_name='report_voucher')
    op.drop_index('ix_report_voucher_user_id', table_name='report_voucher')
    op.drop_table('report_voucher')
