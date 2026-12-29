"""Automatic whiteboard cards.

Things the app already knows are coming due (servicing, NCT, motor tax,
insurance, maintenance schedule items, low shelf stock) are put on the board
as cards, so the board is the one list of what needs doing.

Each auto card has a source_key of the form "<subject>|<cycle>":
- subject names the thing, e.g. "schedule:12" or "tax:3"
- cycle names this occurrence of it, e.g. the date it was last done

A card is raised at most once per cycle, so dismissing or finishing a card
doesn't make it come straight back. When the cycle moves on (the work was
logged as an event, the tax was renewed, the stock was topped up), any card
still open for the old cycle is resolved automatically.
"""
from datetime import date as _date, datetime, timedelta

from garagesystem import db
from garagesystem.models import Car, PART_STATUSES, StockItem, Task
from garagesystem.cars.utils import (
    compute_car_insights, schedule_item_status, DUE_SOON_DAYS, DUE_SOON_KM,
)

# Finished jobs stay on the board this long, then they're "wiped off".
DONE_VISIBLE_DAYS = 14

AUTO_COLOURS = {
    'service': 'blue', 'schedule': 'blue',
    'nct': 'pink', 'tax': 'pink', 'insurance': 'pink',
    'stock': 'green',
}


def _spec(subject, cycle, source, title, *, car_id=None, due_date=None, due_mileage=None, first=None,
          due_soon=True, overdue=False, notes=None, schedule_id=None, stock_item_id=None):
    return {
        'subject': subject,
        'key': f'{subject}|{cycle}',
        'source': source,
        'title': title,
        'car_id': car_id,
        'due_date': due_date,
        'due_mileage': due_mileage,
        'first': first or ('date' if due_date else None),
        'due_soon': due_soon,
        'overdue': overdue,
        'notes': notes,
        'schedule_id': schedule_id,
        'stock_item_id': stock_item_id,
    }


def _current_garage_id():
    from garagesystem.tenancy import garage_id
    return garage_id()


def _date_soon(d, today):
    return d is not None and (d - today).days <= DUE_SOON_DAYS


def car_due_specs(car, today=None):
    """Everything currently tracked for this car, due soon or not.

    A subject is left out when there's nothing to remind about, e.g. the NCT
    is already booked, which resolves any card still open for it.
    """
    today = today or _date.today()
    insights = compute_car_insights(car, today)
    latest = car.latest_mileage
    specs = []

    # The Service schedule item gets its own subject (rather than
    # "schedule:<id>") so service cards keep the key they've always had.
    ns = insights['next_service']
    service_item = car.service_item
    if ns and not ns.get('booked_date') and (ns.get('basis_date') or ns.get('basis_mileage') is not None):
        km_left = (ns['due_mileage'] - latest) if (ns['due_mileage'] is not None and latest is not None) else None
        soon = ns['overdue'] or _date_soon(ns['due_date'], today) or (km_left is not None and km_left <= DUE_SOON_KM)
        cycle = ns['basis_date'].isoformat() if ns.get('basis_date') else f"km{ns['basis_mileage']}"
        specs.append(_spec(
            f'service:{car.id}', cycle, 'service', 'Service due',
            car_id=car.id, due_date=ns['due_date'], due_mileage=ns['due_mileage'], first=ns['first'],
            due_soon=soon, overdue=ns['overdue'],
            schedule_id=service_item.id if service_item else None,
        ))

    nct = insights['nct']
    if nct and not nct.get('booked_date'):
        test = 'Commercial test' if nct.get('commercial') else 'NCT'
        a_test = 'commercial test' if nct.get('commercial') else 'NCT'
        if nct['status'] == 'retest_required':
            specs.append(_spec(
                f'nct:{car.id}', f"retest-{nct['basis_date'].isoformat()}", 'nct', f'{test} retest',
                car_id=car.id, overdue=True,
                notes=f"Failed on {nct['basis_date'].strftime('%d/%m/%Y')}. Fix and book a retest.",
            ))
        elif nct['status'] == 'unknown':
            specs.append(_spec(
                f'nct:{car.id}', 'unknown', 'nct', f'{test}: none on record',
                car_id=car.id, due_soon=False,      # nothing known, so nothing chased
                notes=f"There's no date for its {a_test}. Add the last one as an event.",
            ))
        elif nct.get('due_date'):
            cycle = nct['basis_date'].isoformat() if nct.get('basis_date') else 'first'
            specs.append(_spec(
                f'nct:{car.id}', cycle, 'nct', f'{test} due',
                car_id=car.id, due_date=nct['due_date'],
                due_soon=nct['overdue'] or _date_soon(nct['due_date'], today), overdue=nct['overdue'],
            ))

    for event_type, source, title in (('Tax', 'tax', 'Motor tax renewal'), ('Insurance', 'insurance', 'Insurance renewal')):
        r = insights['motor_tax' if source == 'tax' else 'insurance']
        if r:
            specs.append(_spec(
                f'{source}:{car.id}', r['expiry_date'].isoformat(), source, title,
                car_id=car.id, due_date=r['expiry_date'], due_soon=r['due_soon'], overdue=r['expired'],
            ))

    for item in car.schedule_items:
        if item.is_service:
            continue  # covered by the service card above
        st = schedule_item_status(item, car, insights['annual_mileage'], today)
        if st['status'] == 'unknown':
            continue
        cycle = st['basis_date'].isoformat() if st['basis_date'] else f"km{st['basis_mileage']}"
        specs.append(_spec(
            f'schedule:{item.id}', cycle, 'schedule', item.name,
            car_id=car.id, due_date=st['due_date'], due_mileage=st['due_mileage'], first=st['first'],
            due_soon=st['due_soon'], overdue=st['overdue'], schedule_id=item.id,
            notes=item.notes,
        ))
    return specs


def stock_due_specs(garage_id):
    specs = []
    for item in StockItem.query.filter_by(garage_id=garage_id).all():
        if not item.is_low:
            continue
        cycle = item.last_restocked.isoformat(timespec='seconds') if item.last_restocked else 'initial'
        specs.append(_spec(
            f'stock:{item.id}', cycle, 'stock', f'Restock {item.name}',
            stock_item_id=item.id,
            notes=f'{item.quantity:g} {item.unit} left on the shelf.',
        ))
    return specs


def _next_position(status, garage_id=None):
    garage_id = garage_id or _current_garage_id()
    top = db.session.query(db.func.max(Task.position)).filter(
        Task.garage_id == garage_id, Task.status == status).scalar()
    return (top or 0) + 1


def sync_auto_tasks(today=None, garage_id=None):
    """Raise, refresh and resolve the current garage's automatic cards. Commits
    if anything changed.
    Returns the number of new cards.

    Works on one garage: the logged-in user's, unless garage_id is given (for
    use outside a request)."""
    today = today or _date.today()
    garage_id = garage_id or _current_garage_id()
    specs = []
    shut = _locked_in(garage_id)
    for car in Car.query.filter_by(garage_id=garage_id, watching=False).all():
        if car.id in shut:
            continue
        specs.extend(car_due_specs(car, today))
    specs.extend(stock_due_specs(garage_id))
    by_subject = {s['subject']: s for s in specs}

    changed = False
    auto_tasks = Task.query.filter(Task.garage_id == garage_id, Task.source != 'manual', Task.source_key.isnot(None)).all()
    existing_keys = {t.source_key for t in auto_tasks}

    for task in auto_tasks:
        if not task.is_open or task.car_id in shut:      # a locked car's wait as they are
            continue
        subject = task.source_key.split('|', 1)[0]
        spec = by_subject.get(subject)
        if spec is None or spec['key'] != task.source_key:
            # Moved on to a new cycle (or no longer tracked): this one's dealt with.
            task.status = 'done'
            task.completed_at = datetime.utcnow()
            changed = True
            continue
        # Same cycle: keep the projected due date/mileage current.
        if task.due_date != spec['due_date'] or task.due_mileage != spec['due_mileage']:
            task.due_date = spec['due_date']
            task.due_mileage = spec['due_mileage']
            changed = True
        if spec['overdue'] and task.priority != 'high':
            task.priority = 'high'
            changed = True
        elif spec['key'].endswith('|unknown') and task.priority == 'high':
            # Raised as overdue when nothing was known; it was never that.
            task.priority, task.notes = 'normal', spec['notes']
            changed = True

    created = 0
    for spec in specs:
        if not spec['due_soon'] or spec['key'] in existing_keys:
            continue
        db.session.add(Task(
            garage_id=garage_id,
            car_id=spec['car_id'],
            title=spec['title'],
            notes=spec['notes'],
            status='todo',
            priority='high' if spec['overdue'] else 'normal',
            colour=AUTO_COLOURS.get(spec['source'], 'yellow'),
            due_date=spec['due_date'],
            due_mileage=spec['due_mileage'],
            position=_next_position('todo', garage_id) + created,
            source=spec['source'],
            source_key=spec['key'],
            schedule_id=spec['schedule_id'],
            stock_item_id=spec['stock_item_id'],
        ))
        existing_keys.add(spec['key'])
        created += 1
        changed = True

    if changed:
        db.session.commit()
    return created


def task_urgency(task, today=None):
    """'overdue', 'soon' or None, for colouring the card's due line."""
    today = today or _date.today()
    # Undated reminders raised as overdue (NCT retest).
    if task.is_auto and task.priority == 'high' and task.due_date is None and task.due_mileage is None:
        return 'overdue'
    latest = task.car.latest_mileage if task.car else None
    km_left = (task.due_mileage - latest) if (task.due_mileage is not None and latest is not None) else None
    if (task.due_date and task.due_date < today) or (km_left is not None and km_left <= 0):
        return 'overdue'
    if (task.due_date and (task.due_date - today).days <= DUE_SOON_DAYS) or (km_left is not None and km_left <= DUE_SOON_KM):
        return 'soon'
    return None


def sort_open_tasks(tasks, urgency):
    """Order open jobs as the whiteboard lists them: overdue, due soon, in
    progress, waiting on parts, then the rest; earliest due date first."""
    rank = {'overdue': 0, 'soon': 1}
    status_rank = {'doing': 0, 'parts': 1, 'todo': 2}
    return sorted(tasks, key=lambda t: (rank.get(urgency.get(t.id), 2), status_rank.get(t.status, 3),
                                        t.due_date or _date.max, t.date_added))


def _locked_in(garage_id):
    from garagesystem import tiers
    from garagesystem.models import Garage
    return tiers.locked_ids(db.session.get(Garage, garage_id))


def on_show(tasks):
    """These jobs without those of cars the plan doesn't cover, which are kept but hidden."""
    from garagesystem import tiers
    from garagesystem.tenancy import current_garage
    shut = tiers.locked_ids(current_garage())
    return [t for t in tasks if t.car_id not in shut]


def jobs_on_board(today=None):
    """What the current garage's whiteboard shows, once its automatic cards are
    up to date: (open jobs in order, their urgency by id, jobs done lately)."""
    from garagesystem.tenancy import tasks_query
    sync_auto_tasks()
    today = today or _date.today()
    open_tasks = on_show(tasks_query().filter(Task.status.in_(('todo', 'parts', 'doing'))).all())
    urgency = {t.id: task_urgency(t, today) for t in open_tasks}
    cutoff = datetime.utcnow() - timedelta(days=DONE_VISIBLE_DAYS)
    done = (tasks_query().filter(Task.status == 'done', Task.completed_at >= cutoff)
            .order_by(Task.completed_at.desc()).all())
    return sort_open_tasks(open_tasks, urgency), urgency, on_show(done)


def set_status(task, status):
    if status == task.status:
        return
    task.status = status
    task.position = _next_position(status)
    task.completed_at = datetime.utcnow() if status == 'done' else None


def change_part_status(part, status):
    """Set a part's status and move its card to match: ordering a part for a
    card in To do parks it in Waiting on parts, and once every part has
    arrived a parked card goes back to To do. Returns what to tell the person
    when the card moved."""
    if status not in PART_STATUSES or status == part.status:
        return None
    part.status = status
    task = part.task
    if status == 'arrived' and task.status == 'parts' and all(p.status == 'arrived' for p in task.parts):
        set_status(task, 'todo')
        return 'All parts are in, so the card has moved back to To do.'
    if status == 'ordered' and task.status == 'todo':
        set_status(task, 'parts')
        return 'Card moved to Waiting on parts.'
    return None


def rub_off(task):
    """Take a job off the board. A reminder's row is kept, so the same one
    isn't raised again this cycle."""
    if task.is_auto:
        task.status = 'dismissed'
        task.completed_at = datetime.utcnow()
    else:
        db.session.delete(task)


def wipe_done_jobs():
    """The eraser: every finished job comes off now. Returns how many."""
    from garagesystem.tenancy import tasks_query
    done = on_show(tasks_query().filter_by(status='done').all())
    for task in done:
        task.status = 'archived'
    return len(done)


# Event type to pre-select when a card is logged as a service event.
SOURCE_EVENT_TYPES = {
    'service': 'Service', 'nct': 'NCT', 'tax': 'Tax', 'insurance': 'Insurance',
    'schedule': 'Maintenance', 'manual': 'Maintenance',
}
