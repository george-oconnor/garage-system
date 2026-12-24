"""Keeping each garage's data to itself.

Cars, shelf items and whiteboard cards carry a garage_id; everything else is
owned through one of those (an event through its car, a part through its
card). Routes must never use Model.query or db.session.get directly for these
models: use the helpers here, which only ever return rows belonging to the
logged-in user's garage. Another garage's row is reported as 404, the same as
one that doesn't exist.

tests/test_tenancy.py checks every route against another garage's data.
"""
from flask import abort, g
from flask_login import current_user

from garagesystem import db
from garagesystem.models import (
    Car, EventLineItem, FuelLog, Garage, GarageMember, MaintenanceSchedule,
    MileageLog, ServiceEvent, StockItem, Task, TaskPart, User,
)


def current_garage():
    """The logged-in user's garage. 403 if there is none (not logged in, or an
    account without a garage), so a route can never run unscoped."""
    if 'garage' not in g:
        garage = current_user.garage if current_user.is_authenticated else None
        if garage is None:
            abort(403)
        g.garage = garage
    return g.garage


def garage_id():
    return current_garage().id


# ── Queries limited to the current garage ───────────────────

def cars_query():
    """The garage's own cars. A car it is only looking at (Car.watching) is
    not one of them: see watched_query and all_cars_query."""
    return Car.query.filter(Car.garage_id == garage_id(), Car.watching.is_(False))


def watched_query():
    return Car.query.filter(Car.garage_id == garage_id(), Car.watching.is_(True))


def all_cars_query():
    """Its own cars and the ones it is looking at: for finding one car, and
    for checking a registration isn't already there."""
    return Car.query.filter(Car.garage_id == garage_id())


def stock_query():
    return StockItem.query.filter(StockItem.garage_id == garage_id())


def tasks_query():
    return Task.query.filter(Task.garage_id == garage_id())


def events_query():
    return ServiceEvent.query.join(Car).filter(Car.garage_id == garage_id())


# ── Single rows: the row, or None / 404 if it isn't this garage's ──

def get_car(car_id):
    return all_cars_query().filter(Car.id == car_id).first() if car_id else None


def get_stock(item_id):
    return stock_query().filter(StockItem.id == item_id).first() if item_id else None


def get_task(task_id):
    return tasks_query().filter(Task.id == task_id).first() if task_id else None


def _or_404(row):
    if row is None:
        abort(404)
    return row


def get_car_or_404(car_id):
    return _or_404(get_car(car_id))


def get_stock_or_404(item_id):
    return _or_404(get_stock(item_id))


def get_task_or_404(task_id):
    return _or_404(get_task(task_id))


def get_event_or_404(event_id):
    return _or_404(events_query().filter(ServiceEvent.id == event_id).first())


def get_part_or_404(part_id):
    return _or_404(TaskPart.query.join(Task).filter(
        TaskPart.id == part_id, Task.garage_id == garage_id()).first())


def get_line_item_or_404(event_id, item_id):
    event = get_event_or_404(event_id)
    return _or_404(EventLineItem.query.filter_by(id=item_id, event_id=event.id).first())


def _car_child_or_404(model, car_id, row_id):
    car = get_car_or_404(car_id)
    return _or_404(model.query.filter_by(id=row_id, car_id=car.id).first())


def get_mileage_log_or_404(car_id, log_id):
    return _car_child_or_404(MileageLog, car_id, log_id)


def get_fuel_log_or_404(car_id, fuel_id):
    return _car_child_or_404(FuelLog, car_id, fuel_id)


def get_schedule_item_or_404(car_id, item_id):
    return _car_child_or_404(MaintenanceSchedule, car_id, item_id)


# ── Accounts ────────────────────────────────────────────────

def create_user_with_garage(first_name, email, password_hash, is_admin=False, verified=False, last_name=''):
    """A new account always comes with its own garage, which it owns. It can't
    log in until its email is verified, unless created already verified."""
    from datetime import datetime
    first_name, last_name = (first_name or '').strip(), (last_name or '').strip()
    user = User(first_name=first_name, last_name=last_name, email=email.strip().lower(),
                password=password_hash, is_admin=is_admin,
                email_verified_at=datetime.utcnow() if verified else None)
    garage = Garage(name=f"{first_name}'s garage" if first_name else 'My garage')
    db.session.add_all([user, garage])
    db.session.add(GarageMember(user=user, garage=garage, role='owner'))
    return user
