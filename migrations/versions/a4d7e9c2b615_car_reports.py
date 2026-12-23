"""Paid reports bought for a car

Revision ID: a4d7e9c2b615
Revises: f3c8b5d2a917
Create Date: 2026-12-23 19:00:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a4d7e9c2b615'
down_revision = 'f3c8b5d2a917'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'car_report',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('car_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('provider', sa.String(length=30), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('cost_cents', sa.Integer(), nullable=False),
        sa.Column('mileage', sa.Integer(), nullable=True),
        sa.Column('error', sa.String(length=300), nullable=True),
        sa.Column('raw_response', sa.Text(), nullable=True),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['car_id'], ['car.id'], name=op.f('fk_car_report_car_id_car')),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=op.f('fk_car_report_user_id_user'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_car_report')),
    )
    with op.batch_alter_table('car_report', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_car_report_car_id'), ['car_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_car_report_date_added'), ['date_added'], unique=False)


def downgrade():
    with op.batch_alter_table('car_report', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_car_report_date_added'))
        batch_op.drop_index(batch_op.f('ix_car_report_car_id'))
    op.drop_table('car_report')
