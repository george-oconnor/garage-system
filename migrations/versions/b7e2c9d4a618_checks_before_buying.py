"""History Checks for a car you might buy

Revision ID: b7e2c9d4a618
Revises: a4d9e7c1b352
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = 'b7e2c9d4a618'
down_revision = 'a4d9e7c1b352'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('car') as batch:
        batch.add_column(sa.Column('watching', sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table('purchase') as batch:
        batch.add_column(sa.Column('registration', sa.String(length=20), nullable=True))
        batch.add_column(sa.Column('mileage', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('details', sa.Text(), nullable=True))
        batch.add_column(sa.Column('email', sa.String(length=120), nullable=True))
        batch.add_column(sa.Column('token', sa.String(length=64), nullable=True))
        batch.create_index('ix_purchase_email', ['email'])
        batch.create_unique_constraint('uq_purchase_token', ['token'])


def downgrade():
    with op.batch_alter_table('purchase') as batch:
        batch.drop_constraint('uq_purchase_token', type_='unique')
        batch.drop_index('ix_purchase_email')
        for name in ('token', 'email', 'details', 'mileage', 'registration'):
            batch.drop_column(name)
    with op.batch_alter_table('car') as batch:
        batch.drop_column('watching')
