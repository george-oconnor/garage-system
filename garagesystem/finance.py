"""The Finance page: what came in, what the data cost, and what is left.

Worked out from what the site already records, nothing more:

  income   card payments for reports (Purchase), live ones only
  spend    what One Auto charged: reports on a car (CarReport), and the
           lookups, photos and things sold without a car that
           settings.other_spend adds up
  fees     Stripe's, which the site doesn't record, so they are estimated
           at its standard rate for European cards

Membership payments are taken by Stripe on its own schedule and are not
recorded here, so they are shown as what the current memberships bring in
a month, apart from the income.
"""
import json
from datetime import datetime

from sqlalchemy import func

from garagesystem import db
from garagesystem.models import CarReport, Garage, PlanFetch, Purchase, User

CARD_PERCENT, CARD_FIXED_CENTS = 1.5, 25         # Stripe, standard European cards
PAID = ('delivered', 'held')                     # the money is taken and has not gone back
GIVEN = ('Plate lookups', 'VIN lookups', 'Stock photos')   # spent to bring people in
MONTHS = 6


def card_fee(amount_cents):
    return round(amount_cents * CARD_PERCENT / 100) + CARD_FIXED_CENTS if amount_cents else 0


def _months(now, back=MONTHS):
    """[(first moment, first moment of the next)], this month first."""
    year, month, out = now.year, now.month, []
    for _ in range(back):
        nxt = (year + 1, 1) if month == 12 else (year, month + 1)
        out.append((datetime(year, month, 1), datetime(*nxt, 1)))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return out


def _quick_cost(purchase):
    try:
        return int((json.loads(purchase.details or '{}') or {}).get('cost_cents') or 0)
    except (ValueError, TypeError):
        return 0


def _per(cents, people):
    return round(cents / people) if people else None


def summary(now=None):
    """Everything the Finance page draws. Amounts are in cents."""
    from garagesystem import memberships, quick, settings, tiers
    from garagesystem.cars import reports
    now = now or datetime.utcnow()

    sales = Purchase.query.filter(Purchase.live.is_(True), Purchase.amount_cents > 0, Purchase.status.in_(PAID)).all()
    cost_of = dict(db.session.query(CarReport.id, CarReport.cost_cents)
                   .filter(CarReport.id.in_([p.report_id for p in sales if p.report_id])).all()) if sales else {}

    def cost(p):
        """What One Auto charged for the thing this payment bought."""
        return _quick_cost(p) if p.kind in quick.KINDS else cost_of.get(p.report_id, 0)

    def who(p):
        return f'u{p.user_id}' if p.user_id else (p.email or f'p{p.id}')

    first_bought = {}
    for p in sorted(sales, key=lambda p: p.date_added):
        first_bought.setdefault(who(p), p.date_added)

    def period(start=None, end=None):
        def within(when):
            return (start is None or when >= start) and (end is None or when < end)

        def between(column):
            return [c for c in (column >= start if start is not None else None, column < end if end is not None else None)
                    if c is not None]

        def total(column, when):
            return db.session.query(func.coalesce(func.sum(column), 0)).filter(*between(when)).scalar() or 0

        sold = [p for p in sales if within(p.date_added)]
        income, fees = sum(p.amount_cents for p in sold), sum(card_fee(p.amount_cents) for p in sold)
        others = settings.other_spend(start, end)
        spend = total(CarReport.cost_cents, CarReport.date_added) + sum(row['cents'] for row in others)
        sold_cost = sum(cost(p) for p in sold)
        given = sum(row['cents'] for row in others if row['title'] in GIVEN)
        plans = total(PlanFetch.cost_cents, PlanFetch.date_added)
        accounts = db.session.query(func.count(User.id)).filter(*between(User.date_added)).scalar() or 0
        customers = sum(1 for when in first_bought.values() if within(when))
        return {
            'start': start, 'income': income, 'spend': spend, 'fees': fees, 'left': income - spend - fees,
            'sales': len(sold), 'accounts': accounts, 'customers': customers,
            'per_account': _per(given, accounts), 'per_customer': _per(given, customers),
            'where': [('Sold to customers', sold_cost), ('Free lookups and photos', given), ('Nightly plan fetches', plans),
                      ('Admin and test orders', max(spend - sold_cost - given - plans, 0))],
        }

    products = {}
    for p in sales:
        row = products.setdefault(p.kind, {'sold': 0, 'income': 0, 'cost': 0, 'fees': 0})
        row['sold'] += 1
        row['income'] += p.amount_cents
        row['cost'] += cost(p)
        row['fees'] += card_fee(p.amount_cents)
    names = {**{k: v.name for k, v in reports.KINDS.items()}, **{k: v.name for k, v in quick.KINDS.items()},
             'model_value': 'Valuation by model'}
    products = sorted(({'name': names.get(kind, kind), **row, 'left': row['income'] - row['cost'] - row['fees'],
                        'each': _per(row['income'] - row['cost'] - row['fees'], row['sold'])}
                       for kind, row in products.items()), key=lambda r: -r['income'])

    members = [g for g in Garage.query.filter(Garage.stripe_subscription_id.isnot(None)).all() if memberships.has_membership(g)]
    monthly = 0
    for g in members:
        tier = tiers.TIERS.get(g.tier)
        if tier is not None:
            monthly += round(tier.year_cents / 12) if g.sub_interval == 'year' else tier.month_cents

    ever = period()
    everyone = db.session.query(func.count(User.id)).scalar() or 0
    months = [period(start, end) for start, end in _months(now)]
    # This month always; an earlier one only if something happened in it.
    months = [m for i, m in enumerate(months) if i == 0 or m['income'] or m['spend'] or m['accounts']]
    return {
        'now': now, 'months': months, 'ever': ever,
        'where': [(title, cents, all_time) for (title, cents), (_, all_time) in zip(months[0]['where'], ever['where'])],
        'products': products, 'members': {'paying': len(members), 'monthly': monthly},
        'each': {'income': _per(ever['income'], len(first_bought)), 'spend': _per(ever['spend'], everyone),
                 'customers': len(first_bought), 'accounts': everyone},
        'card_percent': CARD_PERCENT, 'card_fixed': CARD_FIXED_CENTS,
    }
