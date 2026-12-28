"""The Finance page: income against what the data cost, and what a new
account and a new customer cost to bring in."""
import json
from datetime import datetime

from garagesystem import db as _db, finance
from garagesystem.models import Car, CarReport, MembershipPayment, PlanFetch, Purchase, StockPhoto, VehicleLookup
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login


def _fill(user):
    now = datetime(2026, 12, 24, 12)
    nov = datetime(2026, 11, 10)
    car = Car(garage_id=user.garage.id, registration='251D561', make='Nissan', model='Juke', year=2025)
    _db.session.add(car)
    _db.session.flush()
    sold = CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84, date_added=now)
    free = CarReport(car_id=car.id, user_id=user.id, kind='history', status='ready', cost_cents=1440, date_added=now)   # an admin's own
    nightly = CarReport(car_id=car.id, kind='valuation', status='ready', cost_cents=84, date_added=now)
    old = CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84, date_added=nov)
    _db.session.add_all([sold, free, nightly, old])
    _db.session.flush()
    _db.session.add_all([
        PlanFetch(garage_id=user.garage.id, registration='251D561', kind='valuation', cost_cents=84, date_added=now),
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=True, report_id=sold.id, date_added=now),
        Purchase(email='a@example.com', kind='vin_decode', amount_cents=199, status='delivered', live=True, token='t1', date_added=now,
                 details=json.dumps({'cost_cents': 54})),
        Purchase(email='b@example.com', kind='history', amount_cents=1999, status='held', live=True, token='t2', date_added=now),
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=True, report_id=old.id, date_added=nov),
        Purchase(email='c@example.com', kind='valuation', amount_cents=299, status='refunded', live=True, date_added=now),    # money went back
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=False, date_added=now),        # a test card
        VehicleLookup(registration='A1', provider='oneauto', success=True, charged=True, date_added=now),
        VehicleLookup(registration='A2', provider='oneauto', success=True, charged=True, date_added=now),
        StockPhoto(key='a', url='https://img.example/a', issued_at=now),
    ])
    user.date_added = nov
    _db.session.commit()
    return now


def test_the_figures_set_income_against_what_the_data_cost(app, user):
    now = _fill(user)
    create_user_with_garage('New', 'new@example.com', 'x', verified=True).date_added = now
    _db.session.commit()
    found = finance.summary(now)
    this, last, ever = found['months'][0], found['months'][1], found['ever']
    assert [m['start'].month for m in found['months']] == [12, 11]          # the empty months before are left out
    # December: three sales, one of them not collected yet; the refund and the test card are not income
    assert (this['sales'], this['income']) == (3, 299 + 199 + 1999)
    assert this['fees'] == (4 + 25) + (3 + 25) + (30 + 25)
    assert this['spend'] == 84 + 1440 + 84 + 54 + 18 + 18 + 18
    assert this['left'] == this['income'] - this['spend'] - this['fees']
    assert dict(this['where']) == {'Sold to customers': 84 + 54, 'Free lookups and photos': 54, 'Nightly plan fetches': 84,
                                   'Admin and test orders': 1440}
    # One account made in December and two people who paid for the first time: the free spend is shared out
    assert (this['accounts'], this['customers'], this['per_account'], this['per_customer']) == (1, 2, 54, 27)
    assert (last['income'], last['spend'], last['accounts'], last['customers'], last['per_account']) == (299, 84, 1, 1, 0)
    assert (ever['income'], ever['customers'], ever['accounts']) == (299 * 2 + 199 + 1999, 3, 2)
    by_name = {p['name']: p for p in found['products']}
    assert (by_name['Valuation']['sold'], by_name['Valuation']['income'], by_name['Valuation']['cost']) == (2, 598, 168)
    assert by_name['VIN Decoder']['left'] == 199 - 54 - 28 and by_name['VIN Decoder']['each'] == 117
    assert found['each'] == {'income': round(ever['income'] / 3), 'spend': round(ever['spend'] / 2), 'customers': 3, 'accounts': 2}
    assert found['members'] == {'paying': 0, 'monthly': 0}


def test_the_page_is_for_administrators(app, client, user):
    _fill(user)
    page = client.get('/settings/finance').get_data(as_text=True)
    for words in ('<h1>Finance Overview</h1>', 'Month By Month', 'What One Auto Charged For', 'Where One Auto Went', 'Per Person', 'VIN Decoder', 'In all'):
        assert words in page, words
    assert 'href="/settings/finance"' in client.get('/settings').get_data(as_text=True)
    other = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True)
    _db.session.commit()
    assert login(app.test_client(), other).get('/settings/finance').status_code == 403
    assert app.test_client().get('/settings/finance').status_code == 302


def test_an_empty_site_has_a_page_too(app, client):
    page = client.get('/settings/finance').get_data(as_text=True)
    assert 'Nothing yet' in page and '€0.00' in page


def test_stripes_own_fees_and_membership_payments_are_counted(app, user):
    now = _fill(user)
    sale = Purchase.query.filter_by(kind='vin_decode').one()
    sale.fee_cents = 31                                     # read from Stripe: not the estimate of 28
    refunded = Purchase.query.filter_by(status='refunded').one()
    refunded.fee_cents = 29                                 # Stripe keeps its fee on a refund
    _db.session.add_all([
        MembershipPayment(garage_id=user.garage.id, stripe_charge_id='ch_1', amount_cents=799, fee_cents=37, tier='plus', live=True, paid_at=now),
        MembershipPayment(garage_id=user.garage.id, stripe_charge_id='ch_0', amount_cents=799, fee_cents=37, tier='plus', live=True,
                          paid_at=datetime(2026, 11, 24)),
        MembershipPayment(garage_id=user.garage.id, stripe_charge_id='ch_t', amount_cents=799, fee_cents=0, tier='plus', live=False, paid_at=now),
        MembershipPayment(garage_id=user.garage.id, stripe_charge_id='ch_r', amount_cents=0, fee_cents=37, tier='plus', live=True, paid_at=now),
    ])
    _db.session.commit()
    found = finance.summary(now)
    this, last = found['months'][0], found['months'][1]
    assert (this['income'], this['memberships'], this['sales']) == (299 + 199 + 1999 + 799, 799, 3)
    assert this['fees'] == (4 + 25) + 31 + (30 + 25) + 37 + 29 and this['fees_guessed'] is True
    assert (last['income'], last['memberships']) == (299 + 799, 799)
    # The member already bought a valuation in November, so they are not a new customer again
    assert (this['customers'], last['customers']) == (2, 1)
    dues = {p['name']: p for p in found['products']}['Membership payments']
    assert (dues['sold'], dues['income'], dues['fees'], dues['cost']) == (2, 1598, 74, 84)
    assert {p['name']: p for p in found['products']}['VIN Decoder']['fees'] == 31


class Bank:
    """Stands in for the two things read from Stripe: a payment with its fee, and a customer's charges."""
    def __init__(self):
        self.calls, self.fees, self.charges = [], {}, []

    def request(self, method, url, params=None, data=None, auth=None, headers=None, timeout=None):
        from garagesystem import payments
        from tests.test_reports import Answer
        path = url.replace(payments.API, '')
        self.calls.append((method, path, list(params or []), auth[0]))
        if path.startswith('/payment_intents/'):
            fee = self.fees.get(path.rsplit('/', 1)[1])
            return Answer({'id': path.rsplit('/', 1)[1], 'latest_charge': {'id': 'ch_x', 'balance_transaction': {'fee': fee} if fee is not None else None}})
        if path == '/charges':
            return Answer({'data': self.charges})
        raise AssertionError(f'unexpected call to Stripe: {method} {path}')


def test_fees_and_membership_payments_are_read_from_stripe(app, user, monkeypatch):
    from garagesystem import memberships, payments
    app.config.update(STRIPE_LIVE_SECRET_KEY='sk_live_x', STRIPE_TEST_SECRET_KEY='sk_test_x')
    bank = Bank()
    monkeypatch.setattr(payments.requests, 'request', bank.request)
    now = _fill(user)
    for n, p in enumerate(Purchase.query.order_by(Purchase.id).all()):
        p.stripe_payment_intent = f'pi_{n}'
    _db.session.commit()
    bank.fees = {'pi_0': 29, 'pi_1': 31, 'pi_4': 29, 'pi_5': 0}            # pi_2 and pi_3 not settled yet
    assert finance.catch_up() == (4, 0)
    assert [p.fee_cents for p in Purchase.query.order_by(Purchase.id).all()] == [29, 31, None, None, 29, 0]
    # Each was asked for with the keys it was paid with: the test card's on the test side
    assert {path: key for _, path, _, key in bank.calls}['/payment_intents/pi_5'] == 'sk_test_x'
    assert {path: key for _, path, _, key in bank.calls}['/payment_intents/pi_0'] == 'sk_live_x'
    bank.fees.update(pi_2=55, pi_3=29)
    assert finance.catch_up(memberships_too=False) == (2, 0) and finance.catch_up() == (0, 0)
    this = finance.summary(now)['months'][0]
    assert this['fees'] == 29 + 31 + 55 + 29 and this['fees_guessed'] is False       # the refunded one's 29 is still paid

    # A garage's membership payments: each charge once, with its fee, less what was refunded
    garage = user.garage
    garage.stripe_customer_id, garage.stripe_live, garage.tier = 'cus_1', True, 'plus'
    _db.session.commit()
    when = int(datetime(2026, 12, 20, 9).timestamp())
    bank.charges = [
        {'id': 'ch_1', 'status': 'succeeded', 'amount': 799, 'amount_refunded': 0, 'created': when, 'balance_transaction': {'fee': 37}},
        {'id': 'ch_2', 'status': 'succeeded', 'amount': 799, 'amount_refunded': 799, 'created': when, 'balance_transaction': {'fee': 37}},
        {'id': 'ch_3', 'status': 'failed', 'amount': 799, 'created': when, 'balance_transaction': None},
    ]
    assert memberships.record_payments(garage) == 2 and memberships.record_payments(garage) == 0
    kept = {m.stripe_charge_id: (m.amount_cents, m.fee_cents, m.tier, m.live) for m in MembershipPayment.query.all()}
    assert kept == {'ch_1': (799, 37, 'plus', True), 'ch_2': (0, 37, 'plus', True)}
    asked = [c for c in bank.calls if c[1] == '/charges'][0]
    assert ('customer', 'cus_1') in asked[2] and ('expand[]', 'data.balance_transaction') in asked[2] and asked[3] == 'sk_live_x'
    assert finance.catch_up() == (0, 0)
    assert finance.summary(now)['months'][0]['memberships'] == 799


def test_stripe_being_down_does_not_stop_the_page(app, client, user, monkeypatch):
    from garagesystem import payments
    app.config.update(STRIPE_LIVE_SECRET_KEY='sk_live_x')
    _fill(user)
    Purchase.query.filter_by(kind='vin_decode').one().stripe_payment_intent = 'pi_1'
    user.garage.stripe_customer_id, user.garage.stripe_live = 'cus_1', True
    _db.session.commit()

    def down(*a, **k):
        raise payments.requests.ConnectionError('no')
    monkeypatch.setattr(payments.requests, 'request', down)
    assert finance.catch_up() == (0, 0)
    assert '<h1>Finance Overview</h1>' in client.get('/settings/finance').get_data(as_text=True)
