import re
import calendar
import requests
from datetime import date as _date, timedelta
from flask import current_app


def convert_mileage_to_km(value, unit, held=None):
    """Convert a mileage reading to km if it was entered in miles.

    All mileage is stored in km (see config.MILEAGE_UNIT); this lets input
    forms accept either unit while keeping storage/display consistent. `held`
    is the reading being edited, kept as it is when it comes back unchanged.
    """
    from garagesystem import units
    return units.to_km(value, unit, held)


def estimate_mileage_at_date(anchors, target_date):
    """Estimate a mileage reading at `target_date` by linear interpolation.

    `anchors` is an iterable of (date, mileage) tuples representing known
    readings. Returns None if `target_date` isn't bracketed by an anchor on
    both sides (interpolation only — never extrapolates beyond known data).
    Display-only: never persisted, so it stays accurate as real readings are
    added and simply gets recomputed on the next page load.
    """
    before = None
    after = None
    for d, m in anchors:
        if d <= target_date and (before is None or d > before[0]):
            before = (d, m)
        if d >= target_date and (after is None or d < after[0]):
            after = (d, m)
    if before is None or after is None:
        return None
    if before[0] == after[0]:
        return before[1]
    total_days = (after[0] - before[0]).days
    elapsed_days = (target_date - before[0]).days
    fraction = elapsed_days / total_days
    return round(before[1] + (after[1] - before[1]) * fraction)


def add_months(d, months):
    """Add calendar months to a date, clamping the day to the target month's length."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return _date(year, month, day)


# A due item is "due soon" (and gets a whiteboard card) within this window.
DUE_SOON_DAYS = 30
DUE_SOON_KM = 1000


def project_due(basis_date, basis_mileage, interval_months, interval_km,
                latest_date, latest_mileage, annual_mileage, today):
    """Work out when something done on `basis_date` at `basis_mileage` is next
    due, given a time and/or distance interval (whichever comes first).

    The distance limit is turned into a date using `annual_mileage`, so an
    item due "every 15,000 km" on a car doing 30,000 km a year comes due in
    about six months. Returns a dict with due_date, due_mileage, overdue,
    due_soon, days_left and km_left (each may be None), and `first`: which of
    the two limits comes first, 'distance' or 'date'. With no annual mileage
    to go on, a date is taken to come before a distance.
    """
    due_by_date = add_months(basis_date, interval_months) if (basis_date and interval_months) else None

    due_mileage = None
    if basis_mileage is not None and interval_km:
        due_mileage = basis_mileage + interval_km

    due_by_mileage_date = None
    if due_mileage is not None and latest_mileage is not None and latest_date is not None and annual_mileage:
        days_needed = (due_mileage - latest_mileage) / annual_mileage * 365.25
        due_by_mileage_date = latest_date + timedelta(days=days_needed)

    candidates = [d for d in (due_by_date, due_by_mileage_date) if d is not None]
    due_date = min(candidates) if candidates else None
    if due_by_mileage_date is not None and due_by_mileage_date == due_date:
        first = 'distance'
    elif due_date is not None:
        first = 'date'
    else:
        first = 'distance' if due_mileage is not None else None

    km_left = None
    if due_mileage is not None and latest_mileage is not None:
        km_left = due_mileage - latest_mileage
    days_left = (due_date - today).days if due_date else None

    overdue = bool(due_date and due_date < today) or bool(km_left is not None and km_left <= 0)
    due_soon = overdue or bool(days_left is not None and days_left <= DUE_SOON_DAYS) or bool(
        km_left is not None and km_left <= DUE_SOON_KM)

    return {
        'due_date': due_date,
        'due_mileage': due_mileage,
        'first': first,
        'overdue': overdue,
        'due_soon': due_soon,
        'days_left': days_left,
        'km_left': km_left,
    }


def latest_reading(car):
    """(date, mileage) of the car's most recent odometer reading, or (None, None)."""
    anchors = sorted(((log.date, log.mileage) for log in car.mileage_logs), key=lambda a: a[0])
    return anchors[-1] if anchors else (None, None)


def schedule_item_events(item, car):
    """Events that count towards a schedule item: the ones it was ticked on,
    plus, for the car's Service item, every Service event."""
    events = {e.id: e for e in item.events}
    if item.is_service:
        events.update({e.id: e for e in car.service_events if e.event_type == 'Service'})
    return sorted(events.values(), key=lambda e: e.date)


def schedule_item_status(item, car, annual_mileage=None, today=None):
    """Where a MaintenanceSchedule item stands.

    The basis is the most recent past event that counts towards the item
    (see schedule_item_events), or the item's own "last done" date/mileage if
    that is newer or there's no event.
    Returns a dict: status ('overdue' | 'due_soon' | 'ok' | 'unknown'),
    basis_date, basis_mileage, basis_event, plus the project_due() keys.
    """
    today = today or _date.today()
    anchors = [(log.date, log.mileage) for log in car.mileage_logs]

    basis_date, basis_mileage, basis_event = item.last_done_date, item.last_done_mileage, None
    past_events = [e for e in schedule_item_events(item, car) if e.date <= today]
    if past_events:
        last = past_events[-1]
        if basis_date is None or last.date >= basis_date:
            basis_event = last
            basis_date = last.date
            basis_mileage = last.mileage_at_event
            if basis_mileage is None:
                basis_mileage = estimate_mileage_at_date(anchors, last.date)

    result = {'basis_date': basis_date, 'basis_mileage': basis_mileage, 'basis_event': basis_event}
    if basis_date is None and basis_mileage is None:
        result.update({'status': 'unknown', 'due_date': None, 'due_mileage': None, 'first': None, 'overdue': False,
                       'due_soon': False, 'days_left': None, 'km_left': None})
        return result

    latest_date, latest_mileage = latest_reading(car)
    if latest_mileage is None:
        latest_mileage = car.latest_mileage
    due = project_due(basis_date, basis_mileage, item.interval_months, item.interval_km,
                      latest_date, latest_mileage, annual_mileage, today)
    result.update(due)
    if not (due['due_date'] or due['due_mileage'] is not None):
        result['status'] = 'unknown'
    elif due['overdue']:
        result['status'] = 'overdue'
    elif due['due_soon']:
        result['status'] = 'due_soon'
    else:
        result['status'] = 'ok'
    return result


def renewal_status(car, event_type, today=None):
    """Motor tax / insurance status from the latest event of that type with an
    expiry date. None if there's nothing on file."""
    today = today or _date.today()
    events = [e for e in car.service_events if e.event_type == event_type and e.expiry_date]
    if not events:
        return None
    latest = max(events, key=lambda e: (e.expiry_date, e.date))
    days_left = (latest.expiry_date - today).days
    return {
        'expiry_date': latest.expiry_date,
        'days_left': days_left,
        'expired': days_left < 0,
        'due_soon': days_left <= DUE_SOON_DAYS,
        'event': latest,
    }


def compute_fuel_stats(fuel_logs):
    """Fuel economy and cost, measured full tank to full tank.

    Litres from partial fills are added to the next full fill, and the
    distance is the odometer difference between the two full fills. A
    fill-up without an odometer reading breaks the chain, since we can't
    tell how far the car went on it. Returns a dict with:
    - avg_l_per_100km, cost_per_km: over all measured stretches
    - last_l_per_100km: the most recent stretch
    - per_log: {fuel_log.id: l_per_100km} for the fills that close a stretch
    - total_spend, total_litres, fill_count
    """
    logs = sorted(fuel_logs, key=lambda f: (f.date, f.mileage or 0, f.id or 0))
    stats = {
        'avg_l_per_100km': None, 'last_l_per_100km': None, 'cost_per_km': None,
        'avg_price_per_litre': None, 'per_log': {},
        'total_spend': round(sum(f.total_cost or 0 for f in logs), 2),
        'total_litres': round(sum(f.litres or 0 for f in logs), 2),
        'fill_count': len(logs),
    }
    priced = [f for f in logs if f.total_cost and f.litres]
    if priced:
        stats['avg_price_per_litre'] = round(
            sum(f.total_cost for f in priced) / sum(f.litres for f in priced), 3)

    seg_km = seg_litres = 0.0
    seg_cost = 0.0
    cost_known = True
    last_full_mileage = None
    acc_litres = acc_cost = 0.0
    acc_cost_known = True
    for f in logs:
        if f.mileage is None:
            last_full_mileage = None
            continue
        if last_full_mileage is None:
            if f.full_tank:
                last_full_mileage = f.mileage
                acc_litres = acc_cost = 0.0
                acc_cost_known = True
            continue
        acc_litres += f.litres or 0
        if f.total_cost is None:
            acc_cost_known = False
        acc_cost += f.total_cost or 0
        if f.full_tank:
            distance = f.mileage - last_full_mileage
            if distance > 0 and acc_litres > 0:
                economy = round(acc_litres / distance * 100, 2)
                stats['per_log'][f.id] = economy
                stats['last_l_per_100km'] = economy
                seg_km += distance
                seg_litres += acc_litres
                seg_cost += acc_cost
                cost_known = cost_known and acc_cost_known
            last_full_mileage = f.mileage
            acc_litres = acc_cost = 0.0
            acc_cost_known = True

    if seg_km > 0:
        stats['avg_l_per_100km'] = round(seg_litres / seg_km * 100, 2)
        if cost_known and seg_cost > 0:
            stats['cost_per_km'] = round(seg_cost / seg_km, 3)
    return stats


def compute_car_insights(car, today=None):
    """Derive the stats shown on the Insights panel from the car's existing history.

    Nothing here is persisted — it's recomputed on every page load so it always
    reflects the latest mileage logs and events. Returns a dict with keys:
    'annual_mileage', 'last_12_months_mileage', 'next_service', 'nct',
    'motor_tax', 'insurance', 'fuel', 'cost_per_km', 'fuel_cost_per_km',
    'total_cost_per_km', 'avg_cost_per_event' (any of which may be None if
    there isn't enough data to derive them).
    """
    today = today or _date.today()
    anchors = sorted(((log.date, log.mileage) for log in car.mileage_logs), key=lambda a: a[0])

    insights = {
        'annual_mileage': None,
        'last_12_months_mileage': None,
        'next_service': None,
        'nct': None,
        'motor_tax': None,
        'insurance': None,
        'fuel': None,
        'cost_per_km': None,
        'fuel_cost_per_km': None,
        'total_cost_per_km': None,
        'avg_cost_per_event': None,
    }

    # --- Annual mileage: rate of change between the owner's earliest and latest readings.
    # Readings from before their own records (off an old test certificate) are
    # previous owners' driving, so they don't count here. ---
    start = car.records_start
    own = [a for a in anchors if start is None or a[0] >= start]
    if len(own) >= 2:
        first_date, first_mileage = own[0]
        last_date, last_mileage = own[-1]
        span_days = (last_date - first_date).days
        if span_days > 0 and last_mileage > first_mileage:
            insights['annual_mileage'] = round((last_mileage - first_mileage) / span_days * 365.25)

        # --- Last 12 months: actual mileage covered since ~12 months before the
        # latest reading (interpolated), rather than the lifetime average above. ---
        cutoff = add_months(last_date, -12)
        mileage_at_cutoff = estimate_mileage_at_date(own, cutoff)
        if mileage_at_cutoff is not None and last_mileage >= mileage_at_cutoff:
            insights['last_12_months_mileage'] = round(last_mileage - mileage_at_cutoff)

    latest_date, latest_mileage = anchors[-1] if anchors else (None, None)
    if latest_mileage is None:
        latest_mileage = car.latest_mileage

    # --- Next service due: the status of the car's Service schedule item, so
    # the Insights panel, the schedule and the whiteboard agree. Only services
    # that have happened count; a future-dated Service event is a booked
    # appointment, surfaced separately. ---
    service_events = sorted((e for e in car.service_events if e.event_type == 'Service'), key=lambda e: e.date)
    upcoming_services = [e for e in service_events if e.date > today]
    service_item = car.service_item
    if service_item is not None:
        st = schedule_item_status(service_item, car, insights['annual_mileage'], today)
        if st['status'] != 'unknown':
            insights['next_service'] = {
                'due_date': st['due_date'],
                'due_mileage': st['due_mileage'],
                'first': st['first'],
                'overdue': st['overdue'],
                'basis_date': st['basis_date'],
                'basis_mileage': st['basis_mileage'],
            }

    if upcoming_services:
        booked_date = upcoming_services[0].date
        if insights['next_service'] is None:
            insights['next_service'] = {'due_date': booked_date, 'due_mileage': None, 'overdue': False, 'booked': True}
        insights['next_service']['booked_date'] = booked_date

    # --- NCT due estimate, using standard Irish NCT rules (4yo first test, then
    # biennial until 10yo, then annual). No registration-date data available, so
    # anything derived without a real NCT event on file is flagged as an estimate. ---
    # Only tests that have actually happened count towards the due date — a
    # future-dated NCT event is a booked appointment, surfaced separately. And a
    # test only counts once its result is in: one logged without a result is a
    # booking whose day has come, not a pass, so the due date stays as it was
    # and the tile asks for the result. ---
    nct_events = sorted((e for e in car.service_events if e.event_type == 'NCT'), key=lambda e: e.date)
    past_ncts = [e for e in nct_events if e.date <= today and e.nct_result]
    upcoming_ncts = [e for e in nct_events if e.date > today]
    no_result = [e for e in nct_events if e.date <= today and not e.nct_result
                 and (not past_ncts or e.date > past_ncts[-1].date)]
    from garagesystem.cars import certs
    from garagesystem.cars.facts import car_facts
    facts = car_facts(car)
    lookup_nct_due = facts.get('nct_due_date')
    # A goods vehicle takes the commercial test (CVRT): every year, from its first birthday.
    commercial = (certs.is_commercial(car, nct_events[-1]) if nct_events
                  else 'GOODS' in (facts.get('tax_basis') or '').upper())
    if past_ncts:
        last_nct = past_ncts[-1]
        if last_nct.nct_result == 'Fail':
            insights['nct'] = {'status': 'retest_required', 'basis_date': last_nct.date}
        elif last_nct.nct_next_due:
            insights['nct'] = {
                'status': 'scheduled',
                'due_date': last_nct.nct_next_due,
                'overdue': last_nct.nct_next_due < today,
                'basis_date': last_nct.date,
                'manual': True,
            }
        else:
            age_at_test = (last_nct.date - _date(car.year, 7, 1)).days / 365.25 if car.year else None
            interval_years = 1 if commercial or (age_at_test is not None and age_at_test >= 10) else 2
            next_due_date = add_months(last_nct.date, interval_years * 12)
            insights['nct'] = {
                'status': 'scheduled',
                'due_date': next_due_date,
                'overdue': next_due_date < today,
                'basis_date': last_nct.date,
            }
    elif lookup_nct_due is not None:
        # No test on record here, but the registration lookup said when the
        # next one is due. That beats guessing from the year.
        insights['nct'] = {'status': 'scheduled', 'due_date': lookup_nct_due,
                           'overdue': lookup_nct_due < today, 'from_lookup': True}
    elif car.year:
        age = today.year - car.year
        first_at = 1 if commercial else 4
        if age < first_at:
            first_due = _date(car.year + first_at, 7, 1)
            insights['nct'] = {'status': 'first_due', 'due_date': first_due, 'overdue': first_due < today, 'estimated': True}
        else:
            insights['nct'] = {'status': 'unknown', 'estimated': True}     # old enough to need one; that's all we know

    if upcoming_ncts:
        booked_date = upcoming_ncts[0].date
        if insights['nct'] is None:
            insights['nct'] = {'status': 'booked', 'due_date': booked_date, 'overdue': False}
        insights['nct']['booked_date'] = booked_date
    if no_result:
        if insights['nct'] is None:
            insights['nct'] = {'status': 'awaiting_result', 'due_date': None, 'overdue': False}
        insights['nct']['awaiting_result'] = {'date': no_result[-1].date, 'event_id': no_result[-1].id}
    if insights['nct'] is not None:
        insights['nct']['commercial'] = commercial

    # --- Running costs ---
    total_spend = car.total_service_spend
    baseline_mileage = car.purchase_mileage if car.purchase_mileage is not None else (own[0][1] if own else None)
    if baseline_mileage is not None and latest_mileage is not None and latest_mileage > baseline_mileage:
        insights['cost_per_km'] = round(total_spend / (latest_mileage - baseline_mileage), 3)
    if car.event_count:
        insights['avg_cost_per_event'] = round(total_spend / car.event_count, 2)

    # --- Renewals: motor tax and insurance expiry from Tax/Insurance events ---
    insights['motor_tax'] = renewal_status(car, 'Tax', today)
    insights['insurance'] = renewal_status(car, 'Insurance', today)

    # --- Fuel: economy, and fuel's share of the running cost per km ---
    if car.fuel_logs:
        insights['fuel'] = compute_fuel_stats(car.fuel_logs)
        insights['fuel_cost_per_km'] = insights['fuel']['cost_per_km']
    if insights['cost_per_km'] is not None or insights['fuel_cost_per_km'] is not None:
        insights['total_cost_per_km'] = round(
            (insights['cost_per_km'] or 0) + (insights['fuel_cost_per_km'] or 0), 3)

    return insights


IRISH_COUNTY_CODES = {
    'C': 'Cork', 'CE': 'Clare', 'CN': 'Cavan', 'CW': 'Carlow',
    'D': 'Dublin', 'DL': 'Donegal',
    'G': 'Galway',
    'KE': 'Kildare', 'KK': 'Kilkenny', 'KY': 'Kerry',
    'L': 'Limerick', 'LD': 'Longford', 'LH': 'Louth', 'LM': 'Leitrim', 'LS': 'Laois',
    'MH': 'Meath', 'MN': 'Monaghan', 'MO': 'Mayo',
    'OY': 'Offaly',
    'RN': 'Roscommon',
    'SO': 'Sligo',
    'T': 'Tipperary', 'TN': 'North Tipperary', 'TS': 'South Tipperary',
    'W': 'Waterford', 'WD': 'Waterford', 'WH': 'Westmeath', 'WW': 'Wicklow', 'WX': 'Wexford',
}


def parse_irish_plate(registration):
    """
    Parse an Irish registration plate and extract available information.

    Modern format: YY[H]CC-NNNNN
      YY  = 2-digit year (e.g. 23 = 2023)
      H   = half-year indicator: 1 (Jan–Jun) or 2 (Jul–Dec), introduced 2013
      CC  = county code (1–2 letters)
      NNNNN = sequence number

    Examples: 231-D-12345, 14-CE-1234, 07-G-5678
    Returns a dict with parsed fields, or parsed=False if format not recognised.
    """
    reg = registration.upper().strip()
    reg_clean = reg.replace('-', '').replace(' ', '')

    # Pattern: YY + optional half (1|2) + county code (1–2 letters) + sequence digits
    pattern = r'^(\d{2})(1|2)?([A-Z]{1,2})(\d+)$'
    match = re.match(pattern, reg_clean)

    if not match:
        return {'raw': registration, 'parsed': False}

    year_suffix = int(match.group(1))
    half = match.group(2)
    county_code = match.group(3)

    year = (1900 + year_suffix) if year_suffix >= 87 else (2000 + year_suffix)

    half_str = ''
    if half == '1':
        half_str = ' (Jan–Jun)'
    elif half == '2':
        half_str = ' (Jul–Dec)'

    county = IRISH_COUNTY_CODES.get(county_code, f'Unknown ({county_code})')

    return {
        'parsed': True,
        'raw': registration,
        'year': year,
        'year_display': f'{year}{half_str}',
        'county_code': county_code,
        'county': county,
    }


def normalize_fuel_type(raw):
    raw = (raw or '').lower().strip()
    # Irish records describe a hybrid by its two power sources, e.g.
    # "PETROL/ELECTRIC", with no mention of the word hybrid. Check for a
    # combustion fuel before deciding anything is purely electric.
    mixed = 'hybrid' in raw or 'electric' in raw
    if mixed and 'diesel' in raw:
        return 'Hybrid Diesel'
    if mixed and 'petrol' in raw:
        return 'Hybrid Petrol'
    if 'hybrid' in raw or raw == 'h':
        return 'Hybrid Petrol'
    if 'electric' in raw or raw == 'e':
        return 'Electric'
    if 'petrol' in raw or raw == 'p':
        return 'Petrol'
    if 'diesel' in raw or raw == 'd':
        return 'Diesel'
    if raw:
        return 'Other'
    return ''


def normalize_transmission(raw):
    raw = (raw or '').lower().strip()
    if 'semi' in raw or raw == 's':
        return 'Semi-Automatic'
    if 'auto' in raw or raw == 'a':
        return 'Automatic'
    if 'manual' in raw or raw == 'm':
        return 'Manual'
    if raw:
        return 'Other'
    return ''


def normalize_engine_size(raw):
    """Normalise engine size to whole-number cc, e.g. '1800cc'.

    Accepts: '1798', '1798cc', '1798 cc', '1798 CC', '1.8', '1.8L', '1.8l', '2.0L' etc.
    Returns e.g. '1798cc', '1800cc', or '' if not parseable.
    """
    import re as _re
    if not raw:
        return ''
    raw = str(raw).strip()
    # Already numeric cc (optionally suffixed with cc/CC/cm3 etc.)
    m = _re.match(r'^(\d+)\s*(cc|cm3|cm³)?$', raw, _re.IGNORECASE)
    if m:
        return f'{int(m.group(1))}cc'
    # Litre value, e.g. 1.8, 1.8L, 2.0l
    m = _re.match(r'^(\d+\.\d+)\s*(l|litre|liter)?$', raw, _re.IGNORECASE)
    if m:
        return f'{round(float(m.group(1)) * 1000)}cc'
    # Value already has cc somewhere but also has extra text — extract the number
    m = _re.search(r'(\d{3,4})\s*cc', raw, _re.IGNORECASE)
    if m:
        return f'{int(m.group(1))}cc'
    # Fallback: just return as-is so we don't lose info
    return raw


def _image_words(make, model):
    """How a make and model are written in picture titles, as (words to
    search for, a pattern the title must match). Irish records say MERCEDES
    BENZ A SERIES for what everyone else calls a Mercedes-Benz A-Class."""
    make_c, model_c = ' '.join(make.upper().split()), ' '.join(model.upper().split())
    if 'MERCEDES' in make_c:
        letters = re.fullmatch(r'([A-Z]{1,3}) (?:SERIES|CLASS|KLASSE)', model_c)
        if letters:
            x = re.escape(letters.group(1))
            return f'Mercedes-Benz {letters.group(1)}-Class', rf'\b{x}[- ]?(?:class|klasse)\b|\b{x} ?\d{{2,3}}\b'
        make_c = 'MERCEDES-BENZ'
    # Every word of the model, in order, whatever joins them (9-3, Range Rover).
    words = [re.escape(w) for w in re.split(r'[\s\-]+', model_c) if w]
    pattern = r'(?<![a-z0-9])' + r'[\s\-_]*'.join(words) + r'(?![a-z0-9])' if words else None
    return f'{make_c.title()} {model_c.title()}', pattern


def first_reading(car, km):
    """What the clock says on the day the car is added: kept on the car and as
    its first reading, so it counts beside the mileage it was bought at.
    Nothing given, nothing kept. The caller has flushed the car and commits."""
    from datetime import date
    from garagesystem import db
    from garagesystem.models import MileageLog
    if km:
        car.current_mileage = km
        db.session.add(MileageLog(car_id=car.id, mileage=km, date=date.today()))


def change_reading(car, km):
    """The car's mileage changed on its edit page. What the site shows is the
    highest reading logged, so the change has to reach the log: a mistyped
    reading is put right where it stands, and a higher one is a new reading."""
    from garagesystem.models import MileageLog
    was, car.current_mileage = car.current_mileage, km
    if not km or km == was:
        return
    typed = MileageLog.query.filter_by(car_id=car.id, mileage=was, source_event_id=None, source_fuel_id=None,
                                       certificate_event_id=None, is_purchase_mileage=False).first() if was else None
    if typed is not None and km < was:
        typed.mileage = km
    elif km > (car.latest_mileage or 0):
        first_reading(car, km)


# The word that finishes the name of a model known by a letter or a number.
MODEL_WORDS = ('SERIES', 'CLASS')


def whole_model(model, variant):
    """(model, version) with the model's name whole. The register cuts a
    car's description into the two at a space, and not always the same
    space: an A-Class has come back as 'A SERIES' + '180 PROGRESSIVE' and as
    'A' + 'SERIES 180 PROGRESSIVE'. An 'A' is no model to anyone (or to the
    picture search), so a version that opens with the rest of the name
    gives it back. Only for a model that is a letter or number by itself
    ('A', '3', 'CLA'): a Discovery 'SERIES 2' keeps its version."""
    model, variant = (model or '').strip(), (variant or '').strip()
    first, _, rest = variant.partition(' ')
    if model and len(model) <= 3 and model.replace('-', '').isalnum() and first.upper() in MODEL_WORDS:
        return f'{model} {first}', rest.strip()
    return model, variant


def fetch_car_image(make, model, year=None, same_age=False):
    """A picture of this model from Wikimedia Commons, as a thumbnail URL, or
    None. The search there is loose (a Black Series CLK answers "A Series"),
    so a picture is only used when its title names the model; no picture is
    better than one of a different car. Among those, one dated within two
    years of the car is preferred, since models change shape. With same_age
    nothing else will do: used where a stranger is shown the picture as
    their car, and an older shape would look like the wrong car."""
    import requests as _req
    headers = {'User-Agent': 'GarageSystem/1.0 (personal car maintenance app)'}
    words, pattern = _image_words(make or '', model or '')
    if not pattern:
        return None
    named = re.compile(pattern, re.I)

    def _search(query):
        try:
            resp = _req.get(
                'https://commons.wikimedia.org/w/api.php',
                params={
                    'action': 'query',
                    'generator': 'search',
                    'gsrsearch': f'filetype:bitmap {query}',
                    'gsrnamespace': 6,
                    'gsrlimit': 30,
                    'prop': 'imageinfo',
                    'iiprop': 'url|mime',
                    'iiurlwidth': 800,
                    'format': 'json',
                },
                headers=headers,
                timeout=8,
            )
            answer = resp.json()
            if 'error' in answer:
                # Usually "search is currently too busy": no picture this time.
                current_app.logger.info(f"Car picture search for {query!r}: {answer['error'].get('code')}")
            pages = answer.get('query', {}).get('pages', {})
            found = []
            # In the order the search ranked them, not by page id.
            for page in sorted(pages.values(), key=lambda p: p.get('index', 0)):
                ii = page.get('imageinfo', [{}])[0]
                mime = ii.get('mime', '')
                title = str(page.get('title', '')).replace('_', ' ')
                url = ii.get('thumburl') or ii.get('url')
                if url and mime.startswith('image/') and 'svg' not in mime and named.search(title):
                    years = [int(y) for y in re.findall(r'(?<!\d)(?:19[5-9]\d|20[0-4]\d)(?!\d)', title)]
                    found.append((url, years))
            return found
        except Exception:
            return []

    fallback = None
    for query in ([f'{words} {year}'] if year else []) + [words]:
        found = _search(query)
        if year:
            for url, years in found:
                if any(abs(y - int(year)) <= 2 for y in years):
                    return url
        if found and fallback is None:
            fallback = found[0][0]
    return None if (same_age and year) else fallback


def lookup_vehicle_api(registration):
    """
    Dispatch vehicle lookup to the configured provider.
    Returns (data_dict, error_reason, raw_response_text).
    """
    provider = current_app.config.get('VEHICLE_LOOKUP_PROVIDER', 'regcheck')
    if provider == 'vehicledataglobal':
        return _lookup_vehicledataglobal(registration)
    if provider == 'oneauto':
        return _lookup_oneauto(registration)
    return _lookup_regcheck(registration)


def _lookup_oneauto(registration):
    """
    Look up via One Auto API's Vehicle Identity service for Ireland (Cartell
    data): GET /cartell/vehicleidentity/?vehicle_registration_mark=..., key in
    the x-api-key header, answer as {"success": bool, "result": {...}} or
    {"success": false, "error": "..."}.
    Requires ONEAUTOAPI_API_KEY in config. The sandbox host answers every
    registration with the same made-up car.
    Returns (data_dict, error_str, raw_text), or (None, None, None) if unconfigured.
    """
    api_key = current_app.config.get('ONEAUTOAPI_API_KEY', '')
    if not api_key:
        return None, None, None

    base = (current_app.config.get('ONEAUTOAPI_BASE_URL') or 'https://api.oneautoapi.com').rstrip('/')
    reg_clean = registration.upper().replace('-', '').replace(' ', '')
    try:
        response = requests.get(
            f'{base}/cartell/vehicleidentity/',
            params={'vehicle_registration_mark': reg_clean},
            headers={'x-api-key': api_key},
            timeout=15,
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        result = body.get('result') if isinstance(body, dict) else None

        if response.status_code not in (200, 206) or not isinstance(result, dict):
            detail = str(body.get('error') or '') if isinstance(body, dict) else ''
            current_app.logger.warning(
                f'oneauto: HTTP {response.status_code} for {reg_clean}: {detail[:200]}')
            # Their own way of saying "no such vehicle" is an answer; anything
            # else (bad key, no credit, their fault) is not.
            if response.status_code in (200, 404) or 'not found' in detail.lower() or 'no data' in detail.lower():
                return None, 'Vehicle not found by One Auto API', response.text
            return None, f'API returned HTTP {response.status_code}', response.text
        if not (result.get('manufacturer_desc') or result.get('model_desc')):
            return None, 'Vehicle not found by One Auto API', response.text

        def _s(field):
            value = result.get(field)
            return str(value).strip() if value not in (None, '') else ''

        cc = result.get('engine_capacity_cc')
        year = result.get('manufactured_year') or _s('first_registration_date')[:4]
        description = ' '.join(x for x in (_s('manufacturer_desc'), _s('model_desc'), _s('derivative_desc')) if x)
        model, variant = whole_model(_s('model_desc'), _s('derivative_desc'))
        return {
            'make':         _s('manufacturer_desc'),
            'model':        model,
            'variant':      variant,
            'colour':       _s('colour').title(),
            'fuel_type':    _s('fuel_type_desc'),
            'engine_size':  normalize_engine_size(cc) if cc else '',     # 0 for an electric car
            'transmission': _s('transmission_desc'),
            'vin':          _s('vehicle_identification_number').upper(),
            'year':         str(year) if year else '',
            'description':  description,
            'nct_due_date': _s('nct_due_date'),
            'first_registration_date': _s('first_registration_date'),
        }, None, response.text

    except requests.exceptions.Timeout:
        current_app.logger.warning(f'oneauto timed out for {reg_clean}')
        return None, 'One Auto API timed out — try again in a moment.', None
    except requests.exceptions.ConnectionError:
        current_app.logger.warning(f'oneauto connection error for {reg_clean}')
        return None, 'Could not connect to One Auto API.', None
    except Exception as exc:
        current_app.logger.warning(f'oneauto lookup failed for {reg_clean}: {exc}')
        return None, 'One Auto API lookup failed — please fill in the details manually.', None


def _lookup_regcheck(registration):
    """
    Look up via regcheck.org.uk CheckIreland.
    Requires VEHICLE_LOOKUP_USERNAME in config.
    Returns (data_dict, error_str) or (None, None) if unconfigured.
    """
    import xml.etree.ElementTree as ET
    import json as _json

    username = current_app.config.get('VEHICLE_LOOKUP_USERNAME', '')
    if not username:
        return None, None, None

    # Strip spaces/dashes so the plate is clean for the API
    reg_clean = registration.upper().replace('-', '').replace(' ', '')

    url = 'https://www.regcheck.org.uk/api/reg.asmx/CheckIreland'
    try:
        response = requests.get(
            url,
            params={'RegistrationNumber': reg_clean, 'username': username},
            timeout=15,
        )
        current_app.logger.debug(
            f'regcheck response for {reg_clean}: HTTP {response.status_code}\n{response.text[:500]}'
        )
        if response.status_code != 200:
            reason = f'API returned HTTP {response.status_code}'
            current_app.logger.warning(f'regcheck: {reason} for {reg_clean}')
            return None, reason, response.text

        # Response is XML; the vehicle data lives inside <vehicleJson>
        root = ET.fromstring(response.text)
        # Namespace in response is http://regcheck.org.uk (no www, no https, no trailing slash)
        ns_uri = root.tag.split('}')[0].lstrip('{') if root.tag.startswith('{') else ''
        ns_prefix = f'{{{ns_uri}}}' if ns_uri else ''
        json_node = root.find(f'{ns_prefix}vehicleJson')
        if json_node is None or not json_node.text:
            current_app.logger.warning(
                f'regcheck: no vehicleJson for {reg_clean}. Raw response:\n{response.text[:800]}'
            )
            return None, 'Vehicle not found in regcheck database', response.text

        data = _json.loads(json_node.text)
        current_app.logger.debug(f'regcheck parsed JSON for {reg_clean}: {data}')

        # Only bail on an explicit Error string (not StatusCode, which appears on success too)
        if data.get('Error') and not (data.get('MakeDescription') or data.get('Make')):
            error_msg = str(data['Error'])
            current_app.logger.warning(f'regcheck: API error for {reg_clean}: {error_msg}')
            return None, error_msg, response.text

        def _text(field):
            """Extract CurrentTextValue from a nested dict field, or return the field itself."""
            val = data.get(field)
            if isinstance(val, dict):
                return val.get('CurrentTextValue') or val.get('CurrentTypeInfo') or ''
            return val or ''

        return {
            'make':         _text('MakeDescription') or _text('Make'),
            'model':        _text('ModelDescription') or _text('CarModel') or _text('Model'),
            'variant':      data.get('Description', ''),
            'colour':       _text('ColourCurrent'),
            'fuel_type':    _text('FuelType'),
            'engine_size':  normalize_engine_size(_text('EngineSize')),
            'transmission': _text('Transmission'),
            'vin':          (_text('VIN') or _text('VehicleIdentificationNumber')).strip().upper(),
            'year':         data.get('RegistrationYear') or data.get('YearOfManufacture'),
            'description':  data.get('Description', ''),
        }, None, response.text

    except requests.exceptions.Timeout:
        current_app.logger.warning(f'regcheck timed out for {reg_clean}')
        return None, 'regcheck timed out — the service may be slow. Try again in a moment.', None
    except requests.exceptions.ConnectionError:
        current_app.logger.warning(f'regcheck connection error for {reg_clean}')
        return None, 'Could not connect to regcheck — check your internet connection.', None
    except Exception as exc:
        current_app.logger.warning(f'regcheck lookup failed for {reg_clean}: {exc}')
        return None, 'regcheck lookup failed — please fill in the details manually.', None


def _lookup_vehicledataglobal(registration):
    """
    Look up via vehicledataglobal.com ROI endpoint.
    Requires VEHICLEDATAGLOBAL_API_KEY in config.
    Returns (data_dict, error_str) or (None, None) if unconfigured.
    """
    import json as _json

    api_key = current_app.config.get('VEHICLEDATAGLOBAL_API_KEY', '')
    if not api_key:
        return None, None, None

    endpoint = current_app.config.get(
        'VEHICLEDATAGLOBAL_ENDPOINT',
        'https://ireland.vehicledataglobal.com/api/datapackage/VehicleData',
    )
    package = current_app.config.get('VEHICLEDATAGLOBAL_PACKAGE', 'VehicleAndMotTests')
    reg_clean = registration.upper().replace('-', '').replace(' ', '')

    try:
        response = requests.get(
            endpoint,
            params={'packageName': package, 'vrm': reg_clean},
            headers={'Authorization': f'Bearer {api_key}'},
            timeout=15,
        )
        current_app.logger.debug(
            f'VDG response for {reg_clean}: HTTP {response.status_code}\n{response.text[:800]}'
        )
        if response.status_code != 200:
            return None, f'API returned HTTP {response.status_code}', response.text

        data = _json.loads(response.text)

        resp_info = data.get('ResponseInformation') or data.get('responseInformation') or {}
        is_success = resp_info.get('IsSuccessStatusCode') or resp_info.get('isSuccessStatusCode')
        if not is_success:
            msg = (resp_info.get('StatusMessage') or resp_info.get('statusMessage') or 'Unknown error')
            current_app.logger.warning(f'VDG error for {reg_clean}: {msg}')
            # Translate known VDG status codes into actionable messages
            msg_upper = msg.upper()
            if 'SANDBOXVALIDATIONFAILURE' in msg_upper:
                msg = ('VehicleDataGlobal: plate format not recognised — '
                       'try switching to regcheck in Settings for this plate.')
            elif 'NORECORDFOUND' in msg_upper or 'NO RECORD' in msg_upper:
                msg = 'VehicleDataGlobal: no record found for this plate.'
            elif 'UNAUTHORISED' in msg_upper or 'UNAUTHORIZED' in msg_upper:
                msg = 'VehicleDataGlobal: invalid API key — check Settings.'
            return None, msg, response.text

        # PHP class: UkvdResponse.$results -> LookupResults.$roiVehicleDetails
        # Try both camelCase and PascalCase variants
        lookup = (
            data.get('results')
            or data.get('Results')
            or data.get('LookupResults')
            or data.get('lookupResults')
            or {}
        )
        details = (
            lookup.get('roiVehicleDetails')
            or lookup.get('RoiVehicleDetails')
            or data.get('roiVehicleDetails')
            or data.get('RoiVehicleDetails')
        )

        if not details:
            current_app.logger.warning(
                f'VDG: no RoiVehicleDetails for {reg_clean}. Top-level keys: {list(data.keys())}'
                + (f', results keys: {list(lookup.keys())}' if lookup else '')
            )
            return None, 'Vehicle not found in VehicleDataGlobal database', response.text

        current_app.logger.debug(f'VDG details for {reg_clean}: {details}')

        # statusMessage of 'NOT ENABLED' means the package doesn't include this data item
        status_msg = (details.get('StatusMessage') or details.get('statusMessage') or '').upper()
        if 'NOT ENABLED' in status_msg or details.get('StatusCode', 0) in (1, '1'):
            current_app.logger.warning(f'VDG: data item not enabled for {reg_clean}: {status_msg}')
            return None, f'VehicleDataGlobal: {details.get("StatusMessage", "feature not enabled for this package")}', response.text

        def _vdg(field):
            """Return field value, treating 'Not Enabled' / 'NOT ENABLED' as empty."""
            val = (details.get(field) or '').strip()
            return '' if val.upper() in ('NOT ENABLED', 'NOT_ENABLED', 'NOTENABLED') else val

        year = _vdg('BuildYear')
        if not year:
            dofr = _vdg('DateOfFirstRegistration')
            year = dofr[:4] if dofr else ''

        base_model = _vdg('Model')
        description = _vdg('Description')

        return {
            'make':         _vdg('Make'),
            'model':        base_model,
            'variant':      description,   # full trim line e.g. "1.8T VECTOR CONVERTIBLE 2DR"
            'colour':       _vdg('Colour'),
            'fuel_type':    _vdg('FuelType'),
            'engine_size':  normalize_engine_size(_vdg('EngineCapacity')),
            'transmission': _vdg('Transmission'),
            'year':         year,
            'description':  description,
            'vin':          _vdg('Vin'),
        }, None, response.text

    except requests.exceptions.ConnectionError:
        current_app.logger.warning(f'VDG lookup: could not connect to {endpoint} for {reg_clean}')
        return None, 'Could not connect to VehicleDataGlobal — check the endpoint URL in Settings.', None
    except requests.exceptions.Timeout:
        current_app.logger.warning(f'VDG timed out for {reg_clean}')
        return None, 'VehicleDataGlobal timed out — try again in a moment.', None
    except Exception as exc:
        current_app.logger.warning(f'VDG lookup failed for {reg_clean}: {exc}')
        return None, 'VehicleDataGlobal lookup failed — please fill in the details manually.', None
