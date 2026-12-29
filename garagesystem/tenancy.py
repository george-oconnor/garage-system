"""Keeping each garage's data to itself.

Cars, shelf items and whiteboard cards carry a garage_id; everything else is
owned through one of those (an event through its car, a part through its
card). Routes must never use Model.query or db.session.get directly for these
models: use the helpers here, which only ever return rows belonging to the
logged-in user's garage. Another garage's row is reported as 404, the same as
one that doesn't exist.

tests/test_tenancy.py checks every route against another garage's data.
"""
from flask import abort, g, has_request_context, request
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


# ── Cars the plan doesn't cover ─────────────────────────────
# A locked car (tiers.locked_ids) is there to be seen, but its details are
# hidden and nothing can be added to it. It is stopped here, where a car and
# what hangs off it are fetched by every route, so a new route is covered
# without having to remember to. The person's own download (account.py) goes
# round this on purpose: the records are theirs, locked or not.

class CarLocked(Exception):
    def __init__(self, car):
        from garagesystem import tiers
        super().__init__(tiers.locked_words(car))
        self.car = car


# What may still be done with one: see that it is there (its own page says what
# is hidden), open it, remove it, and buy and read reports, which are paid for
# one at a time and not by the plan.
_ON_A_LOCKED_CAR = {
    'cars.view_car', 'cars.car_photo', 'cars.open_car', 'cars.delete_car', 'cars.order_report', 'cars.view_report',
    'api.car', 'api.car_picture', 'api.open_car', 'api.delete_car', 'api.order', 'api.report'}


def _unless_locked(row, car):
    from garagesystem import tiers
    if (row is not None and car is not None and has_request_context()
            and request.endpoint not in _ON_A_LOCKED_CAR and tiers.locked(car)):
        raise CarLocked(car)
    return row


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


def open_events_query():
    """The events to list: those of locked cars are hidden."""
    from garagesystem import tiers
    shut = tiers.locked_ids(current_garage())
    return events_query().filter(ServiceEvent.car_id.notin_(shut)) if shut else events_query()


# ── Single rows: the row, or None / 404 if it isn't this garage's ──

def get_car(car_id):
    car = all_cars_query().filter(Car.id == car_id).first() if car_id else None
    return _unless_locked(car, car)


def get_stock(item_id):
    return stock_query().filter(StockItem.id == item_id).first() if item_id else None


def get_task(task_id):
    task = tasks_query().filter(Task.id == task_id).first() if task_id else None
    return _unless_locked(task, task and task.car)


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
    event = _or_404(events_query().filter(ServiceEvent.id == event_id).first())
    return _unless_locked(event, event.car)


def get_part_or_404(part_id):
    part = _or_404(TaskPart.query.join(Task).filter(
        TaskPart.id == part_id, Task.garage_id == garage_id()).first())
    return _unless_locked(part, part.task.car)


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
