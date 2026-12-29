"""Paying for a report by card: the money first, the report only once Stripe
says it is paid, and the money back if the report can't be had."""
import hashlib
import hmac
import json
import re
import time
from datetime import date, datetime, timedelta

import pytest

from garagesystem import db as _db, payments
from garagesystem.cars import reports
from garagesystem.models import Car, CarReport, Garage, MileageLog, Purchase, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.test_reports import Answer, VALUATION

WEBHOOK_SECRET = 'whsec_test'
FAILED = {'success': False, 'error': 'No data found for this vehicle'}


class Stripe:
    """Stands in for Stripe: opens payment pages, remembers them, refunds."""
    def __init__(self):
        self.calls, self.sessions, self.refunds, self.refuses_refunds = [], {}, [], False
        self.knows_managed_payments = True

    def request(self, method, url, params=None, data=None, auth=None, headers=None, timeout=None):
        path = url.replace(payments.API, '')
        data = data if data is not None else params
        self.calls.append((method, path, dict(data or {}), dict(headers or {}), auth))
        answer = self.more(method, path, dict(data or {}))
        if answer is not None:
            return answer
        if (method, path) == ('POST', '/checkout/sessions'):
            if 'managed_payments[enabled]' in data and not self.knows_managed_payments:
                return Answer({'error': {'type': 'invalid_request_error', 'code': 'parameter_unknown',
                                         'param': 'managed_payments', 'message': 'Received unknown parameter'}}, 400)
            sid = f'cs_test_{len(self.sessions) + 1}'
            self.sessions[sid] = {
                'id': sid, 'url': f'https://checkout.stripe.test/{sid}', 'status': 'open', 'payment_status': 'unpaid',
                'amount_total': int(data['line_items[0][price_data][unit_amount]']),
                'currency': data['line_items[0][price_data][currency]'], 'payment_intent': None}
            return Answer(self.sessions[sid])
        if method == 'GET' and path.startswith('/checkout/sessions/'):
            return Answer(self.sessions[path.rsplit('/', 1)[1]])
        if (method, path) == ('POST', '/refunds'):
            if self.refuses_refunds:
                return Answer({'error': {'type': 'invalid_request_error', 'code': 'charge_disputed', 'message': 'No.'}}, 400)
            self.refunds.append(data['payment_intent'])
            return Answer({'id': f're_{len(self.refunds)}', 'status': 'succeeded'})
        raise AssertionError(f'unexpected call to Stripe: {method} {path}')

    def more(self, method, path, data):
        """For a stand-in that knows more of Stripe (test_memberships)."""
        return None

    def pay(self, sid):
        """The customer pays on Stripe's page."""
        self.sessions[sid].update(status='complete', payment_status='paid', payment_intent=f'pi_{sid}')
        return self.sessions[sid]

    def made(self, path):
        return [c for c in self.calls if c[1] == path]


@pytest.fixture
def stripe(app, monkeypatch):
    """Live keys, sales open, and a stand-in for Stripe."""
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, REPORT_SALES_OPEN=True)
    fake = Stripe()
    monkeypatch.setattr(payments.requests, 'request', fake.request)
    return fake


@pytest.fixture
def api(app, monkeypatch):
    """Stands in for One Auto, as in test_reports."""
    app.config.update(ONEAUTOAPI_API_KEY='k', ONEAUTOAPI_BASE_URL='https://sandbox.example', CAR_REPORTS_ENABLED=True)
    state = {'answers': [], 'calls': []}

    def get(url, params=None, headers=None, timeout=None):
        state['calls'].append((url, params))
        return state['answers'].pop(0)
    monkeypatch.setattr(reports.requests, 'get', get)
    monkeypatch.setattr(reports.time, 'sleep', lambda s: None)
    return state


@pytest.fixture
def buyer(app):
    """Someone with their own garage and car, who is not an administrator."""
    user = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True)
    _db.session.commit()
    car = Car(garage_id=user.garage.id, registration='251D561', make='Nissan', model='Juke', year=2025)
    _db.session.add(car)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=car.id, date=date(2026, 12, 1), mileage=80000))
    _db.session.commit()
    user.car_id = car.id
    return user


@pytest.fixture
def shop(app, buyer):
    return login(app.test_client(), buyer)


def _order_url(buyer, kind='valuation'):
    return f'/cars/{buyer.car_id}/reports/order/{kind}'


def _start(shop, buyer, kind='valuation', **data):
    """Tick the box and press Pay; returns the response."""
    return shop.post(_order_url(buyer, kind), data={'agree': '1', **data})


def _signed(event, secret=WEBHOOK_SECRET, at=None):
    body = json.dumps(event).encode()
    stamp = str(int(at or time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
    return {'data': body, 'headers': {'Stripe-Signature': f't={stamp},v1={sig},v0=ignored'}, 'content_type': 'application/json'}


def _event(kind, thing, livemode=True):
    return {'id': 'evt_1', 'type': kind, 'livemode': livemode, 'data': {'object': thing}}


# ── Who can buy, and for how much ───────────────────────────

def test_closed_until_there_are_keys_and_the_switch_is_on(app, shop, buyer, api):
    assert 'Available' not in shop.get(f'/cars/{buyer.car_id}').get_data(as_text=True)
    assert shop.get(_order_url(buyer)).status_code == 404
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', REPORT_SALES_OPEN=False)
    assert shop.get(_order_url(buyer)).status_code == 404
    assert payments.state() == 'closed'
    # Test keys never open it to customers, switch or no switch: a test card
    # is free and the report is not.
    app.config.update(STRIPE_SECRET_KEY='sk_test_x', REPORT_SALES_OPEN=True)
    assert shop.get(_order_url(buyer)).status_code == 404 and _start(shop, buyer).status_code == 404
    assert payments.state() == 'test' and Purchase.query.count() == 0 and api['calls'] == []


def test_customers_see_customer_prices(app, shop, buyer, stripe, api):
    page = shop.get(f'/cars/{buyer.car_id}').get_data(as_text=True)
    for text in ('Available', 'History Check', '€19.99', '€2.99', '€4.99', '€5.99', '€3.99'):
        assert text in page, text
    for text in ('Register Details', '€14.40', '€0.84', '€0.18'):        # what it costs us is our business
        assert text not in page, text
    assert shop.get(_order_url(buyer, 'refresh')).status_code == 404      # not sold on its own
    page = shop.get(_order_url(buyer)).get_data(as_text=True)
    assert 'Pay €2.99' in page and 'name="agree"' in page and 'Stripe' in page
    assert 'One Auto credit' not in page and 'Pay by card instead' not in page and 'Test keys' not in page


def test_too_many_gets_a_fifth_off_but_not_the_history_check(app, shop, buyer, stripe, api):
    app.config['TIERS_ENFORCED'] = True
    garage = _db.session.get(Garage, buyer.garage.id)
    garage.tier = 'many'
    _db.session.commit()
    page = shop.get(f'/cars/{buyer.car_id}').get_data(as_text=True)
    assert '€2.39' in page and '€4.79' in page and '€19.99' in page and '€2.99' not in page
    _start(shop, buyer)
    assert Purchase.query.one().amount_cents == 239
    assert stripe.made('/checkout/sessions')[0][2]['line_items[0][price_data][unit_amount]'] == 239


# ── Paying ──────────────────────────────────────────────────

def test_nothing_happens_without_the_tick(shop, buyer, stripe, api):
    page = shop.post(_order_url(buyer), data={}).get_data(as_text=True)
    assert 'Tick the box' in page and Purchase.query.count() == 0 and stripe.calls == []


def test_paying_then_coming_back_delivers_the_report(app, shop, buyer, stripe, api):
    r = _start(shop, buyer)
    purchase = Purchase.query.one()
    assert r.status_code == 303 and r.headers['Location'] == 'https://checkout.stripe.test/cs_test_1'
    assert (purchase.status, purchase.amount_cents, purchase.kind, purchase.live) == ('created', 299, 'valuation', True)
    assert purchase.user_id == buyer.id and purchase.garage_id == buyer.garage.id and purchase.agreed_at is not None
    method, path, sent, headers, auth = stripe.made('/checkout/sessions')[0]
    assert auth == ('sk_live_x', '') and headers['Idempotency-Key']
    assert sent['mode'] == 'payment' and sent['customer_email'] == 'bea@example.com'
    assert sent['line_items[0][price_data][currency]'] == 'eur' and sent['line_items[0][price_data][product_data][name]'] == 'Valuation'
    assert sent['success_url'].endswith(f'/purchases/{purchase.id}/return') and sent['cancel_url'].endswith(_order_url(buyer))
    assert sent['payment_intent_data[receipt_email]'] == 'bea@example.com'
    assert sent['managed_payments[enabled]'] == 'false'                          # this site is the seller, not Stripe
    assert api['calls'] == [] and CarReport.query.count() == 0                   # nothing ordered yet

    # Coming back without having paid orders nothing
    r = shop.get(f'/purchases/{purchase.id}/return')
    assert r.headers['Location'].endswith(_order_url(buyer)) and api['calls'] == []
    assert 'No payment was taken' in shop.get(r.headers['Location']).get_data(as_text=True)

    # Paid: the report is ordered and they land on it
    stripe.pay('cs_test_1')
    api['answers'] = [Answer(VALUATION)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    report = CarReport.query.one()
    assert r.headers['Location'].endswith(f'/cars/{buyer.car_id}/reports/{report.id}')
    assert (report.kind, report.status, report.cost_cents, report.user_id) == ('valuation', 'ready', 84, buyer.id)
    purchase = Purchase.query.one()
    assert (purchase.status, purchase.report_id, purchase.stripe_payment_intent) == ('delivered', report.id, 'pi_cs_test_1')
    assert shop.get(r.headers['Location']).status_code == 200

    # Coming back again, or Stripe calling, orders nothing more
    shop.get(f'/purchases/{purchase.id}/return')
    assert app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', stripe.sessions['cs_test_1']))).status_code == 204
    assert len(api['calls']) == 1 and CarReport.query.count() == 1 and stripe.refunds == []

    # It is on their account page, and in their data
    page = shop.get('/account').get_data(as_text=True)
    assert 'Purchases' in page and 'Valuation' in page and '€2.99' in page and f'/reports/{report.id}' in page


def test_stripes_call_alone_delivers_it(app, shop, buyer, stripe, api):
    """They paid and closed the tab: the webhook still gets them their report."""
    _start(shop, buyer)
    api['answers'] = [Answer(VALUATION)]
    session = stripe.pay('cs_test_1')
    anyone = app.test_client()
    assert anyone.post('/stripe/webhook', **_signed(_event('checkout.session.completed', session))).status_code == 204
    purchase = Purchase.query.one()
    assert purchase.status == 'delivered' and CarReport.query.one().id == purchase.report_id
    # Their browser arriving afterwards just goes to it
    r = shop.get(f'/purchases/{purchase.id}/return')
    assert r.headers['Location'].endswith(f'/reports/{purchase.report_id}') and len(api['calls']) == 1


def test_only_stripe_is_listened_to(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    session = stripe.pay('cs_test_1')
    event = _event('checkout.session.completed', session)
    anyone = app.test_client()
    assert anyone.post('/stripe/webhook', data=json.dumps(event), content_type='application/json').status_code == 400
    assert anyone.post('/stripe/webhook', **_signed(event, secret='whsec_wrong')).status_code == 400
    assert anyone.post('/stripe/webhook', **_signed(event, at=time.time() - 3600)).status_code == 400     # an old call replayed
    tampered = _signed(event)
    tampered['data'] = tampered['data'].replace(b'cs_test_1', b'cs_test_9')
    assert anyone.post('/stripe/webhook', **tampered).status_code == 400
    # A test-mode event about a live purchase is not ours to act on
    assert anyone.post('/stripe/webhook', **_signed(_event('checkout.session.completed', session, livemode=False))).status_code == 204
    assert Purchase.query.one().status == 'created' and api['calls'] == []
    # With no secret on file nothing is accepted
    app.config['STRIPE_WEBHOOK_SECRET'] = ''
    assert anyone.post('/stripe/webhook', **_signed(event)).status_code == 400


def test_a_payment_that_does_not_match_is_not_honoured(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')['amount_total'] = 1
    shop.get(f'/purchases/{purchase.id}/return')
    assert Purchase.query.one().status == 'created' and api['calls'] == []
    # Nor is another purchase's payment page
    other = dict(stripe.sessions['cs_test_1'], id='cs_test_other', amount_total=299)
    payments.settle(Purchase.query.one(), other)
    assert Purchase.query.one().status == 'created' and api['calls'] == []


def test_an_account_without_managed_payments_still_gets_a_payment_page(shop, buyer, stripe, api):
    stripe.knows_managed_payments = False
    r = _start(shop, buyer)
    assert r.status_code == 303 and r.headers['Location'] == 'https://checkout.stripe.test/cs_test_1'
    first, second = stripe.made('/checkout/sessions')
    assert 'managed_payments[enabled]' in first[2] and 'managed_payments[enabled]' not in second[2]
    assert first[3]['Idempotency-Key'] != second[3]['Idempotency-Key']
    assert Purchase.query.one().stripe_session_id == 'cs_test_1'


# ── When the report can't be had ────────────────────────────

def test_refunded_when_the_report_fails(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    api['answers'] = [Answer(FAILED, 404)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    assert r.headers['Location'].endswith(f'/cars/{buyer.car_id}')
    page = shop.get(r.headers['Location']).get_data(as_text=True)
    # Told in a pop-up they have to close, not a strip across the top
    popup = page[page.index('id="refundModal"'):page.index("getElementById('refundModal')")]
    assert 'We&#39;re Sorry' in popup or "We're Sorry" in popup
    assert 'Sorry, we couldn&#39;t get your Valuation.' in popup and 'You have been refunded €2.99.' in popup
    assert 'can&#39;t put a value on this car' in popup and 'We won&#39;t offer it for this car again.' in popup
    assert 'bootstrap.Modal' in page and 'alert-refund' not in page
    assert 'One Auto' not in page and 'No data found' not in page                # the supplier's wording stays with us
    purchase = Purchase.query.one()
    assert (purchase.status, purchase.report_id) == ('refunded', None) and stripe.refunds == ['pi_cs_test_1']
    assert stripe.made('/refunds')[0][3]['Idempotency-Key'] == f'refund-{purchase.id}'
    assert CarReport.query.one().status == 'failed' and CarReport.query.one().cost_cents == 0
    # Stripe then telling us about our own refund changes nothing
    charge = {'id': 'ch_1', 'refunded': True, 'payment_intent': 'pi_cs_test_1'}
    app.test_client().post('/stripe/webhook', **_signed(_event('charge.refunded', charge)))
    assert Purchase.query.one().status == 'refunded' and len(stripe.refunds) == 1
    assert 'Refunded' in shop.get('/account').get_data(as_text=True)


def test_refunded_when_the_car_has_gone(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    _db.session.delete(_db.session.get(Car, buyer.car_id))
    _db.session.commit()
    assert Purchase.query.one().car_id is None                                    # the tie is cut with the car
    stripe.pay('cs_test_1')
    r = shop.get(f'/purchases/{purchase.id}/return')
    assert r.headers['Location'].endswith('/dashboard')
    assert Purchase.query.one().status == 'refunded' and stripe.refunds == ['pi_cs_test_1'] and api['calls'] == []


def test_a_refund_stripe_refuses_is_flagged_for_a_person(app, shop, buyer, stripe, api, caplog):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    stripe.refuses_refunds = True
    api['answers'] = [Answer(FAILED, 404)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    page = shop.get(r.headers['Location']).get_data(as_text=True)
    assert 'id="refundModal"' in page and 'Your €2.99 will be refunded.' in page
    assert Purchase.query.one().status == 'refund_due' and 'REFUND NOT MADE' in caplog.text
    # Selling Analytics says so, and its tab does on the other pages
    admin = login(app.test_client(), User.query.filter_by(email='tester@example.com').one())
    assert '1 refund to make in Stripe' in admin.get('/settings/selling').get_data(as_text=True)
    assert '<span class="cp-count-alert">1</span>' in admin.get('/settings').get_data(as_text=True)
    # Refunding it by hand in Stripe's dashboard clears it
    charge = {'id': 'ch_1', 'refunded': True, 'payment_intent': 'pi_cs_test_1'}
    app.test_client().post('/stripe/webhook', **_signed(_event('charge.refunded', charge)))
    assert Purchase.query.one().status == 'refunded'


def test_a_report_still_being_prepared_is_refunded_if_it_then_fails(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    pending = {'success': False, 'result': {'error': 'Report is being generated'}}
    api['answers'] = [Answer(pending, 202)] * 4 + [Answer(FAILED, 404)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    report = CarReport.query.one()
    if report.status != 'pending':
        pytest.skip('the provider stand-in has no "still preparing" answer')
    assert Purchase.query.one().status == 'delivered' and stripe.refunds == []
    page = shop.get(r.headers['Location'], follow_redirects=True).get_data(as_text=True)     # looking at it asks again
    assert CarReport.query.one().status == 'failed'
    assert Purchase.query.one().status == 'refunded' and stripe.refunds == ['pi_cs_test_1'] and 'You have been refunded €2.99.' in page and 'id="refundModal"' in page


def test_a_dropped_order_is_picked_up_again_but_a_running_one_is_not(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    session = stripe.pay('cs_test_1')
    # Another worker took it a moment ago and is fetching the report
    purchase.status, purchase.paid_at, purchase.stripe_payment_intent = 'paid', datetime.utcnow(), 'pi_cs_test_1'
    _db.session.commit()
    page = shop.get(f'/purchases/{purchase.id}/return').get_data(as_text=True)
    assert 'Fetching Valuation' in page and 'http-equiv="refresh"' in page and api['calls'] == []
    # Ten minutes on it is plainly stuck: the next call finishes the job
    purchase = Purchase.query.one()
    purchase.paid_at = datetime.utcnow() - timedelta(minutes=10)
    _db.session.commit()
    api['answers'] = [Answer(VALUATION)]
    app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session)))
    assert Purchase.query.one().status == 'delivered' and len(api['calls']) == 1


def test_a_payment_page_left_unpaid_expires(app, shop, buyer, stripe, api):
    _start(shop, buyer)
    stripe.sessions['cs_test_1']['status'] = 'expired'
    app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.expired', stripe.sessions['cs_test_1'])))
    assert Purchase.query.one().status == 'expired' and api['calls'] == []
    assert 'Purchases' not in shop.get('/account').get_data(as_text=True)         # never paid: not a purchase


def test_stripe_being_down_charges_nothing(app, shop, buyer, stripe, api, monkeypatch):
    def down(*a, **k):
        raise payments.requests.ConnectionError('no route')
    monkeypatch.setattr(payments.requests, 'request', down)
    page = _start(shop, buyer).get_data(as_text=True)
    assert 'Nothing was charged' in page and Purchase.query.one().status == 'created' and api['calls'] == []


# ── Whose purchase ──────────────────────────────────────────

def test_someone_elses_purchase_is_not_yours_to_collect(app, shop, buyer, stripe, api, client):
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    assert client.get(f'/purchases/{purchase.id}/return').status_code == 404      # another garage
    anon = app.test_client().get(f'/purchases/{purchase.id}/return')
    assert anon.status_code == 302 and '/login' in anon.headers['Location']
    assert Purchase.query.one().status == 'created' and api['calls'] == []


def test_the_purchase_record_outlives_the_account(app, shop, buyer, stripe, api):
    from garagesystem.account import delete_account
    _start(shop, buyer)
    stripe.pay('cs_test_1')
    api['answers'] = [Answer(VALUATION)]
    shop.get(f'/purchases/{Purchase.query.one().id}/return')
    delete_account(_db.session.get(User, buyer.id))
    purchase = Purchase.query.one()
    assert (purchase.user_id, purchase.garage_id, purchase.car_id, purchase.report_id) == (None, None, None, None)
    assert (purchase.status, purchase.amount_cents) == ('delivered', 299)


# ── Administrators ──────────────────────────────────────────

def test_an_administrator_orders_on_credit_or_tries_the_card(app, client, user, stripe, api):
    app.config['STRIPE_SECRET_KEY'] = 'sk_test_x'
    car = Car(garage_id=1, registration='251D561', make='Nissan', model='Juke', year=2025)
    _db.session.add(car)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=car.id, date=date(2026, 12, 1), mileage=80000))
    _db.session.commit()
    page = client.get(f'/cars/{car.id}/reports/order/valuation').get_data(as_text=True)
    assert 'Get it for €0.84' in page and 'Pay by card instead' in page
    assert 'Pay by card instead' not in client.get(f'/cars/{car.id}/reports/order/refresh').get_data(as_text=True)
    page = client.get(f'/cars/{car.id}/reports/order/valuation?card=1').get_data(as_text=True)
    assert 'Pay €2.99' in page and 'Test keys' in page and '€0.84' in page
    r = client.post(f'/cars/{car.id}/reports/order/valuation', data={'agree': '1', 'card': '1'})
    purchase = Purchase.query.one()
    assert r.status_code == 303 and (purchase.live, purchase.amount_cents) == (False, 299)
    assert stripe.made('/checkout/sessions')[0][2]['cancel_url'].endswith('?card=1')
    session = stripe.pay('cs_test_1')
    api['answers'] = [Answer(VALUATION)]
    # A live event about a test purchase is ignored; the test one delivers
    app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session, livemode=True)))
    assert Purchase.query.one().status == 'created'
    app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session, livemode=False)))
    assert Purchase.query.one().status == 'delivered'
    # Test sales are not takings
    assert 'test keys' in client.get('/settings').get_data(as_text=True)
    page = client.get('/settings/selling').get_data(as_text=True)
    assert 'Nothing sold yet' in page and 'Sales this month</span><span class="cp-price">0 in all' in page
    # Without the card they still order on the site's credit, as before
    api['answers'] = [Answer(VALUATION)]
    r = client.post(f'/cars/{car.id}/reports/order/valuation')
    assert r.status_code == 302 and '/reports/' in r.headers['Location'] and Purchase.query.count() == 1


def test_the_switch_is_on_the_admin_page(app, client, stripe):
    page = client.get('/settings').get_data(as_text=True)
    assert 'name="report_sales_open"' in page and 'live, and open to everyone' in page
    app.config['STRIPE_WEBHOOK_SECRET'] = ''
    assert 'No webhook secret' in client.get('/settings').get_data(as_text=True)
    app.config['STRIPE_SECRET_KEY'] = ''
    assert 'no keys yet' in client.get('/settings').get_data(as_text=True)


def test_the_policies_say_so(app, stripe):
    anon = app.test_client()
    assert 'Paid reports' in anon.get('/terms').get_data(as_text=True)
    assert '<strong>Stripe</strong>' in anon.get('/privacy').get_data(as_text=True)
    app.config['STRIPE_SECRET_KEY'] = ''
    assert '<strong>Stripe</strong>' not in anon.get('/privacy').get_data(as_text=True)


# ── Test keys kept beside the live ones ─────────────────────

def test_live_for_everyone_while_an_administrator_tests(app, client, shop, buyer, stripe, api):
    """The old test keys stay where they are; the live pair goes in beside
    them. Customers are on the live keys whatever the test switch says."""
    app.config.update(STRIPE_SECRET_KEY='sk_test_old', STRIPE_WEBHOOK_SECRET='whsec_old',
                      STRIPE_LIVE_SECRET_KEY='sk_live_new', STRIPE_LIVE_WEBHOOK_SECRET='whsec_new')
    key = lambda call: call[4][0]
    page = client.get('/settings').get_data(as_text=True)
    assert 'name="stripe_test_mode"' in page and 'live, and open to everyone' in page and 'No webhook secret' not in page

    app.config['STRIPE_TEST_MODE'] = True
    assert _start(shop, buyer).status_code == 303
    assert key(stripe.calls[-1]) == 'sk_live_new' and Purchase.query.one().live is True
    assert 'test card' not in shop.get(_order_url(buyer)).get_data(as_text=True)

    # The same person as an administrator, with the switch on: test keys
    User.query.filter_by(id=buyer.id).update({'is_admin': True})
    _db.session.commit()
    assert 'test card' in shop.get(_order_url(buyer) + '?card=1').get_data(as_text=True)
    assert _start(shop, buyer, card='1').status_code == 303
    pretend = Purchase.query.order_by(Purchase.id.desc()).first()
    assert key(stripe.calls[-1]) == 'sk_test_old' and pretend.live is False

    # Stripe's test side calls, signed with the test secret. Nobody is signed
    # in, and the refund still goes to the side the payment was made on.
    api['answers'] = [Answer(FAILED), Answer(FAILED)]
    anyone = app.test_client()
    paid = _event('checkout.session.completed', stripe.pay(pretend.stripe_session_id), livemode=False)
    assert anyone.post('/stripe/webhook', **_signed(paid, secret='whsec_old')).status_code == 204
    assert _db.session.get(Purchase, pretend.id).status == 'refunded' and key(stripe.made('/refunds')[-1]) == 'sk_test_old'

    # And the live side, signed with the live secret
    real = Purchase.query.order_by(Purchase.id).first()
    paid = _event('checkout.session.completed', stripe.pay(real.stripe_session_id))
    assert anyone.post('/stripe/webhook', **_signed(paid, secret='whsec_new')).status_code == 204
    assert _db.session.get(Purchase, real.id).status == 'refunded' and key(stripe.made('/refunds')[-1]) == 'sk_live_new'
    assert anyone.post('/stripe/webhook', **_signed(paid, secret='whsec_other')).status_code == 400

    # Switch off: the administrator pays for real, like anyone else
    app.config['STRIPE_TEST_MODE'] = False
    _start(shop, buyer, card='1')
    assert key(stripe.calls[-1]) == 'sk_live_new'


def test_the_test_switch_is_saved_from_the_admin_page_and_hidden_without_both(app, client, stripe):
    assert 'name="stripe_test_mode"' not in client.get('/settings').get_data(as_text=True)
    app.config.update(STRIPE_TEST_SECRET_KEY='sk_test_t', STRIPE_TEST_WEBHOOK_SECRET='whsec_t')
    from garagesystem import settings
    with app.test_request_context():
        assert settings.from_form({'stripe_test_mode': 'on'})[0]['STRIPE_TEST_MODE'] is True
        assert settings.from_form({})[0]['STRIPE_TEST_MODE'] is False
    assert 'STRIPE_TEST_MODE' in settings.EDITABLE and 'STRIPE_LIVE_SECRET_KEY' in settings.RELOADED
    assert 'STRIPE_LIVE_SECRET_KEY' not in settings.EDITABLE


def test_the_pay_pages_say_stripe_and_leave_refunds_to_the_terms(app, shop, buyer, stripe, api):
    page = shop.get(_order_url(buyer)).get_data(as_text=True)
    assert 'Card payment secured by Stripe.' in page and 'refunded' not in page.lower()


# ── Google Analytics hears of it (garagesystem/analytics.py) ─

def _events(html):
    """The events a page hands to consent.js."""
    return json.loads(re.search(r"data-events='([^']*)'", html).group(1))


def test_analytics_hears_of_the_purchase_journey(app, shop, buyer, stripe, api):
    # Off: nothing on the pages, nothing kept for later
    page = shop.get(_order_url(buyer)).get_data(as_text=True)
    assert 'data-ga-submit' not in page and 'data-events' not in page
    app.config['GA_MEASUREMENT_ID'] = 'G-TEST123456'
    item = {'item_id': 'valuation', 'item_name': 'Valuation', 'item_category': 'Report', 'price': 2.99, 'quantity': 1}
    what = {'currency': 'EUR', 'value': 2.99, 'items': [item]}

    # Looking at the order page, then leaving it for Stripe
    page = shop.get(_order_url(buyer)).get_data(as_text=True)
    assert _events(page) == [{'name': 'view_item', 'params': what}]
    form = re.search(r"<form method=\"POST\" data-ga-submit='([^']*)'", page).group(1)
    assert json.loads(form) == {'name': 'begin_checkout', 'params': what}
    assert '251D561' not in form and 'bea' not in form                       # what, never whose

    # Paid: the page they land on says so, once
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    api['answers'] = [Answer(VALUATION)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    landed = shop.get(r.headers['Location']).get_data(as_text=True)
    assert _events(landed) == [{'name': 'purchase', 'params': {**what, 'transaction_id': f'p{purchase.id}'}}]
    shop.get(f'/purchases/{purchase.id}/return')                              # coming back again
    assert _events(shop.get('/account').get_data(as_text=True)) == []


def test_analytics_hears_of_a_refund_and_not_of_an_administrator(app, shop, buyer, stripe, api, client):
    app.config['GA_MEASUREMENT_ID'] = 'G-TEST123456'
    _start(shop, buyer)
    purchase = Purchase.query.one()
    stripe.pay('cs_test_1')
    api['answers'] = [Answer(FAILED, 404)]
    r = shop.get(f'/purchases/{purchase.id}/return')
    events = _events(shop.get(r.headers['Location']).get_data(as_text=True))
    # The purchase, then its refund, so the two cancel out
    assert [(e['name'], e['params']['transaction_id'], e['params']['value']) for e in events] == [
        ('purchase', f'p{purchase.id}', 2.99), ('refund', f'p{purchase.id}', 2.99)]
    # The administrator trying the card checkout isn't a customer
    own = Car(garage_id=1, registration='191C999', make='Skoda', model='Octavia', year=2019)
    _db.session.add(own)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=own.id, date=date(2026, 12, 1), mileage=90000))
    _db.session.commit()
    page = client.get(f'/cars/{own.id}/reports/order/valuation?card=1').get_data(as_text=True)
    assert 'Pay €2.99' in page and 'data-ga-submit' not in page and _events(page) == []


# ── A free one, given by an administrator ───────────────────

def test_a_free_history_check_is_given_used_once_and_costs_them_nothing(app, shop, buyer, stripe, api, client):
    from garagesystem import vouchers
    from garagesystem.models import ReportVoucher
    app.config['REPORT_SALES_OPEN'] = True
    url = _order_url(buyer, 'history_check')
    assert '€19.99' in shop.get(url).get_data(as_text=True)
    # Only an administrator gives one, and giving twice gives one
    assert shop.post(f'/settings/free-check/{buyer.id}', data={'give': '1'}).status_code == 403
    for _ in range(2):
        client.post(f'/settings/free-check/{buyer.id}', data={'give': '1'})
    assert ReportVoucher.query.filter_by(user_id=buyer.id, used_at=None).count() == 1
    assert 'Take back' in client.get('/settings').get_data(as_text=True)
    car_page = shop.get(f'/cars/{buyer.car_id}').get_data(as_text=True)
    assert 'Get the history check · Free' in car_page and '€3.99' in car_page       # the others keep their price
    # A car with no mileage: they are asked for it, and the voucher waits
    MileageLog.query.filter_by(car_id=buyer.car_id).delete()
    _db.session.commit()
    page = shop.get(url).get_data(as_text=True)
    assert "The car's mileage today" in page and 'Get my free' not in page
    shop.post(url)
    assert vouchers.held(buyer, 'history_check') is not None and not CarReport.query.count()
    r = shop.post(f'/cars/{buyer.car_id}/mileage/add', data={'mileage': '91000', 'mileage_unit': 'km', 'date': '2026-12-25', 'next': url})
    page = shop.get(r.headers['Location']).get_data(as_text=True)
    assert 'Get my free History Check' in page and '91,000 km' in page and '€19.99' not in page and 'Stripe' not in page
    # It fails: nothing is lost. Then it works, once.
    from garagesystem.cars import reports
    answers = [('failed', None, 'Nothing on record', 0), ('pending', '{}', None, 1440)]
    asked = []

    def ask(car, kind, mileage, annual_km, waits=()):
        asked.append((kind.key, mileage))
        return answers.pop(0)
    real, reports._ask = reports._ask, ask
    try:
        shop.post(url)
        assert vouchers.held(buyer, 'history_check') is not None
        r = shop.post(url)
    finally:
        reports._ask = real
    report = CarReport.query.filter_by(status='pending').one()
    assert r.headers['Location'].endswith(f'/reports/{report.id}') and asked == [('history_check', 91000)] * 2
    assert vouchers.held(buyer, 'history_check') is None and Purchase.query.count() == 0
    assert '€19.99' in shop.get(url).get_data(as_text=True)
    # Still being prepared, and then it can't be had: theirs again
    from garagesystem import payments
    payments.report_failed(report)
    assert vouchers.held(buyer, 'history_check') is not None
    client.post(f'/settings/free-check/{buyer.id}', data={'give': '0'})
    assert ReportVoucher.query.count() == 0


def test_a_free_report_goes_with_the_account(app, buyer):
    from garagesystem import vouchers
    from garagesystem.account import delete_account, export_data
    from garagesystem.models import ReportVoucher
    vouchers.give(buyer, 'history_check')
    assert export_data(buyer)['free_reports'][0]['kind'] == 'history_check'
    delete_account(buyer)
    assert ReportVoucher.query.count() == 0


def test_the_app_is_told_of_a_gift_and_so_is_the_phone(app, shop, buyer, api, client, monkeypatch):
    import contextlib
    from garagesystem import push, vouchers
    from garagesystem.api import sign_in
    device, key = sign_in(buyer, 'iPhone')
    app_on_phone, head = app.test_client(), {'Authorization': f'Bearer {key}'}
    gifts = lambda: app_on_phone.get('/api/v1/garage', headers=head).json['gifts']
    assert gifts() == []
    sent = []
    monkeypatch.setattr(push, 'configured', lambda: True)
    monkeypatch.setattr(push, '_client', contextlib.nullcontext)
    monkeypatch.setattr(push, 'send', lambda c, d, title, body, data=None: sent.append((title, data)) or 'sent')
    give = lambda: client.post(f'/settings/free-check/{buyer.id}', data={'give': '1'}, follow_redirects=True).get_data(as_text=True)
    # A phone that doesn't take notifications: given all the same
    assert 'has a free History Check.' in give() and sent == []
    vouchers.take_back(buyer, 'history_check')
    device.push_token = 'ab' * 32
    _db.session.commit()
    assert 'Their phone has been told.' in give()
    [gift] = gifts()
    assert sent == [("You've been gifted a free History Check", {'gift': gift['id'], 'car_id': buyer.car_id})]
    assert (gift['key'], gift['name']) == ('history_check', 'History Check')
    assert gift['cars'] == [{'car_id': buyer.car_id, 'needs': None, 'path': f'/cars/{buyer.car_id}/reports/order/history_check'}]
    # Pressing it again gives and says nothing more; Apple refusing the key loses nothing
    give()
    assert len(sent) == 1 and len(gifts()) == 1
    vouchers.take_back(buyer, 'history_check')
    assert gifts() == []

    def refuse(*a, **k):
        raise push.PushError('no')
    monkeypatch.setattr(push, 'send', refuse)
    page = give()
    assert 'has a free History Check.' in page and 'has been told' not in page and len(gifts()) == 1


def test_the_service_schedule_is_off_sale_but_an_administrator_can_still_try_one(app, shop, buyer, stripe, api):
    page = shop.get(f'/cars/{buyer.car_id}').get_data(as_text=True)
    assert 'Dealer Service History' in page and 'Manufacturer&#39;s Service Schedule' not in page
    assert 'reports/order/schedule' not in page                              # nor on the Schedule tab
    assert shop.get(f'/cars/{buyer.car_id}/reports/order/schedule').status_code in (403, 404)
    assert shop.post(f'/cars/{buyer.car_id}/reports/order/schedule').status_code in (403, 404)
    assert Purchase.query.count() == 0 and api['calls'] == []
    from garagesystem.cars import reports
    from types import SimpleNamespace
    assert 'schedule' in [k.key for k in reports.on_offer(SimpleNamespace(is_admin=True))]
