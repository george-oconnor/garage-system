"""Which picture a stock photo is, and whether it was the wrong car

Revision ID: a7d4c1e9b360
Revises: e5b9c2f4a718
Create Date: 2026-12-25

"""
from alembic import op
import sqlalchemy as sa

revision = 'a7d4c1e9b360'
down_revision = 'e5b9c2f4a718'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stock_photo') as batch:
        batch.add_column(sa.Column('image_id', sa.String(length=80), nullable=True))
        batch.add_column(sa.Column('wrong', sa.Boolean(), nullable=False, server_default=sa.false()))
    # The links issued before this were all of one picture, the service's 2018-on Focus 'Trend',
    # which is a saloon of the shape before. Take it down and say which it was, so it is not bought again.
    op.execute(sa.text("UPDATE stock_photo SET image_id = '7957ae61-4658-55de-b6e7-2eba515ff7a6-2', wrong = 1, url = '' "
                       "WHERE image_id IS NULL AND url LIKE '%/image/classic/29379.%'"))


def downgrade():
    with op.batch_alter_table('stock_photo') as batch:
        batch.drop_column('wrong')
        batch.drop_column('image_id')
