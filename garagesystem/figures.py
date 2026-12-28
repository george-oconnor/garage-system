"""What the Selling Analytics and Car Analytics pages draw. Worked out from
what the site already records; nothing here is charged for. Amounts are in
cents. The money itself is garagesystem/finance.py."""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func

from garagesystem import db
from garagesystem.models import Car, CarReport, Garage, Purchase, ServiceEvent, User, VehicleLookup

TOP = 8                                          # rows in each "most common" list
AGES = ((3, 'Under 3 years'), (6, '3 to 5 years'), (11, '6 to 10 years'), (21, '11 to 20 years'), (None, 'Over 20 years'))
NOT_KNOWN = 'Not known'


def _count(model, *where):
    return db.session.query(func.count(model.id)).filter(*where).scalar() or 0


def _month(when):
    return when.year, when.month


# ── Selling ─────────────────────────────────────────────────

def _names():
    from garagesystem import quick
    from garagesystem.cars import reports
    return {**{k: v.name for k, v in reports.KINDS.items()}, **{k: v.name for k, v in quick.KINDS.items()},
            'model_value': 'Valuation by model'}


def _latest_sales(limit=12):
    """The newest card payments with live keys, refunded ones too."""
    names = _names()
    rows = Purchase.query.filter(Purchase.live.is_(True), Purchase.amount_cents > 0,
                                 Purchase.status.in_(('paid', 'held', 'delivered', 'refunded', 'refund_due')))
    out = []
    for p in rows.order_by(Purchase.date_added.desc(), Purchase.id.desc()).limit(limit):
        who = db.session.get(User, p.user_id) if p.user_id else None
        out.append({'sale': p, 'title': names.get(p.kind, p.kind), 'car': db.session.get(Car, p.car_id) if p.car_id else None,
                    'who': who.display_name if who else p.email or ''})
    return out


def _latest_reports(limit=12):
    """The newest reports ordered from One Auto, whoever paid."""
    names = _names()
    return [{'report': r, 'title': names.get(r.kind, r.kind), 'car': db.session.get(Car, r.car_id),
             'who': db.session.get(User, r.user_id) if r.user_id else None}
            for r in CarReport.query.order_by(CarReport.date_added.desc(), CarReport.id.desc()).limit(limit)]


def selling(now=None):
    """Everything the Selling Analytics page draws. Sales are counted as on
    the Finance page: live payments whose money has not gone back."""
    from garagesystem import finance
    now = now or datetime.utcnow()
    money = finance.summary(now)
    went_back = Counter(_month(when) for (when,) in db.session.query(Purchase.date_added).filter(
        Purchase.live.is_(True), Purchase.status.in_(('refunded', 'refund_due'))))

    def row(period, refunded):
        reports = period['income'] - period['memberships']
        return {'start': period['start'], 'sales': period['sales'], 'income': reports, 'customers': period['customers'],
                'average': round(reports / period['sales']) if period['sales'] else None, 'refunded': refunded,
                'memberships': period['memberships'], 'in_app': period['in_app'], 'apple': period['apple']}

    return {
        'now': now,
        'months': [row(m, went_back[_month(m['start'])]) for m in money['months']],
        'ever': row(money['ever'], sum(went_back.values())),
        'products': money['products'], 'members': money['members'], 'customers': money['each']['customers'],
        'app': money['app'],
        'owed': _count(Purchase, Purchase.status == 'refund_due'),
        'held': _count(Purchase, Purchase.status == 'held', Purchase.live.is_(True)),
        'sold': _latest_sales(), 'ordered': _latest_reports(),
        'failed': _count(CarReport, CarReport.status == 'failed'),
    }


# ── Cars ────────────────────────────────────────────────────

def _share(rows, total):
    """[(name, how many)] with each one's part of the whole, for its bar."""
    return [{'name': name, 'count': n, 'percent': round(100 * n / total) if total else 0} for name, n in rows]


def _tally(values):
    """How many of each, most first, whatever the capitals: 'FORD' and 'Ford'
    are one make, under the spelling that isn't all capitals."""
    from garagesystem.cars.status import tidy_caps
    counts, spelt = Counter(), {}
    for value in values:
        value = ' '.join((value or '').split())
        key = value.upper()
        counts[key] += 1
        if key not in spelt or spelt[key].isupper():
            spelt[key] = value
    return [(tidy_caps(spelt[key]) or NOT_KNOWN, n) for key, n in sorted(counts.items(), key=lambda kn: (not kn[0], -kn[1], kn[0]))]


def _ages(years, this_year):
    found = Counter()
    for year in years:
        age = this_year - year if year else None
        found[NOT_KNOWN if age is None else next(name for under, name in AGES if under is None or age < under)] += 1
    return [(name, found[name]) for name in [name for _, name in AGES] + [NOT_KNOWN] if found[name]]


def _lookups(now):
    """Plate and VIN lookups, and cars added, month by month: this month
    always, an earlier one only if something happened in it."""
    from garagesystem.finance import _months
    out = []
    for start, end in _months(now):
        within = VehicleLookup.date_added >= start, VehicleLookup.date_added < end
        row = {'start': start, 'made': _count(VehicleLookup, *within),
               'paid': _count(VehicleLookup, *within, VehicleLookup.charged.is_(True)),
               'missed': _count(VehicleLookup, *within, VehicleLookup.success.is_(False)),
               'cars': _count(Car, Car.watching.is_(False), Car.date_added >= start, Car.date_added < end)}
        if not out or row['made'] or row['cars']:
            out.append(row)
    return out


def cars(now=None):
    """Everything the Car Analytics page draws. A car somebody is only
    looking at (Car.watching) isn't one of the garage's, so it is counted apart."""
    from garagesystem.cars import lookup
    from garagesystem.settings import stock_photos
    now = now or datetime.utcnow()
    week = now - timedelta(days=7)
    kept = db.session.query(Car.garage_id, Car.make, Car.model, Car.year, Car.fuel_type).filter(Car.watching.is_(False)).all()
    total, garages = len(kept), len({c.garage_id for c in kept})
    logged = db.session.query(ServiceEvent.event_type).join(Car, Car.id == ServiceEvent.car_id).filter(Car.watching.is_(False))
    kinds = [kind for (kind,) in logged]
    makes, models = _tally(c.make for c in kept), _tally(f'{c.make} {c.model}' for c in kept)
    return {
        'now': now, 'total': total, 'garages': garages, 'all_garages': _count(Garage),
        'new': _count(Car, Car.watching.is_(False), Car.date_added >= week), 'watching': _count(Car, Car.watching.is_(True)),
        'each': total / garages if garages else None,
        'events': len(kinds), 'new_events': logged.filter(ServiceEvent.date_added >= week).count(),
        'events_each': len(kinds) / total if total else None,
        'makes': _share(makes[:TOP], total), 'makes_in_all': len(makes),
        'models': _share(models[:TOP], total), 'models_in_all': len(models),
        'fuels': _share(_tally(c.fuel_type for c in kept), total), 'ages': _share(_ages([c.year for c in kept], now.year), total),
        'kinds': _share(_tally(kinds)[:TOP], len(kinds)),
        'lookups': _lookups(now), 'visitors_today': lookup.visitor_lookups_today(now), 'visitor_cap': lookup.visitor_daily_cap(),
        'stock_photos': stock_photos(now),
    }
