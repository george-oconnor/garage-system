"""A tier on each garage, and a count of each account's plate lookups

Revision ID: e1b4f7a3c260
Revises: d7a2c9e4b158
Create Date: 2026-12-24 17:00:00
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e1b4f7a3c260'
down_revision = 'd7a2c9e4b158'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('garage', schema=None) as batch_op:
        batch_op.add_column(sa.Column('tier', sa.String(length=10), nullable=False, server_default='free'))
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lookups_made', sa.Integer(), nullable=False, server_default='0'))
    # The lookups each account has on record so far count towards its total.
    op.execute('UPDATE "user" SET lookups_made = (SELECT COUNT(*) FROM vehicle_lookup '
               'WHERE vehicle_lookup.user_id = "user".id AND vehicle_lookup.charged)')
    # Administrators are never limited; show their garages on the top tier.
    op.execute("UPDATE garage SET tier = 'many' WHERE id IN (SELECT garage_member.garage_id FROM garage_member "
               'JOIN "user" ON "user".id = garage_member.user_id WHERE "user".is_admin)')


def downgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('lookups_made')
    with op.batch_alter_table('garage', schema=None) as batch_op:
        batch_op.drop_column('tier')
