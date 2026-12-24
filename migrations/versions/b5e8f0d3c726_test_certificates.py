"""Test certificates and the readings taken off them

Revision ID: b5e8f0d3c726
Revises: a4d7e9c2b615
Create Date: 2026-12-24 00:30:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b5e8f0d3c726'
down_revision = 'a4d7e9c2b615'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.add_column(sa.Column('certificate_filename', sa.String(length=200), nullable=True))

    with op.batch_alter_table('mileage_log', schema=None) as batch_op:
        batch_op.add_column(sa.Column('certificate_event_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(batch_op.f('fk_mileage_log_certificate_event_id_service_event'),
                                    'service_event', ['certificate_event_id'], ['id'], ondelete='SET NULL')


def downgrade():
    with op.batch_alter_table('mileage_log', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_mileage_log_certificate_event_id_service_event'), type_='foreignkey')
        batch_op.drop_column('certificate_event_id')

    with op.batch_alter_table('service_event', schema=None) as batch_op:
        batch_op.drop_column('certificate_filename')
