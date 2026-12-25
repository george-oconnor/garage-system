"""People saying a stock photo is the wrong car

Revision ID: b3e8f5a2c741
Revises: a7d4c1e9b360
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'b3e8f5a2c741'
down_revision = 'a7d4c1e9b360'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'stock_photo_report',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('stock_photo_id', sa.Integer(), nullable=False),
        sa.Column('who', sa.String(length=40), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['stock_photo_id'], ['stock_photo.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stock_photo_id', 'who', name='uq_stock_photo_report_once'),
    )
    op.create_index('ix_stock_photo_report_stock_photo_id', 'stock_photo_report', ['stock_photo_id'])


def downgrade():
    op.drop_index('ix_stock_photo_report_stock_photo_id', table_name='stock_photo_report')
    op.drop_table('stock_photo_report')
