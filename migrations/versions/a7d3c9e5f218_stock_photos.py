"""Stock photos: a link's end on the car, and the links issued

Revision ID: a7d3c9e5f218
Revises: d2b6e4a9c173
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'a7d3c9e5f218'
down_revision = 'd2b6e4a9c173'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('car') as batch:
        batch.add_column(sa.Column('image_until', sa.DateTime(), nullable=True))
    op.create_table(
        'stock_photo',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=200), nullable=False),
        sa.Column('url', sa.Text(), nullable=False),
        sa.Column('issued_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_stock_photo_key', 'stock_photo', ['key'])
    op.create_index('ix_stock_photo_issued_at', 'stock_photo', ['issued_at'])


def downgrade():
    op.drop_index('ix_stock_photo_issued_at', table_name='stock_photo')
    op.drop_index('ix_stock_photo_key', table_name='stock_photo')
    op.drop_table('stock_photo')
    with op.batch_alter_table('car') as batch:
        batch.drop_column('image_until')
