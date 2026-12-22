"""Record paid registration lookups

Revision ID: c3a8d5e17f42
Revises: b7e2f4a91c06
Create Date: 2026-12-22 14:00:00

One row per call to the lookup provider: counted towards each account's
monthly allowance, and reused to answer the same registration again.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3a8d5e17f42'
down_revision = 'b7e2f4a91c06'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'vehicle_lookup',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('garage_id', sa.Integer(), nullable=True),
        sa.Column('registration', sa.String(length=20), nullable=False),
        sa.Column('provider', sa.String(length=30), nullable=False),
        sa.Column('success', sa.Boolean(), nullable=False),
        sa.Column('charged', sa.Boolean(), nullable=False),
        sa.Column('data_json', sa.Text(), nullable=True),
        sa.Column('raw_response', sa.Text(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id'], name=op.f('fk_vehicle_lookup_garage_id_garage'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=op.f('fk_vehicle_lookup_user_id_user'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_vehicle_lookup')),
    )
    with op.batch_alter_table('vehicle_lookup', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_vehicle_lookup_registration'), ['registration'], unique=False)
        batch_op.create_index('ix_vehicle_lookup_user_id_date_added', ['user_id', 'date_added'], unique=False)


def downgrade():
    with op.batch_alter_table('vehicle_lookup', schema=None) as batch_op:
        batch_op.drop_index('ix_vehicle_lookup_user_id_date_added')
        batch_op.drop_index(batch_op.f('ix_vehicle_lookup_registration'))
    op.drop_table('vehicle_lookup')
