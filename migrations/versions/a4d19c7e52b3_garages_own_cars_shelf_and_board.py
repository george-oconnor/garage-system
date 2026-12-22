"""Garages own cars, the shelf and the whiteboard

Revision ID: a4d19c7e52b3
Revises: 5c1d8e2f7a90
Create Date: 2026-12-22 12:00:00

First step of opening the app to the public: data belongs to a garage, and
users reach it through their membership. Everything that exists already goes
into one garage, with every existing user a member of it and the first user
its owner and the site administrator.

A registration becomes unique per garage rather than site-wide.
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a4d19c7e52b3'
down_revision = '5c1d8e2f7a90'
branch_labels = None
depends_on = None

OWNED_TABLES = ('car', 'stock_item', 'task')


def upgrade():
    garage = op.create_table(
        'garage',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_garage')),
    )
    member = op.create_table(
        'garage_member',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('garage_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.String(length=20), server_default='member', nullable=False),
        sa.Column('date_added', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['garage_id'], ['garage.id'], name=op.f('fk_garage_member_garage_id_garage')),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=op.f('fk_garage_member_user_id_user')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_garage_member')),
        sa.UniqueConstraint('garage_id', 'user_id', name=op.f('uq_garage_member_garage_id')),
    )
    with op.batch_alter_table('garage_member', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_garage_member_user_id'), ['user_id'], unique=False)

    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('is_admin', sa.Boolean(), server_default='0', nullable=False))

    for table in OWNED_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column('garage_id', sa.Integer(), nullable=True))

    # Move everything that exists into one garage.
    bind = op.get_bind()
    users = bind.execute(sa.text('SELECT id, username FROM "user" ORDER BY id')).fetchall()
    has_data = any(
        bind.execute(sa.text(f'SELECT 1 FROM {table} LIMIT 1')).first() for table in OWNED_TABLES
    )
    if users or has_data:
        now = datetime.utcnow()
        name = f"{users[0].username}'s garage" if users else 'Garage'
        garage_id = bind.execute(
            garage.insert().values(name=name, date_added=now)
        ).inserted_primary_key[0]
        for i, user in enumerate(users):
            bind.execute(member.insert().values(
                garage_id=garage_id, user_id=user.id,
                role='owner' if i == 0 else 'member', date_added=now,
            ))
        if users:
            bind.execute(sa.text('UPDATE "user" SET is_admin = 1 WHERE id = :id'), {'id': users[0].id})
        for table in OWNED_TABLES:
            bind.execute(sa.text(f'UPDATE {table} SET garage_id = :g'), {'g': garage_id})

    for table in OWNED_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column('garage_id', existing_type=sa.Integer(), nullable=False)
            batch_op.create_index(batch_op.f(f'ix_{table}_garage_id'), ['garage_id'], unique=False)
            batch_op.create_foreign_key(batch_op.f(f'fk_{table}_garage_id_garage'), 'garage', ['garage_id'], ['id'])
            if table == 'car':
                batch_op.drop_constraint('uq_car_registration', type_='unique')
                batch_op.create_unique_constraint(
                    batch_op.f('uq_car_garage_id'), ['garage_id', 'registration'])


def downgrade():
    # Only safe while there is a single garage: registrations go back to
    # being unique site-wide, and ownership is dropped.
    for table in OWNED_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            if table == 'car':
                batch_op.drop_constraint(batch_op.f('uq_car_garage_id'), type_='unique')
                batch_op.create_unique_constraint('uq_car_registration', ['registration'])
            batch_op.drop_constraint(batch_op.f(f'fk_{table}_garage_id_garage'), type_='foreignkey')
            batch_op.drop_index(batch_op.f(f'ix_{table}_garage_id'))
            batch_op.drop_column('garage_id')

    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('is_admin')

    with op.batch_alter_table('garage_member', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_garage_member_user_id'))
    op.drop_table('garage_member')
    op.drop_table('garage')
