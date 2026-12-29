"""What the app is sent: the site's records as plain JSON. Dates are
YYYY-MM-DD, times are UTC with a Z, distances are km, money is euro."""
from datetime import date as _date

from flask import url_for
from flask_login import current_user

from garagesystem import sharing, tiers, units
from garagesystem.board.utils import SOURCE_EVENT_TYPES, car_due_specs, task_urgency
from garagesystem.cars import certs, welcome
from garagesystem.cars.status import tidy_caps
from garagesystem.cars.utils import compute_fuel_stats
from garagesystem.models import Task
from garagesystem.tenancy import tasks_query

# How much of a car's history one answer carries.
RECENT = 100


def day(value):
    return value.isoformat() if value else None


def moment(value):
    return value.strftime('%Y-%m-%dT%H:%M:%SZ') if value else None


def _link(endpoint, **values):
    return url_for(endpoint, _external=True, **values)


def user(u):
    return {'id': u.id, 'first_name': u.first_name, 'last_name': u.last_name, 'email': u.email,
            'units': units.told(u), 'reminder_emails': bool(u.reminder_emails),
            'notifications': {how: {what: bool(getattr(u, column)) for what, column in kinds.items()}
                              for how, kinds in u.NOTICES.items()}}


def person(member, looking):
    """Someone in a garage. Their address is left out, as it is on the Account page."""
    return {'id': member.user_id, 'name': member.user.full_name or member.user.display_name, 'role': member.role,
            'you': member.user_id == looking.id}


def garage(g, u):
    from garagesystem import sharing
    tier = tiers.of(g)
    limits = tiers.limits_for(u, g)
    member = sharing.membership(u, g)
    return {
        'id': g.id, 'name': g.name, 'role': member.role if member else None,
        'plan': {'key': tier.key, 'name': tier.name, 'cars': limits.cars, 'renews': moment(g.sub_renews_at),
                 'ending': bool(g.sub_ending)},
        'cars': sum(1 for c in g.cars if not c.watching),
    }


def _is_stock(image):
    from garagesystem.cars import photos
    return photos.until_of(image) is not None


def visitor_car(teaser, image=None):
    """The car someone with no account looked up, as far as they are shown it
    (cars.lookup.visitor_teaser)."""
    return {
        'registration': teaser['registration'], 'found': bool(teaser['found']), 'name': teaser['name'] or None,
        'year': teaser['year'], 'county': teaser['county'] or None,
        'facts': [{'label': label, 'value': value} for label, value in teaser['facts']],
        'picture': image or None, 'stock_picture': _is_stock(image),
    }


def device(d, current=None):
    return {'id': d.id, 'name': d.name, 'model': d.model, 'app_version': d.app_version,
            'notifications': bool(d.push_token), 'signed_in': moment(d.date_added), 'last_seen': moment(d.last_seen),
            'this_phone': current is not None and d.id == current.id}


# ── What is due ─────────────────────────────────────────────

def due(spec, car, today):
    """One thing tracked for a car: the service, the test, tax, insurance
    or a line of its schedule."""
    latest = car.latest_mileage
    days = (spec['due_date'] - today).days if spec['due_date'] else None
    km = spec['due_mileage'] - latest if spec['due_mileage'] is not None and latest is not None else None
    return {
        'key': spec['key'], 'kind': spec['source'], 'title': spec['title'], 'car_id': car.id,
        'stage': 'overdue' if spec['overdue'] else 'soon' if spec['due_soon'] else 'later',
        'due_date': day(spec['due_date']), 'days_left': days,
        'due_mileage': spec['due_mileage'], 'km_left': km,
        'first': spec['first'],
        'notes': spec['notes'],
    }


def tracked(car, today=None):
    """Everything tracked for the car, most pressing first."""
    today = today or _date.today()
    if car.watching or tiers.locked(car):
        return []
    rows = [due(spec, car, today) for spec in car_due_specs(car, today) if spec.get('car_id') == car.id]
    order = {'overdue': 0, 'soon': 1, 'later': 2}
    rows.sort(key=lambda r: (order[r['stage']], r['due_date'] or '9999', r['km_left'] if r['km_left'] is not None else 10 ** 9))
    return rows


# ── Cars ────────────────────────────────────────────────────

def picture(car):
    if car.image_custom:
        return _link('api.car_picture', car_id=car.id, v=car.image_custom[-16:])
    return car.picture


def car(c, today=None):
    shut = tiers.locked(c)
    # A looked-up car is kept in the register's capitals, and shown without them, as on the site's pages.
    return {
        'id': c.id, 'registration': c.registration, 'make': tidy_caps(c.make), 'model': tidy_caps(c.model),
        'variant': tidy_caps(c.variant), 'year': c.year, 'colour': tidy_caps(c.color), 'fuel_type': c.fuel_type, 'transmission': c.transmission,
        'engine_size': c.engine_size, 'mileage': None if shut else c.latest_mileage, 'picture': picture(c),
        'own_picture': bool(c.image_custom), 'stock_picture': bool(c.stock_until),
        'watching': bool(c.watching), 'locked': shut, 'due': tracked(c, today),
        'changed': moment(c.date_modified),
    }


def reading(log):
    return {'id': log.id, 'date': day(log.date), 'mileage': log.mileage, 'notes': log.notes,
            'from': 'event' if log.source_event_id else 'fuel' if log.source_fuel_id else
                    'purchase' if log.is_purchase_mileage else 'reading'}


def fill(f, per_log=None):
    return {'id': f.id, 'date': day(f.date), 'mileage': f.mileage, 'litres': f.litres, 'cost': f.total_cost,
            'full_tank': bool(f.full_tank), 'station': f.station, 'notes': f.notes,
            'l_per_100km': (per_log or {}).get(f.id)}


def _commercial(e):
    """Whether this is the commercial test (CVRT), which has its own names for things."""
    return e.event_type == 'NCT' and certs.is_commercial(e.car, e)


def files_of(e):
    """The documents kept with an event, each with the address to fetch it."""
    found = []
    for which, name, title in (('receipt', e.invoice_filename, 'Receipt'),
                               ('test_report', e.nct_cert_filename, 'Pass statement' if _commercial(e) and e.nct_result == 'Pass'
                                else 'Test report'),
                               ('certificate', e.certificate_filename, 'Certificate')):
        if name:
            found.append({'kind': which, 'title': title, 'pdf': name.lower().endswith('.pdf'),
                          'url': _link('api.event_file', event_id=e.id, which=which)})
    return found


def line(item):
    """One line of the work done: a part, labour and so on."""
    return {'id': item.id, 'description': item.description, 'kind': item.item_type, 'part_number': item.part_number,
            'quantity': item.quantity, 'unit_cost': item.unit_cost, 'shipping': item.shipping_cost or 0,
            'total': item.total, 'from_shelf': item.stock_item_id is not None}


def takes_lines(e):
    """Whether work and parts can be listed on it: not on a test, nor where
    the garage's invoice gives the cost (events.routes.add_line_item)."""
    return e.event_type != 'NCT' and not e.uses_invoice


def cards_of(found):
    """The whiteboard cards these events finished: {event id: [title]}."""
    cards = {}
    ids = [e.id for e in found]
    if ids:
        for task in tasks_query().filter(Task.event_id.in_(ids)).order_by(Task.id):
            cards.setdefault(task.event_id, []).append(task.title)
    return cards


def events(found):
    cards = cards_of(found)
    return [event(e, cards) for e in found]


def event(e, cards=None):
    cards = cards_of([e]) if cards is None else cards
    return {
        'id': e.id, 'car_id': e.car_id, 'title': e.title, 'type': e.event_type, 'date': day(e.date),
        'mileage': e.mileage_at_event, 'cost': e.total_cost or None,
        'done_by': 'garage' if e.provider_type == 'ThirdParty' else 'me', 'garage_name': e.garage_name,
        'notes': e.notes, 'expires': day(e.expiry_date), 'result': e.nct_result, 'next_due': day(e.nct_next_due),
        'schedule': [i.id for i in e.schedule_items], 'files': files_of(e),
        'covers': [i.name for i in e.schedule_items], 'garage_address': e.garage_address,
        'invoice_number': e.invoice_number, 'commercial': _commercial(e), 'cards': cards.get(e.id, []),
        'lines': [line(i) for i in sorted(e.line_items, key=lambda i: i.id)], 'takes_lines': takes_lines(e),
    }


def shelf_item(item):
    return {'id': item.id, 'name': item.name, 'category': item.category, 'part_number': item.part_number,
            'quantity': item.quantity, 'unit': item.unit, 'cost_each': item.unit_cost,
            'restock_at': item.min_quantity, 'low': bool(item.is_low), 'location': item.location,
            'fits': item.fits, 'notes': item.notes, 'restocked': moment(item.last_restocked)}


def shelf_use(line):
    """A job that took something from the shelf."""
    e = line.event
    return {'event_id': e.id, 'car_id': e.car_id, 'title': e.title, 'date': day(e.date),
            'car': f'{tidy_caps(e.car.make)} {tidy_caps(e.car.model)}'.strip() or e.car.registration, 'quantity': line.quantity}


def job_part(p):
    """A part a whiteboard job needs. `shelf` is the item it comes off, if any."""
    stock = p.stock_item
    return {'id': p.id, 'description': p.description, 'part_number': p.part_number, 'quantity': p.quantity,
            'unit_cost': p.unit_cost, 'shipping': p.shipping_cost, 'total': p.estimated_total, 'status': p.status,
            'shelf': {'id': stock.id, 'name': stock.name, 'quantity': stock.quantity, 'unit': stock.unit} if stock else None}


def job(t, today=None):
    """A job on the whiteboard. `reminder` says which kind of reminder raised
    it, `log_as` the type of event it would be logged as."""
    return {
        'id': t.id, 'car_id': t.car_id, 'title': t.title, 'notes': t.notes, 'status': t.status,
        'priority': t.priority, 'due_date': day(t.due_date), 'due_mileage': t.due_mileage,
        'urgency': task_urgency(t, today) if t.is_open else None, 'reminder': t.source if t.is_auto else None,
        'done': day(t.completed_at.date()) if t.status == 'done' and t.completed_at else None,
        'event_id': t.event_id, 'schedule_id': t.schedule_id,
        'log_as': SOURCE_EVENT_TYPES.get(t.source, 'Maintenance'), 'parts': [job_part(p) for p in t.parts],
    }


def schedule_line(item):
    return {'id': item.id, 'name': item.name, 'every_km': item.interval_km, 'every_months': item.interval_months,
            'is_service': bool(item.is_service)}


def _locked_car(c, today=None):
    """A car the plan doesn't cover: what is held for it is named and not sent.
    Which cars stay open is the owner's to choose, so only they are offered it."""
    owner = sharing.owns(current_user, c.garage)
    return dict(
        car(c, today), vin=None, notes=None, bought=None, paid=None, bought_mileage=None, events=[], events_in_all=0,
        mileage_log=[], fuel_log=[], fuel=None, spent_on_upkeep=None, schedule=[], documents=[], found=[], welcome=[],
        locked_why=tiers.locked_words(c), hidden=[{'name': name, 'held': held} for name, held in tiers.hidden(c)],
        instead_of=[o.id for o in tiers.swappable(c.garage)] if owner else [])


def car_in_full(c, today=None):
    """The car with its recent history, for the car's own screen."""
    if tiers.locked(c):
        return _locked_car(c, today)
    stats = compute_fuel_stats(c.ordered_fuel_logs)
    history = sorted(c.service_events, key=lambda e: (e.date, e.id), reverse=True)
    documents = [dict(f, event_id=e.id, event_title=e.title, date=day(e.date)) for e in history for f in files_of(e)]
    whole = car(c, today)
    whole.update({
        'vin': c.vin, 'notes': c.notes, 'bought': day(c.purchase_date), 'paid': c.purchase_price,
        'bought_mileage': c.purchase_mileage,
        'events': events(history[:RECENT]),
        'events_in_all': len(history),
        'mileage_log': [reading(m) for m in sorted(c.mileage_logs, key=lambda m: (m.date, m.id), reverse=True)[:RECENT]],
        'fuel_log': [fill(f, stats.get('per_log')) for f in
                     sorted(c.fuel_logs, key=lambda f: (f.date, f.id), reverse=True)[:RECENT]],
        'fuel': {'average_l_per_100km': stats.get('avg_l_per_100km'), 'last_l_per_100km': stats.get('last_l_per_100km'),
                 'spent': stats.get('total_spend'), 'fills': stats.get('fill_count')},
        'spent_on_upkeep': c.total_service_spend,
        'schedule': [schedule_line(i) for i in c.schedule_items],
        'documents': documents,
        # What the register said about it, and the slides that greet a car just added.
        'found': [{'group': group, 'facts': [{'label': label, 'value': value} for label, value in rows]}
                  for group, rows in welcome.found(c)],
        'welcome': welcome.slides(c, today) if welcome.is_new(c) and not c.watching else [],
    })
    return whole
