"""Paid reports on a car, bought one at a time from One Auto API.

Each kind is one of the provider's services. Ordering one calls the provider,
keeps the answer as a CarReport, and from then on the report is read from
there. Some reports can also be put to work: the manufacturer's schedule
becomes schedule items, the dealer history becomes events.

Until the site takes payments only administrators can order, and the whole
site has a daily spending cap, because every order is real money.
"""
import re
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import requests
from flask import current_app
from sqlalchemy import func

from garagesystem import db, units
from garagesystem.cars import cartell, norecord
from garagesystem.models import CarReport, MaintenanceSchedule, ServiceEvent

MILES_TO_KM = 1.609344


@dataclass(frozen=True)
class Kind:
    key: str
    name: str
    blurb: str
    cost_cents: int            # the provider's price to us, from the account's plan
    path: str
    needs: str                 # 'reg' or 'vin': what the provider is asked by
    needs_mileage: bool = False
    # A second service to try when the first has nothing, as (path, cost in
    # cents): the answer is the same kind of thing, from another supplier.
    second: tuple = None
    # The same service asked by VIN, for a car whose plate isn't an Irish one.
    vin_path: str = None


KINDS = {k.key: k for k in (
    Kind('refresh', 'Register Details',
         "The car's record on the vehicle register today: colour, NCT due date, owners, import status, power and "
         'CO₂. Fills in any of your own details you left blank.',
         18, '/cartell/vehicleidentity/', 'reg'),
    Kind('valuation', 'Valuation',
         'What the car is worth today at its current mileage, to buy from a dealer and to trade in.',
         84, '/brego/ireland/valuationfromvrm/v2', 'reg', True,
         vin_path='/brego/ireland/valuationfromvin/v2'),
    Kind('forecast', 'Valuation with Forecast',
         "Today's value and what it is expected to be worth in a year, at the rate you drive.",
         114, '/brego/ireland/currentandfuturevaluationsfromvrm/v2', 'reg', True,
         vin_path='/brego/ireland/currentandfuturevaluationsfromvin/v2'),
    Kind('schedule', "Manufacturer's Service Schedule",
         'What the maker says to service and when, with the jobs and parts for each. Can be added to the '
         "car's schedule.",
         210, '/oneauto/oeserviceschedulefromvin/v2', 'vin'),
    Kind('dealer_history', 'Dealer Service History',
         "Services recorded on the manufacturer's system by main dealers. Can be added to the car's events.",
         300, '/oneauto/oeservicehistoryfromvin/v2', 'vin'),
    Kind('build_sheet', 'Factory Build Sheet',
         'How the car left the factory: paint, trim, engine and every option fitted. Yours to read for 24 hours.',
         195, '/oneauto/oebuildsheeteuropefromvin/v2', 'vin',
         # The makes the European sheet doesn't cover; held to the same 24 hours.
         second=('/oneauto/oebuildsheetfromvin/v2', 230)),
    Kind('history_check', 'History Check',
         'Cartell history check: outstanding finance, write-offs, mileage readings, owners, NCT and tax history.',
         1440, '/cartell/vehiclehistorycheck/', 'reg', True),
)}

# What each report is sold for, in cents (agreed 24 Dec 2026; no VAT applies).
# Register Details isn't sold on its own. Nothing charges these yet: until
# the site takes payments only administrators can order (see can_order).
# The Manufacturer's Service Schedule (499) is off sale since 25 Dec 2026: it
# came back empty for five cars of the six tried, common ones included. Its
# line on the plans (tiers.py) and the nightly fetch (extras.py) went with
# it. Administrators can still order one, to see whether that has changed.
PRICE_CENTS = {'history_check': 1999, 'dealer_history': 599, 'build_sheet': 499,
               'forecast': 399, 'valuation': 299}


def configured():
    return bool(current_app.config.get('CAR_REPORTS_ENABLED')) and bool(current_app.config.get('ONEAUTOAPI_API_KEY'))


def can_order(user):
    """Administrators order on the site's own credit. Everyone else pays by
    card, once that is open (garagesystem/payments.py)."""
    from garagesystem import payments
    return configured() and (bool(getattr(user, 'is_admin', False)) or payments.open_to(user))


def on_offer(user, car=None):
    """The kinds this person can order: all of them for an administrator,
    the ones with a price for everyone else. For a given car, Register
    Details is left out once the car holds the register's record: looking a
    car up by its plate fetches it anyway, so there is nothing more to offer.
    So is any report the provider has said it has nothing for (norecord.py)."""
    if not can_order(user):
        return []
    from garagesystem.cars.facts import car_facts
    have_register = car is not None and bool(car_facts(car))
    nothing = norecord.kinds_for(car) if car is not None else ()
    return [k for k in KINDS.values()
            if (getattr(user, 'is_admin', False) or k.key in PRICE_CENTS) and not (k.key == 'refresh' and have_register)
            and k.key not in nothing]


def customer_price(kind, garage=None):
    """What a customer pays for this kind, in cents, or None if it isn't
    sold. A tier can carry a discount on everything but the History Check."""
    from garagesystem import tiers
    price = PRICE_CENTS.get(kind.key)
    if price is None:
        return None
    off = tiers.of(garage).report_discount if garage is not None and tiers.enforced() else 0
    return _less(kind, price, off)


def _less(kind, price, off):
    return price if kind.key == 'history_check' else int(price * (100 - off) / 100)


def price_on(kind, tier):
    """What this kind would cost on that tier, in cents, when that is less
    than its full price. None for the History Check, which no tier discounts."""
    price = PRICE_CENTS.get(kind.key)
    if price is None or tier is None:
        return None
    less = _less(kind, price, tier.report_discount)
    return less if less < price else None


def price_cents(kind, user, garage=None):
    """The figure to show this person: an administrator sees what the report
    costs the site, since that is what they spend."""
    if getattr(user, 'is_admin', False):
        return kind.cost_cents
    return customer_price(kind, garage)


# The licence for some answers lets the site hold them only briefly: a build
# sheet for 24 hours. After that the answer is wiped (drop_expired) and only
# the record of the order stays, marked 'expired'. scripts/backup.py leaves
# the same kinds out of every backup.
KEEP_HOURS = {'build_sheet': 24}


def time_left(report, now=None):
    """How much longer a short-stay answer is held, in words ('5 hours'), or
    None for a report that is kept."""
    hours = KEEP_HOURS.get(report.kind)
    if not hours or report.status != 'ready':
        return None
    left = report.date_added + timedelta(hours=hours) - (now or datetime.utcnow())
    whole = int(left.total_seconds() // 3600)
    return 'under an hour' if whole < 1 else ('1 hour' if whole == 1 else f'{whole} hours')


def drop_expired(now=None):
    """Wipe every answer that has been held as long as its licence allows.
    Returns how many. Run before each request and by the nightly job."""
    now = now or datetime.utcnow()
    dropped = 0
    for key, hours in KEEP_HOURS.items():
        for report in CarReport.query.filter(CarReport.kind == key, CarReport.status == 'ready',
                                             CarReport.date_added < now - timedelta(hours=hours)).all():
            report.raw_response, report.status = None, 'expired'
            dropped += 1
    if dropped:
        db.session.commit()
    return dropped


def spent_today_cents():
    midnight = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.session.query(func.coalesce(func.sum(CarReport.cost_cents), 0)).filter(
        CarReport.date_added >= midnight).scalar() or 0


def cap_cents():
    return int(round(float(current_app.config.get('CAR_REPORTS_DAILY_CAP_EUR', 20)) * 100))


def missing_for(car, kind):
    """What stops this kind being ordered for this car, in words, or None."""
    if kind.needs == 'vin' and not (car.vin or '').strip():
        return "This needs the car's VIN. Add it on the car's edit page."
    if kind.needs_mileage and not car.latest_mileage:
        return 'This needs a mileage reading. Log the current mileage first.'
    return None


def latest(car, key):
    """The newest report of this kind that has an answer."""
    return next((r for r in car.reports if r.kind == key and r.status == 'ready'), None)


def by_vin(car, kind):
    """Whether this report is asked for by the car's VIN rather than its
    plate: always for the kinds that need one, and for a valuation of a car
    whose plate isn't an Irish one (an import still on its old plate), which
    the provider couldn't find by registration."""
    if kind.needs == 'vin':
        return True
    if not kind.vin_path or not (car.vin or '').strip():
        return False
    from garagesystem.cars.utils import parse_irish_plate
    return not parse_irish_plate(car.registration or '').get('parsed')


def _params(car, kind, mileage, annual_km):
    reg = (car.registration or '').upper().replace('-', '').replace(' ', '')
    asked_by = ({'vehicle_identification_number': car.vin.strip().upper()} if by_vin(car, kind)
                else {'vehicle_registration_mark': reg})
    if kind.needs == 'vin':
        return asked_by
    if kind.key in ('valuation', 'forecast'):
        params = {**asked_by, 'current_kms': mileage}
        if kind.key == 'forecast':
            params['kms_per_annum'] = int(annual_km or 15000)
            params['forecast_date'] = (date.today() + timedelta(days=365)).isoformat()
        return params
    if kind.key == 'history_check':
        # Cartell takes this reading in miles and puts it on the car's record.
        return {'vehicle_registration_mark': reg, 'current_mileage': round(mileage / MILES_TO_KM)}
    return {'vehicle_registration_mark': reg}


def _ask(car, kind, mileage, annual_km, waits=(2, 3, 4)):
    """Ask for this report on this car. Returns (status, raw_text, error,
    cost in cents). When the kind's own service has nothing and it names a
    second one, that is asked too, and its price is the one that counts."""
    params = _params(car, kind, mileage, annual_km)
    first = replace(kind, path=kind.vin_path) if kind.vin_path and kind.needs != 'vin' and by_vin(car, kind) else kind
    status, raw, error = _call(first, params, waits)
    if status not in FAILURES or not kind.second:
        return status, raw, error, kind.cost_cents
    path, cost = kind.second
    again = _call(replace(kind, path=path), params, waits)
    if again[0] not in FAILURES:
        return (*again, cost)
    # Nothing from either: say what the first one said. The second might
    # have had it, so it only counts as nothing when they both said so.
    if status == 'nothing' and again[0] != 'nothing':
        status = again[0]
    return status, raw, error, kind.cost_cents


# Our key or credit, or too many at once: nothing to do with the car asked about.
TROUBLE = (401, 402, 403, 408, 429)

# The ways _call says there is no report: it has none for this car; it turned
# the request down without saying that; or it couldn't be asked just then.
FAILURES = ('nothing', 'failed', 'trouble')
# How a refusal says there is nothing for this car.
HAS_NONE = re.compile(r'not found|no (data|record|result|match|information|history|vehicle|schedule|valuation)|'
                      r'not covered|not supported|unsupported|unable to (find|identify|value)', re.I)


def _has_none(response, body, result, detail):
    """Whether a refusal is the provider answering that it has nothing for
    this car. A bare 400 isn't: that can be the request itself being wrong."""
    if response.status_code in (200, 206) and isinstance(body, dict) and not detail and not result:
        return True
    if response.status_code == 404 and isinstance(body, dict) and 'success' in body:
        return True             # not the address itself being gone, which is no word on the car
    return bool(HAS_NONE.search(detail)) and 'parameter' not in detail.lower()


def _call(kind, params, waits=(2, 3, 4)):
    """Ask the provider. Returns (status, raw_text, error). Some services
    answer 202 while they prepare the report and want asking again. The
    status is 'trouble' when the failure says nothing about the report (they
    couldn't be reached, or wouldn't serve anyone just then), and 'nothing'
    when they answered that they have none for this car."""
    base = (current_app.config.get('ONEAUTOAPI_BASE_URL') or 'https://api.oneautoapi.com').rstrip('/')
    headers = {'x-api-key': current_app.config.get('ONEAUTOAPI_API_KEY', '')}
    response, accepted = None, None
    started = time.monotonic()
    try:
        for wait in (0,) + tuple(waits):
            # The whole order has to fit inside one web request.
            if response is not None and time.monotonic() - started + wait > 14:
                break
            if wait:
                time.sleep(wait)
            response = requests.get(base + kind.path, params=params, headers=headers, timeout=12)
            if response.status_code != 202:
                break
            accepted = response.text
    except requests.exceptions.RequestException as exc:
        current_app.logger.warning(f'oneauto report {kind.key}: {type(exc).__name__}')
        if accepted is not None:        # they have the order: it is still to be collected
            return 'pending', accepted, None
        return 'trouble', None, 'One Auto API could not be reached. Try again in a moment.'
    if response.status_code == 202:
        return 'pending', response.text, None
    if response.status_code == 204:
        return 'nothing', None, 'The provider has nothing on record for this car'
    if kind.key == 'schedule':
        response_text = compact_schedule(response.text)
    else:
        response_text = response.text
    try:
        body = response.json()
    except ValueError:
        body = {}
    result = body.get('result') if isinstance(body, dict) else None
    if response.status_code in (200, 206) and isinstance(result, dict) and body.get('success') is not False:
        # The history check can come back "accepted" with nothing in it yet.
        details = result.get('report_details')
        if kind.key == 'history_check' and not (isinstance(details, dict) and details.get('report_details')):
            return 'pending', response_text, None
        return 'ready', response_text, None
    detail = str(body.get('error') or '')[:200] if isinstance(body, dict) else ''
    if not detail and isinstance(result, dict) and isinstance(result.get('error'), str):
        detail = result['error'][:200]
    current_app.logger.warning(f'oneauto report {kind.key}: HTTP {response.status_code}: {detail}')
    status = 'trouble' if response.status_code in TROUBLE or response.status_code >= 500 else 'failed'
    if status == 'failed' and _has_none(response, body, result, detail):
        status = 'nothing'
    if status == 'trouble' and accepted is not None:
        return 'pending', accepted, None
    return status, response_text, detail or f'One Auto API returned HTTP {response.status_code}'


def order(car, kind, user, annual_km=None, paid=False, before_commit=None):
    """Buy a report. Returns (report, error): report is None when nothing was
    asked of the provider. paid: a customer has paid for this one by card, so
    neither the administrators-only rule nor the site's daily limit applies
    (user may be None by then). before_commit is called with the report just
    before it is saved, to save something else along with it."""
    if not configured() or (not paid and not getattr(user, 'is_admin', False)):
        return None, 'Reports are not available on this account yet.'
    problem = missing_for(car, kind)
    if problem:
        return None, problem
    if not paid and spent_today_cents() + kind.cost_cents > cap_cents():
        return None, "Today's spending limit for reports has been reached. Try again tomorrow."
    mileage = car.latest_mileage if kind.needs_mileage else None
    status, raw, error, cost = _ask(car, kind, mileage, annual_km)
    answered, nothing = status in ('ready', 'nothing'), status == 'nothing'
    if status in FAILURES:          # nothing was ordered, so there is nothing to go back for
        status = 'failed'
    report = CarReport(car_id=car.id, user_id=user.id if user is not None else None, kind=kind.key, status=status, mileage=mileage,
                       raw_response=raw, error=error,
                       # A failure is recorded at no cost; the provider's bill is the last word.
                       cost_cents=0 if status == 'failed' else cost)
    db.session.add(report)
    if answered:
        norecord.note(car, kind, nothing)
    if status == 'ready' and kind.key == 'refresh':
        apply_refresh(car, report)
    if before_commit is not None:
        db.session.flush()
        before_commit(report)
    db.session.commit()
    cartell.ensure_page(report)
    return report, error


# The provider answers a history check before it has finished it, and wants
# asking again until it has. The finished answer is theirs to give for 24
# hours after the order and is then deleted, when asking would be a new order
# at the full price. So these are collected in the background
# (garagesystem/collect.py), and given up on just short of that.
COLLECTED = ('history_check',)
COLLECT_FOR = timedelta(hours=23, minutes=50)


def too_late(report, now=None):
    """Whether the provider will have thrown this unfinished report away."""
    return (report.kind in COLLECTED and report.status == 'pending'
            and report.date_added < (now or datetime.utcnow()) - COLLECT_FOR)


def waiting_words(report):
    """What to say in place of a report that is still being prepared."""
    if report.kind in COLLECTED:
        return "The provider is still preparing this report. We'll send an email when it's ready."
    return 'The provider is still preparing this report. It usually takes under a minute.'


def check_again(report, annual_km=None, waits=(3,), tell=False, now=None):
    """Ask once more for a report the provider was still preparing. Not
    charged again here: it is the same order. tell: nobody is looking at the
    page, so whoever ordered it is to be told how it came out."""
    if too_late(report, now):
        # What it cost stays: the provider may well have billed for it.
        report.status, report.error = 'failed', 'The provider did not finish it in time.'
        report.tell = 'all' if tell else None
        db.session.commit()
        return report
    kind = KINDS[report.kind]
    status, raw, error, cost = _ask(report.car, kind, report.mileage, annual_km, waits=waits)
    if status not in ('pending', 'trouble'):    # trouble reaching them doesn't lose a report they are preparing
        report.tell = 'all' if tell else None
        if status in ('ready', 'nothing'):
            norecord.note(report.car, kind, status == 'nothing')
        status = 'failed' if status == 'nothing' else status
        report.status, report.error = status, error
        report.raw_response = raw or report.raw_response
        report.cost_cents = 0 if status == 'failed' else cost
        if status != 'failed' and report.kind in KEEP_HOURS:
            report.date_added = datetime.utcnow()    # its short stay starts when the answer arrives
        db.session.commit()
    return report


# ── Putting a report to work ───────────────────────────────────────────────

def apply_refresh(car, report):
    """Keep the fresh answer on the car, which is where its facts, NCT date
    and tax estimate are read from, and fill in anything the car is missing.
    What the owner typed is never overwritten."""
    from garagesystem.cars.utils import whole_model
    result = report.result
    if not (result.get('manufacturer_desc') or result.get('model_desc')):
        report.status, report.error, report.cost_cents = 'failed', 'The register has no car with this registration.', 0
        return
    car.lookup_data = report.raw_response
    fill = {
        'color': str(result.get('colour') or '').title(),
        'vin': str(result.get('vehicle_identification_number') or '').upper(),
        'transmission': str(result.get('transmission_desc') or '').title(),
        'variant': whole_model(str(result.get('model_desc') or ''), str(result.get('derivative_desc') or ''))[1],
    }
    for field, value in fill.items():
        if value and not (getattr(car, field) or '').strip():
            setattr(car, field, value[:getattr(type(car), field).type.length])


def compact_schedule(raw):
    """The provider's schedule runs to over a megabyte, nearly all of it
    every aftermarket brand's version of each part with its dimensions. Keep
    the schedule, the jobs, and a few part numbers per part."""
    import json
    try:
        body = json.loads(raw)
        result = body['result']
    except (ValueError, KeyError, TypeError):
        return raw
    for group in ('normal_services', 'extra_services'):
        for service in result.get(group) or []:
            if not isinstance(service, dict):
                continue
            service['service_tasks'] = [
                {'task_description': t.get('task_description'), 'task_action': t.get('task_action')}
                for t in service.get('service_tasks') or [] if isinstance(t, dict)]
            parts = {}
            for part in service.get('service_parts') or []:
                if not isinstance(part, dict) or not part.get('part_desc'):
                    continue
                kept = parts.setdefault(part['part_desc'], {'part_desc': part['part_desc'],
                                                            'oe_part_number': None, 'brands': []})
                kept['oe_part_number'] = kept['oe_part_number'] or part.get('oe_part_number')
                label = ' '.join(str(x) for x in (part.get('supplier_desc'), part.get('part_number')) if x)
                if label and label not in kept['brands'] and len(kept['brands']) < 5:
                    kept['brands'].append(label)
            service['service_parts'] = list(parts.values())
    return json.dumps(body, separators=(',', ':'))


def schedule_rows(report):
    """The schedule as rows for the page: the regular services, then the
    extra items. `tasks_new` is False when a row's checklist repeats the
    row above, so the page need not print it twenty times."""
    result = report.result
    rows = []
    for regular, services in ((True, result.get('normal_services')), (False, result.get('extra_services'))):
        previous = None
        for s in services or []:
            if not isinstance(s, dict):
                continue
            tasks = [t for t in s.get('service_tasks') or [] if isinstance(t, dict)]
            parts = [p for p in s.get('service_parts') or [] if isinstance(p, dict) and p.get('part_desc')]
            signature = [(t.get('task_action'), t.get('task_description')) for t in tasks]
            name = str(s.get('service_description') or '').strip()
            if not name and tasks:
                name = '; '.join(f"{t.get('task_action') or ''} {t.get('task_description') or ''}".strip()
                                 for t in tasks[:3])
            rows.append({
                'regular': regular,
                'name': name,
                'interval': str(s.get('service_interval_desc') or '').strip(),
                'km': s.get('service_kms') if isinstance(s.get('service_kms'), int) else None,
                'months': s.get('service_months') if isinstance(s.get('service_months'), int) else None,
                'hours': s.get('service_time_hours'),
                'tasks': tasks, 'tasks_new': signature != previous,
                'parts': parts,
            })
            previous = signature
    return rows


def schedule_items(report):
    """What the schedule means as recurring items: (service interval, [items]).

    The provider lists the regular services as a timeline (30,000 km,
    60,000 km, ...). The shortest is the regular service. A part that isn't
    changed at that one but turns up later (an air filter every second
    service) becomes its own item, at the distance it first appears. The
    extra services become items too, one per part where parts are named."""
    rows = [r for r in schedule_rows(report) if r['km'] or r['months']]
    regular = sorted((r for r in rows if r['regular']), key=lambda r: (r['km'] or 10**9, r['months'] or 999))
    service = (regular[0]['km'], regular[0]['months']) if regular else None
    items, seen = [], set()

    def add(name, row):
        name = (name or '').strip()[:100]
        if name and name.lower() not in seen:
            seen.add(name.lower())
            items.append({'name': name, 'km': row['km'], 'months': row['months'], 'interval': row['interval']})

    if regular:
        base = {p['part_desc'] for p in regular[0]['parts']}
        for row in regular[1:]:
            for part in row['parts']:
                if part['part_desc'] not in base:
                    add(part['part_desc'], row)
    for row in sorted((r for r in rows if not r['regular']), key=lambda r: (r['km'] or 10**9, r['months'] or 999)):
        names = [p['part_desc'] for p in row['parts']] or [row['name']]
        for name in names:
            add(name, row)
    return service, items


def import_schedule(car, report):
    """Add the maker's items to the car's schedule and set the regular
    service to the maker's interval. Items already there by name are left
    alone. Returns (items added, whether the service interval changed)."""
    service_interval, items = schedule_items(report)
    have = {i.name.strip().lower() for i in car.schedule_items}
    added = 0
    for item in items:
        if item['name'].lower() in have:
            continue
        db.session.add(MaintenanceSchedule(car_id=car.id, name=item['name'], interval_km=item['km'],
                                           interval_months=item['months'],
                                           notes=f"From the manufacturer's schedule: {item['interval']}"[:300]))
        have.add(item['name'].lower())
        added += 1
    changed = False
    service = car.service_item
    if service_interval and service is not None:
        if (service.interval_km, service.interval_months) != service_interval:
            service.interval_km, service.interval_months = service_interval
            changed = True
    db.session.commit()
    return added, changed


def history_rows(report):
    rows = []
    for e in report.result.get('service_events') or []:
        if not isinstance(e, dict):
            continue
        try:
            when = date.fromisoformat(str(e.get('date_of_service_event'))[:10])
        except ValueError:
            continue
        mileage = e.get('mileage_observed') if isinstance(e.get('mileage_observed'), int) else None
        if mileage and str(e.get('mileage_unit') or '').lower().startswith('mi'):
            mileage = round(mileage * MILES_TO_KM)
        items = [str(i.get('item_description') or '').strip() for i in e.get('service_items') or []
                 if isinstance(i, dict) and i.get('item_description')]
        provider = str(e.get('service_provider') or '').strip()
        name, _, address = provider.partition(',')
        rows.append({'date': when, 'mileage': mileage, 'items': items,
                     'garage': name.strip(), 'address': address.strip()})
    return sorted(rows, key=lambda r: r['date'])


def import_history(car, report):
    """Add the dealer's visits as service events. A date that already has a
    service on it is skipped, so importing twice adds nothing. Returns the
    number added."""
    taken = {e.date for e in car.service_events if e.event_type == 'Service'}
    added = 0
    for row in history_rows(report):
        if row['date'] in taken:
            continue
        db.session.add(ServiceEvent(
            car_id=car.id, title='Dealer service', event_type='Service', date=row['date'],
            mileage_at_event=row['mileage'], provider_type='ThirdParty',
            garage_name=row['garage'][:200] or None, garage_address=row['address'][:300] or None,
            notes=('From the manufacturer\'s dealer service record.\n' + '\n'.join(f'- {i}' for i in row['items'])).strip(),
        ))
        taken.add(row['date'])
        added += 1
    db.session.commit()
    return added


def valuation_figures(report):
    """{'now': {...}, 'future': {...} or None} with the six euro figures each,
    and 'points': the six along a red-to-yellow bar (see _value_scale)."""
    result = report.result
    keys = ('retail_low_valuation', 'retail_average_valuation', 'retail_high_valuation',
            'trade_low_valuation', 'trade_average_valuation', 'trade_high_valuation')

    def figures(source):
        if not isinstance(source, dict) or not isinstance(source.get('retail_average_valuation'), (int, float)):
            return None
        out = {k.replace('_valuation', ''): source.get(k) for k in keys}
        out['mileage'] = source.get('current_mileage')
        out['version'] = source.get('version')
        out['points'] = _value_scale(_range_rows(out), ('Trade-in, typical', 'From a dealer, typical'))
        return out

    series = [f for f in (figures(v) for v in result.get('valuations') or []) if f]
    if series:
        return {'now': series[0], 'future': series[-1] if len(series) > 1 else None}
    return {'now': figures(result), 'future': None}


def headline(report):
    """One line saying what a report found, for the list of reports."""
    if report.status == 'failed':
        return 'Could not be fetched, and not charged'
    if report.status == 'expired':
        return f'Shown for {KEEP_HOURS.get(report.kind, 24)} hours, no longer held'
    if report.status != 'ready':
        return 'Being prepared'
    if report.kind in ('valuation', 'forecast'):
        now = valuation_figures(report)['now'] or {}
        figures = [f"€{now[k + '_average']:,.0f} {k}" for k in ('retail', 'trade')
                   if isinstance(now.get(k + '_average'), (int, float))]
        return ' · '.join(figures)
    if report.kind == 'history_check':
        summary = (report.result.get('report_details') or {}).get('report_summary') or {}
        owners = ((((report.result.get('report_details') or {}).get('report_details') or {}).get('vehicle_identity')) or {}).get('number_owners')
        said = [f'{owners} owners' if owners else '',
                {True: 'finance owed', False: 'no finance owed'}.get(summary.get('is_finance_outstanding'), ''),
                {True: 'written off', False: 'never written off'}.get(summary.get('is_written_off'), '')]
        return ' · '.join(x for x in said if x)
    if report.kind == 'schedule':
        return f'{len(schedule_rows(report))} service items'
    if report.kind == 'dealer_history':
        return f'{len(history_rows(report))} dealer visits'
    if report.kind == 'build_sheet':
        return f"{len(build_facts(report)['options'])} factory options"
    return ''


def latest_value(car):
    """(report, figures) of the newest valuation of either kind, or (None, None)."""
    for report in car.reports:
        if report.status == 'ready' and report.kind in ('valuation', 'forecast'):
            figures = valuation_figures(report)['now']
            if figures:
                return report, figures
    return None, None


SECOND_OPINIONS = {
    'valuation': "A second valuer's figure for today, at the car's current mileage.",
    'forecast': "A second valuer's figure for today, and for a year from now at the rate you drive.",
}


def checks_value(car):
    """What the car's history check valued it at, in good condition:
    {'retail', 'trade', 'report'}, or None when it has no check or the check
    carries no valuation."""
    check = check_summary(car)
    if not check or not isinstance(check['retail'], (int, float)):
        return None
    return {'retail': check['retail'], 'trade': check['trade'] if isinstance(check['trade'], (int, float)) else None,
            'report': check['report']}


def kept_by(cars):
    """Every report these cars hold, however it was come by: paid for by this person or
    by someone else in the garage, or ordered without a payment. [(car, report, kind)],
    car by car, newest first. One that failed holds nothing."""
    return [(car, report, KINDS[report.kind]) for car in sorted(cars, key=lambda c: (c.watching, c.id))
            for report in sorted(car.reports, key=lambda r: (r.date_added, r.id), reverse=True)
            if report.kind in KINDS and report.status != 'failed']


def offer(car, kind):
    """How a report is put to the owner of this car: {'kind', 'blurb', 'tag'}.
    A history check already values the car, so once they have one a valuation
    is offered as a second opinion on that figure."""
    first = checks_value(car) if kind.key in SECOND_OPINIONS else None
    if first is None:
        return {'kind': kind, 'blurb': kind.blurb, 'tag': None}
    return {'kind': kind, 'tag': 'Second opinion',
            'blurb': f"Your history check put it at €{first['retail']:,.0f} from a dealer. {SECOND_OPINIONS[kind.key]}"}


def _iso(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def day_text(value):
    """A date, or a date the provider sent as text, as '29 Jun 2007'. Anything
    else is handed back as it came."""
    when = value if isinstance(value, date) else _iso(value)
    return f'{when.day} {when:%b %Y}' if when else ('' if value is None else value)


def check_summary(car, report=None):
    """The headline findings of the car's newest history check, or None:
    {'report', 'finance', 'written_off', 'mileage_wrong', 'warnings' (each
    True, False or None for not stated), 'owners', 'readings', 'tax_expiry', 'tax_annual',
    'retail', 'trade', 'url'}."""
    report = report or latest(car, 'history_check')
    if report is None or report.status != 'ready':
        return None
    outer = report.result.get('report_details') or {}
    summary = outer.get('report_summary') or {}
    details = outer.get('report_details') or {}
    guide = details.get('cartell_price_guide') or {}
    identity = details.get('vehicle_identity') or {}

    def flag(key):
        value = summary.get(key)
        return value if isinstance(value, bool) else None

    owners = identity.get('number_of_owners') or identity.get('number_owners')
    return {
        'report': report,
        'finance': flag('is_finance_outstanding'),
        'written_off': flag('is_written_off'),
        'mileage_wrong': flag('is_mileage_discrepancy'),
        'owners': owners if isinstance(owners, int) else None,
        'readings': (details.get('mileage') or {}).get('mileage_data_qty'),
        'tax_expiry': _iso((details.get('tax_details') or {}).get('tax_expiry_date')),
        'tax_annual': (lambda cost: cost if isinstance(cost, (int, float)) and cost > 0 else None)(
            (details.get('tax_details') or {}).get('annual_tax_euro')),
        'retail': guide.get('retail_valuation_good'),
        'trade': guide.get('trade_valuation_good'),
        'guide': guide,
        'drive': (details.get('performance_data') or {}).get('driving_axle'),
        'url': outer.get('car_history_check_report_public_url'),
    }


def _range_rows(figures):
    """A valuation's six figures, labelled for _value_scale."""
    return [('Trade-in, low', figures.get('trade_low')), ('Trade-in, typical', figures.get('trade_average')),
            ('Trade-in, high', figures.get('trade_high')), ('From a dealer, low', figures.get('retail_low')),
            ('From a dealer, typical', figures.get('retail_average')), ('From a dealer, high', figures.get('retail_high'))]


def _value_scale(rows, shown):
    """Figures laid along a red-to-yellow bar, lowest first:
    [{'label', 'value', 'pct' along the bar, 'colour' there, 'shown'}].
    `shown` is the label to mark out, or several of them."""
    shown = {shown} if isinstance(shown, str) else set(shown)
    rows = sorted(((label, value) for label, value in rows if isinstance(value, (int, float))), key=lambda r: r[1])
    if len(rows) < 2:
        return []
    low, span = rows[0][1], (rows[-1][1] - rows[0][1]) or 1
    red, orange, yellow = (217, 45, 32), (247, 144, 9), (250, 204, 21)

    def colour(at):
        start, end, part = (red, orange, at * 2) if at < .5 else (orange, yellow, at * 2 - 1)
        return '#%02x%02x%02x' % tuple(round(a + (b - a) * part) for a, b in zip(start, end))

    return [{'label': label, 'value': value, 'pct': round((value - low) / span * 100, 1),
             'colour': colour((value - low) / span), 'shown': label in shown} for label, value in rows]


AGREE_WITHIN = 0.2       # two valuations within a fifth of each other broadly agree
SAME_TIME_DAYS = 90      # and are only set together when bought within three months


def _close(one, other):
    numbers = isinstance(one, (int, float)) and isinstance(other, (int, float)) and min(one, other) > 0
    return bool(numbers) and abs(one - other) <= AGREE_WITHIN * max(one, other)


def _about(euros):
    """To the nearest €50, as befits an estimate."""
    return int(round(euros / 50) * 50)


def valuers(car, report=None):
    """Who has put a figure on the car: [{'name', 'report', 'mileage', 'retail',
    'trade' (their typical figures), 'rows': [(label, retail, trade, typical)],
    'future' (the same from a forecast, or None)}]. Brego from `report`, the
    newest valuation when none is given, then Cartell from the newest history
    check. Empty when neither has one."""
    found = []
    if report is None:
        report, now = latest_value(car)
        later = valuation_figures(report)['future'] if report else None
    else:
        now, later = valuation_figures(report).values()

    def brego(figures):
        return {'mileage': figures.get('mileage'), 'retail': figures.get('retail_average'), 'trade': figures.get('trade_average'),
                'rows': _priced([('Low', figures.get('retail_low'), figures.get('trade_low'), False),
                                 ('Typical', figures.get('retail_average'), figures.get('trade_average'), True),
                                 ('High', figures.get('retail_high'), figures.get('trade_high'), False)])}

    if now:
        found.append({'name': 'Brego', 'report': report, 'future': brego(later) if later else None, **brego(now)})
    first = checks_value(car)
    if first:
        guide = check_summary(car)['guide']
        found.append({'name': 'Cartell', 'report': first['report'], 'mileage': first['report'].mileage, 'future': None,
                      'retail': first['retail'], 'trade': first['trade'],
                      'rows': _priced([(label, guide.get(f'retail_valuation_{key}'), guide.get(f'trade_valuation_{key}'), key == 'good')
                                       for label, key in (('Fair condition', 'fair'), ('Good condition', 'good'),
                                                          ('Excellent condition', 'excellent'))])})
    return found


def _priced(rows):
    """The rows with a price in them, anything that isn't one made None."""
    rows = [(label, *(v if isinstance(v, (int, float)) else None for v in (retail, trade)), typical)
            for label, retail, trade, typical in rows]
    return [r for r in rows if r[1] is not None or r[2] is not None]


def together(found):
    """One answer from valuers(): {'kind', 'retail', 'trade'}, each figure
    (lowest, highest), the same twice when there is one. `kind` is 'average'
    when two broadly agree and were bought close together, 'range' when they
    don't or weren't, 'one' when there is only one, or None with none at all."""
    if not found:
        return None
    if len(found) == 1:
        return {'kind': 'one', **{k: _ends([found[0][k]]) for k in ('retail', 'trade')}}
    one, other = found
    apart = abs((one['report'].date_added - other['report'].date_added).days) > SAME_TIME_DAYS
    if apart or not _close(one['retail'], other['retail']):
        return {'kind': 'range', 'apart': apart, **{k: _ends([one[k], other[k]]) for k in ('retail', 'trade')}}
    middle = {}
    for key in ('retail', 'trade'):
        both = all(isinstance(v[key], (int, float)) for v in found)
        middle[key] = _ends([_about((one[key] + other[key]) / 2)]) if both else None
    return {'kind': 'average', **middle}


def _ends(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return (min(values), max(values)) if values else None


def euros(ends):
    """'€16,650', or '€14,900 to €18,400' for two ends that differ."""
    if not ends:
        return None
    low, high = (f'€{int(v):,}' for v in ends)
    return low if low == high else f'{low} to {high}'


def small_print(found):
    """What the asterisk on a valuation's headline prices stands for, for the foot of the page."""
    return f"* A guide based on market data from {' and '.join(v['name'] for v in found)}, not an offer or guaranteed valuation."


def compared(found):
    """Two valuers' typical figures set along one line, for each of the two
    prices: [{'title', 'average': {'value', 'at'} or None, 'points': [{'name',
    'value', 'at'}]}], `at` being 0 to 100. Both prices share the one scale.
    Empty with fewer than two valuers."""
    if len(found) < 2:
        return []
    middle = together(found)
    figures = [v[key] for v in found for key in ('retail', 'trade') if isinstance(v[key], (int, float))]
    low, span = min(figures), max(figures) - min(figures)

    def at(value):
        return round(14 + 72 * (value - low) / span, 1) if span else 50     # room at both ends for the price itself

    out = []
    for key, title in (('retail', 'To buy from a dealer'), ('trade', 'As a trade-in')):
        points = [{'name': v['name'], 'value': v[key], 'at': at(v[key])} for v in found if isinstance(v[key], (int, float))]
        average = middle[key][0] if middle['kind'] == 'average' and middle[key] else None
        if points:
            out.append({'title': title, 'points': points,
                        'average': {'value': average, 'at': at(average)} if average is not None else None})
    return out


def worth(car):
    """What the car is worth, for its own page: {'retail', 'trade' (numbers),
    'says' (the dealer's price in words, a range when two valuers can't be
    averaged), 'report', 'source', 'what' (a sentence on where it came from),
    'credit' (which report, and when), 'points' (see _value_scale)} or None.
    The same answer as a valuation's own page gives: see together."""
    found = valuers(car)
    said = together(found)
    if said is None:
        return None
    says = euros(said['retail'])
    if said['kind'] != 'one':
        one, other = found
        rows = [(f"{title}, {v['name']}", v[key]) for key, title in (('trade', 'Trade-in'), ('retail', 'From a dealer')) for v in found]
        base = {'says': says, 'credit': f"From the history check of {day_text(other['report'].date_added)} and the valuation "
                                        f"of {day_text(one['report'].date_added)}"}
        if said['kind'] == 'average':
            retail, trade = said['retail'][0], said['trade'][0] if said['trade'] else None
            return {**base, 'retail': retail, 'trade': trade, 'report': one['report'], 'source': 'average',
                    'points': _value_scale(rows + [('Trade-in, average', trade), ('From a dealer, average', retail)],
                                           'From a dealer, average'),
                    'what': 'The average of Brego and Cartell, who broadly agree. The figure shown is the price to buy one '
                            'from a dealer.'}
        newer = max(found, key=lambda v: v['report'].date_added)
        return {**base, 'retail': newer['retail'], 'trade': newer['trade'], 'report': newer['report'], 'source': 'range',
                'points': _value_scale(rows, [label for label, _ in rows if label.startswith('From a dealer')]),
                'what': ('Brego and Cartell valued it more than three months apart, so both are shown. '
                         if said['apart'] else 'Brego and Cartell are too far apart to average, so both are shown. ')
                        + 'The figures are the price to buy one from a dealer.'}
    only = found[0]
    base = {'says': says, 'retail': only['retail'], 'trade': only['trade'], 'report': only['report']}
    when = day_text(only['report'].date_added)
    if only['name'] == 'Brego':
        return {**base, 'source': 'valuation', 'credit': f'From the valuation · {when}',
                'points': _value_scale(_range_rows(latest_value(car)[1]), 'From a dealer, typical'),
                'what': 'Brego market data for this car at its mileage. The figure shown is the typical price '
                        'to buy one from a dealer.'}
    guide = check_summary(car)['guide']
    return {**base, 'source': 'history check', 'credit': f'From the history check · {when}',
            'points': _value_scale([
                ('Trade-in, fair condition', guide.get('trade_valuation_fair')), ('Trade-in, good', guide.get('trade_valuation_good')),
                ('Trade-in, excellent', guide.get('trade_valuation_excellent')),
                ('From a dealer, fair condition', guide.get('retail_valuation_fair')),
                ('From a dealer, good', guide.get('retail_valuation_good')),
                ('From a dealer, excellent', guide.get('retail_valuation_excellent')),
            ], 'From a dealer, good'),
            'what': "Cartell's price guide, in the history check. The figure shown is the price to buy one "
                    'from a dealer in good condition.'}


def _same_reading(one, other):
    """Whether two readings are the one listed again, or given in km and again in miles.
    The provider rounds as it converts, so those are a little apart."""
    if one['miles'] == other['miles']:
        return one['km'] == other['km'] and one['source'] == other['source']
    return abs(one['km'] - other['km']) <= max(3, one['km'] / 1000)


def recorded_readings(details):
    """Every odometer reading a history check lists, in its order and in the unit of
    whoever is reading: [{'date', 'km', 'miles', 'text', 'source'}]. A reading given
    for a day in both units is kept once, as it was recorded in theirs."""
    rows = []
    for item in (details.get('mileage') or {}).get('mileage_data_items') or []:
        if not isinstance(item, dict):
            continue
        value, source = item.get('mileage_observed'), str(item.get('source_of_mileage_observation') or '').strip()
        miles = str(item.get('mileage_unit') or '').lower().startswith('mi')
        row = {'date': item.get('date_of_mileage_observation'), 'km': None, 'miles': miles, 'text': '—', 'source': source}
        if isinstance(value, (int, float)):
            row['km'] = value * MILES_TO_KM if miles else value
            row['text'] = units.dist(row['km'])
            twin = next((r for r in rows if r['date'] == row['date'] and r['km'] is not None and _same_reading(r, row)), None)
            if twin is not None:
                if twin['miles'] != miles and miles == units.in_miles():
                    twin.update(row)
                continue
        rows.append(row)
    return rows


def readings_of(report, before=None):
    """A history check's odometer readings, oldest first:
    [{'x': ISO date, 'y': km, 'source'}]. One reading a day, a reading in km
    preferred to the same one in miles, and the check's own reading left out."""
    details = (report.result.get('report_details') or {}).get('report_details') or {}
    by_day = {}
    for item in (details.get('mileage') or {}).get('mileage_data_items') or []:
        source = (item.get('source_of_mileage_observation') or '').strip()
        when, value = _iso(item.get('date_of_mileage_observation')), item.get('mileage_observed')
        if when is None or not isinstance(value, (int, float)) or source.upper() == 'THIS CHECK':
            continue
        if before is not None and when >= before:
            continue
        miles = 'mile' in (item.get('mileage_unit') or '').lower()
        if when in by_day and not (by_day[when]['miles'] and not miles):
            continue
        by_day[when] = {'x': when.isoformat(), 'y': round(value * MILES_TO_KM) if miles else round(value), 'miles': miles,
                        'source': 'First registered' if source.upper() == 'INITIAL READING' else source.capitalize()}
    return [{k: v for k, v in by_day[day].items() if k != 'miles'} for day in sorted(by_day)]


def earlier_readings(car, before):
    """Odometer readings from before the owner's own records, for the mileage
    chart. They come from the history check (adverts, the trade, first
    registration) and from earlier tests printed on an uploaded certificate."""
    report = latest(car, 'history_check')
    points = {p['x']: p for p in (readings_of(report, before) if report is not None and report.status == 'ready' else [])}
    for log in car.mileage_logs:
        if log.date < before:
            points[log.date.isoformat()] = {'x': log.date.isoformat(), 'y': log.mileage,
                                            'source': 'Test certificate' if log.certificate_event_id else 'Your reading'}
    return [points[day] for day in sorted(points)]


def timeline_by_year(report):
    """history_timeline grouped for the page: [(year, [entries])], newest
    first. One advert often yields the same reading several times, in km and
    in miles, so repeats within a year are dropped."""
    years, seen = [], []
    for entry in history_timeline(report):
        reading = entry.get('reading')
        if reading:
            if any(when.year == entry['date'].year and _same_reading(had, reading) for when, had in seen):
                continue
            seen.append((entry['date'], reading))
        if not years or years[-1][0] != entry['date'].year:
            years.append((entry['date'].year, []))
        years[-1][1].append(entry)
    return years


def build_facts(report):
    """A build sheet's headline rows for the page, tidied: (label, value)
    pairs with the empty ones left out, and the list of option names."""
    result = report.result

    def text(key, case=None):
        value = re.sub(r'(\s*\([^)]*\))\1+', r'\1', str(result.get(key) or '')).strip()
        return getattr(value, case)() if case and value.isupper() else value   # only shouted text is recased

    rows = [('Built', day_text(result.get('manufactured_date'))), ('Delivered', day_text(result.get('delivered_date'))),
            ('Paint', text('oem_colour_desc', 'title')),
            ('Interior', text('oem_interior_trim_desc', 'capitalize')), ('Engine', text('oem_engine_desc')),
            ('Gearbox', text('oem_transmission_type_desc')), ('Drive', text('oem_drivetrain_desc')),
            ('Wheels', text('oem_wheel_desc'))]
    options = [(o.get('factory_desc') or '').strip().capitalize() for o in result.get('options') or []]
    return {'rows': [r for r in rows if r[1]], 'options': [o for o in options if o],
            'paint': re.sub(r'\s*\([^)]*\)', '', text('oem_colour_desc', 'title')).strip()}


# What the register's answer holds, in the order the page shows it:
# (heading, [(label, field, kind)]). kind: text, date, yesno, or a unit.
REGISTER_FIELDS = (
    ('The car', (
        ('Make', 'manufacturer_desc', 'text'), ('Model', 'model_desc', 'text'), ('Version', 'derivative_desc', 'plain'),
        ('Body', 'body_type_desc', 'text'), ('Category', 'vehicle_category', 'text'), ('Colour', 'colour', 'text'),
        ('Year built', 'manufactured_year', 'plain'), ('Doors', 'number_doors', 'plain'),
        ('Seats', 'number_seats', 'plain'), ('Windows', 'number_windows', 'plain'),
        ('Steering', 'drive_side', 'plain'), ('Country of origin', 'country_of_origin', 'text'),
    )),
    ('Engine and running gear', (
        ('Fuel', 'fuel_type_desc', 'text'), ('Engine size', 'engine_capacity_cc', 'cc'),
        ('Power', 'power_bhp', 'bhp'), ('Power (kW)', 'power_kw', 'kW'), ('Power as registered', 'power_desc', 'plain'),
        ('CO₂', 'co2_gkm', 'g/km'), ('Gearbox', 'transmission_desc', 'text'), ('Gears', 'number_gears', 'plain'),
        ('Drive', 'drivetrain_desc', 'plain'), ('Kerb weight', 'min_kerbweight_kg', 'kg'),
        ('Gross weight', 'gross_vehicleweight_kg', 'kg'),
    )),
    ('Registration and ownership', (
        ('Registration', 'vehicle_registration_mark', 'plain'), ('First registered', 'first_registration_date', 'date'),
        ('First registered in Ireland', 'first_registration_ireland_date', 'date'),
        ('Owners', 'number_owners', 'plain'), ('Last sold', 'last_sold_date', 'date'),
        ('Imported', 'is_imported', 'yesno'), ('Imported on', 'imported_date', 'date'),
        ('Exported', 'is_exported', 'yesno'), ('Exported on', 'exported_date', 'date'),
    )),
    ('Test and tax', (
        ('NCT due', 'nct_due_date', 'date'), ('Tax class', 'vehicle_tax_type', 'plain'),
    )),
    ('Identity numbers', (
        ('VIN', 'vehicle_identification_number', 'upper'), ('Engine number', 'engine_number', 'upper'),
    )),
)


def register_sections(report):
    """Everything the register said, as [(heading, [(label, value)])] with
    values ready to print. A field the register left empty is left out."""
    result = report.result
    sections = []
    for heading, fields in REGISTER_FIELDS:
        rows = []
        for label, field, kind in fields:
            value = result.get(field)
            if value is None or value == '':
                continue
            if kind == 'yesno':
                value = 'Yes' if value is True else ('No' if value is False else str(value))
            elif kind == 'date':
                value = day_text(value)
            elif kind == 'text':
                value = str(value).title() if str(value).isupper() else str(value)
            elif kind == 'upper':
                value = str(value).upper()
            elif kind != 'plain':
                value = f'{value:,} {kind}' if isinstance(value, (int, float)) and kind != 'cc' else f'{value} {kind}'
            rows.append((label, value))
        if rows:
            sections.append((heading, rows))
    return sections


def commercial_tests(details):
    """A history check's commercial tests as [(recorded, valid_to)] dates.
    The answer labels the two dates the wrong way round (its "due date" is
    the day the pass was recorded), so the earlier of the pair is taken as
    the day recorded and the later as the day the certificate runs out."""
    found = []
    for test in (details.get('cvrt_details') or {}).get('cvrt_timeline') or []:
        if not isinstance(test, dict):
            continue
        days = sorted(d for d in (_iso(test.get('cvrt_due_date')), _iso(test.get('cvrt_recorded_date'))) if d)
        if days:
            found.append((days[0], days[-1] if len(days) > 1 else None))
    return found


def timeline_kind(what):
    """Which family a timeline entry belongs to, for its colour and for the
    chart: reg, sold, test, tax, change, ad, km or check."""
    if what.startswith('Passed'):
        return 'test'
    if what.endswith(' changed'):
        return 'tax' if what.startswith('Tax class') else 'change'
    return {'Sold': 'sold', 'Changed owner': 'sold', 'New owner': 'sold', 'Advertised for sale': 'ad',
            'Mileage recorded': 'km', 'History checked': 'check'}.get(what, 'reg')


def history_timeline(report):
    """The dated things a history check knows, newest first, as
    [{'date', 'what', 'detail'}]: registration, owners, sales adverts, tax
    class changes, tests, mileage readings and trade checks."""
    details = (report.result.get('report_details') or {}).get('report_details') or {}
    events = []

    def add(when, what, detail='', **more):
        try:
            when = date.fromisoformat(str(when)[:10])
        except ValueError:
            return
        if (when, what, detail) not in [(e['date'], e['what'], e['detail']) for e in events]:
            events.append({'date': when, 'what': what, 'detail': detail, 'kind': timeline_kind(what), **more})

    def items(value):
        return [i for i in value or [] if isinstance(i, dict)]

    identity = details.get('vehicle_identity') or {}
    add(identity.get('first_registration_date'), 'First registered')
    if identity.get('first_registration_ireland_date') != identity.get('first_registration_date'):
        add(identity.get('first_registration_ireland_date'), 'Registered in Ireland')
    keepers = cartell.keepers(report)
    if keepers:
        # Cartell's page has every sale; the first "keeper" is the car being registered.
        for keeper in keepers[1:]:
            add(keeper['start'], 'Sold', keeper['sale'].lower() + (' (date corrected)' if keeper.get('fixed') else ' (date in doubt)' if keeper['doubt'] else ''))
    else:
        add(identity.get('last_sold_date'), 'Changed owner', 'the most recent sale on record')
    for change in cartell.changes(report):
        if not change['first']:
            add(change['date'], f"{change['what']} changed", 'to ' + change['value'])
    irish = (details.get('import_export_data') or {}).get('irish_data') or {}
    add(irish.get('imported_date'), 'Imported', str(irish.get('imported_from_country') or '').title())
    add(irish.get('exported_date'), 'Exported', str(irish.get('exported_to_country') or '').title())
    for owner in items(details.get('owner_history_items')):
        add(owner.get('date_purchased'), 'New owner', str(owner.get('owner_type') or '').capitalize())
    for change in items((details.get('tax_class_changes') or {}).get('tax_class_timeline')):
        add(change.get('tax_class_change_date'), 'Tax class changed',
            'to ' + str(change.get('vehicle_taxation_class') or '').capitalize())
    for test in items((details.get('nct_details') or {}).get('nct_pass_dates_list')):
        add(test.get('test_date'), 'Passed the NCT')
    for recorded, until in commercial_tests(details):
        add(recorded, 'Passed the commercial test (CVRT)', f'valid to {day_text(until)}' if until else '')
    for advert in items(details.get('previous_listings_list')):
        price = advert.get('advertised_price')
        add(advert.get('first_seen_date'), 'Advertised for sale',
            ', '.join(x for x in (f'€{price:,}' if isinstance(price, (int, float)) else '',
                                  str(advert.get('source') or '')) if x))
    for reading in recorded_readings(details):
        if reading['source'].upper() in ('INITIAL READING', 'THIS CHECK') or reading['km'] is None:
            continue
        add(reading['date'], 'Mileage recorded', f"{reading['text']} ({reading['source'].lower()})".replace(' ()', ''),
            reading=reading)
    for search in items(details.get('previous_searches_list')):
        add(search.get('date_of_search'), 'History checked',
            'by a ' + str(search.get('customer_type') or 'buyer').lower() + ' customer')
    return sorted(events, key=lambda e: e['date'], reverse=True)
