"""Remember the reports the provider has nothing for

Revision ID: b6e1f4a8d275
Revises: a4d7e2c9b613
Create Date: 2026-12-29

"""
from datetime import datetime, timedelta

from alembic import op
import sqlalchemy as sa

revision = 'b6e1f4a8d275'
down_revision = 'a4d7e2c9b613'
branch_labels = None
depends_on = None


def upgrade():
    table = op.create_table(
        'no_record',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('garage_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('asked_by', sa.String(length=40), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id'], name='fk_no_record_garage', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('garage_id', 'kind', 'asked_by', name='uq_no_record_once'),
    )
    with op.batch_alter_table('purchase') as batch:
        batch.add_column(sa.Column('none_held', sa.Boolean(), nullable=False, server_default=sa.false()))

    # The last month's plain "nothing on record" answers for a Dealer Service
    # History count too, so those aren't sold again. Only this report: it is
    # always asked for by VIN and has no second supplier, so the row says
    # enough. An older one may have been asked with a VIN since corrected.
    rows = op.get_bind().execute(sa.text(
        "SELECT DISTINCT car.garage_id, car.vin FROM car_report JOIN car ON car.id = car_report.car_id "
        "WHERE car_report.kind = 'dealer_history' AND car_report.status = 'failed' AND car_report.date_added >= :since "
        "AND (car_report.error = 'The provider has nothing on record for this car' "
        "     OR lower(car_report.error) LIKE '%not found%' OR lower(car_report.error) LIKE '%no data%') "
        "AND car.garage_id IS NOT NULL AND car.vin IS NOT NULL AND car.vin != '' "
        "AND NOT EXISTS (SELECT 1 FROM car_report later WHERE later.car_id = car.id AND later.kind = 'dealer_history' "
        "                AND later.status IN ('ready', 'pending'))"),
        {'since': datetime.utcnow() - timedelta(days=30)}).fetchall()
    found = {(garage_id, vin.upper().replace('-', '').replace(' ', '')[:40]) for garage_id, vin in rows}
    if found:
        op.bulk_insert(table, [{'garage_id': g, 'kind': 'dealer_history', 'asked_by': v, 'date_added': datetime.utcnow()}
                               for g, v in sorted(found) if v])


def downgrade():
    with op.batch_alter_table('purchase') as batch:
        batch.drop_column('none_held')
    op.drop_table('no_record')
