"""The Finance page: what came in, what the data cost, and what is left.

Worked out from what the site already records, nothing more:

  income   card payments for reports (Purchase), live ones only
  spend    what One Auto charged: reports on a car (CarReport), and the
           lookups, photos and things sold without a car that
           settings.other_spend adds up
           and the payments Stripe took for memberships (MembershipPayment)
  apple    Apple's commission on what was sold in the phone app
           (garagesystem/apple.py), at APPLE_COMMISSION_PERCENT
  fees     what Stripe kept from each payment, read from Stripe by
           catch_up; one not read yet is estimated at Stripe's standard
           rate for European cards. A refunded payment's fee still counts:
           Stripe keeps it.
"""
import json
from datetime import datetime

from flask import current_app
from sqlalchemy import func

from garagesystem import db
from garagesystem.models import CarReport, Garage, GarageMember, MembershipPayment, PlanFetch, Purchase, User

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


def catch_up(limit=25, memberships_too=True):
    """Read from Stripe what isn't recorded yet. Returns (fees read, new
    membership payments). Never raises: the page is drawn either way."""
    from garagesystem import memberships, payments
    try:
        fees = payments.record_fees(limit)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('finance: fees not read')
        fees = 0
    return fees, (memberships.record_all_payments() if memberships_too else 0)


def _per(cents, people):
    return round(cents / people) if people else None


def summary(now=None):
    """Everything the Finance page draws. Amounts are in cents."""
    from garagesystem import apple, memberships, quick, settings, tiers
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

    def fee(p):
        """Stripe's fee, and whether it is only an estimate."""
        return (p.fee_cents, False) if p.fee_cents is not None else (card_fee(p.amount_cents), True)

    # Refunded payments bring nothing in, but Stripe keeps its fee on them.
    lost = Purchase.query.filter(Purchase.live.is_(True), Purchase.status.in_(('refunded', 'refund_due')),
                                 Purchase.fee_cents.isnot(None)).all()
    dues = MembershipPayment.query.filter(MembershipPayment.live.is_(True), MembershipPayment.amount_cents > 0).all()
    owner_of = dict(db.session.query(GarageMember.garage_id, GarageMember.user_id).filter(GarageMember.role == 'owner').all())

    def member(d):
        return f'u{owner_of[d.garage_id]}' if d.garage_id in owner_of else f'g{d.garage_id or d.id}'

    first_bought = {}
    for when, key in sorted([(p.date_added, who(p)) for p in sales] + [(d.paid_at, member(d)) for d in dues]):
        first_bought.setdefault(key, when)

    def period(start=None, end=None):
        def within(when):
            return (start is None or when >= start) and (end is None or when < end)

        def between(column):
            return [c for c in (column >= start if start is not None else None, column < end if end is not None else None)
                    if c is not None]

        def total(column, when):
            return db.session.query(func.coalesce(func.sum(column), 0)).filter(*between(when)).scalar() or 0

        sold = [p for p in sales if within(p.date_added)]
        paid = [d for d in dues if within(d.paid_at)]
        fee_rows = [fee(x) for x in sold + paid]
        subs = sum(d.amount_cents for d in paid)
        income = sum(p.amount_cents for p in sold) + subs
        fees = sum(f for f, _ in fee_rows) + sum(p.fee_cents for p in lost if within(p.date_added))
        others = settings.other_spend(start, end)
        spend = total(CarReport.cost_cents, CarReport.date_added) + sum(row['cents'] for row in others)
        sold_cost = sum(cost(p) for p in sold)
        given = sum(row['cents'] for row in others if row['title'] in GIVEN)
        plans = total(PlanFetch.cost_cents, PlanFetch.date_added)
        accounts = db.session.query(func.count(User.id)).filter(*between(User.date_added)).scalar() or 0
        customers = sum(1 for when in first_bought.values() if within(when))
        # What was sold in the phone app, and Apple's commission on it (garagesystem/apple.py).
        in_app = sum(x.amount_cents for x in sold + paid if x.channel == apple.IOS)
        cut = apple.commission(in_app)
        return {
            'start': start, 'income': income, 'spend': spend, 'fees': fees, 'left': income - spend - fees - cut,
            'in_app': in_app, 'apple': cut,
            'fees_guessed': any(guessed for _, guessed in fee_rows), 'memberships': subs,
            'sales': len(sold), 'accounts': accounts, 'customers': customers,
            'per_account': _per(given, accounts), 'per_customer': _per(given, customers),
            'where': [('Sold to customers', sold_cost), ('Free lookups and photos', given), ('Nightly plan fetches', plans),
                      ('Admin and test orders', max(spend - sold_cost - given - plans, 0))],
        }

    products, month = {}, datetime(now.year, now.month, 1)
    def cut_of(x):
        return apple.commission(x.amount_cents) if x.channel == apple.IOS else 0

    for p in sales:
        row = products.setdefault(p.kind, {'sold': 0, 'month': 0, 'income': 0, 'cost': 0, 'fees': 0})
        row['sold'] += 1
        row['month'] += p.date_added >= month
        row['income'] += p.amount_cents
        row['cost'] += cost(p)
        row['fees'] += fee(p)[0] + cut_of(p)
    if dues:
        # What a membership costs in data is what is fetched for it each night.
        products['membership'] = {'sold': len(dues), 'month': sum(d.paid_at >= month for d in dues), 'income': sum(d.amount_cents for d in dues),
                                  'fees': sum(fee(d)[0] + cut_of(d) for d in dues),
                                  'cost': db.session.query(func.coalesce(func.sum(PlanFetch.cost_cents), 0)).scalar() or 0}
    names = {**{k: v.name for k, v in reports.KINDS.items()}, **{k: v.name for k, v in quick.KINDS.items()},
             'model_value': 'Valuation by model', 'membership': 'Membership payments'}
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
        # Shown once there is anything of the app's to show.
        'app': {'percent': apple.percent(), **apple.standing()},
    }
