"""Paying on the phone app's own card form: a PaymentIntent in place of
Stripe's page (garagesystem/payments.py)."""
from datetime import datetime, timedelta

import pytest

from garagesystem import db as _db, payments
from garagesystem.models import Car, CarReport, Purchase, User
from tests.conftest import login
from tests.test_app_orders import PLATE, phone                          # noqa: F401  (fixtures)
from tests.test_checks import CHECK, member, world                      # noqa: F401  (fixtures)
from tests.test_payments import FAILED, _event, _signed
from tests.test_reports import Answer


@pytest.fixture
def form(app, world, monkeypatch):
    """The publishable key is set, and the Stripe stand-in knows payments."""
    app.config['STRIPE_LIVE_PUBLISHABLE_KEY'] = 'pk_live_x'
    stripe = world['stripe']
    stripe.intents = {}

    def more(method, path, data):
        if (method, path) == ('POST', '/payment_intents'):
            key = f'pi_{len(stripe.intents) + 1}'
            stripe.intents[key] = {'id': key, 'client_secret': f'{key}_secret_s', 'status': 'requires_payment_method', 'amount_received': 0,
                                   'amount': data['amount'], 'currency': data['currency'], 'receipt_email': data['receipt_email']}
            return Answer(stripe.intents[key])
        if path.startswith('/payment_intents/'):
            intent = stripe.intents[path.split('/')[2]]
            if path.endswith('/cancel'):
                if intent['status'] == 'succeeded':
                    return Answer({'error': {'type': 'invalid_request_error', 'code': 'payment_intent_unexpected_state'}}, 400)
                intent['status'] = 'canceled'
            return Answer(intent)
        return None
    monkeypatch.setattr(stripe, 'more', more)

    def pay(key='pi_1', **more):
        stripe.intents[key].update({'status': 'succeeded', 'amount_received': stripe.intents[key]['amount'], **more})
        return stripe.intents[key]
    stripe.pay_intent = pay
    return stripe


def _order(phone, **more):
    phone.post('/shop/plate', registration=PLATE)
    return phone.order(sheet=True, **more)


def _purchase():
    _db.session.expire_all()
    return Purchase.query.order_by(Purchase.id.desc()).first()


def test_paid_for_on_the_form_and_read(phone, world, form, member):
    r = _order(phone)
    assert r.status_code == 201 and r.json['url'] is None
    assert r.json['sheet'] == {'key': 'pk_live_x', 'secret': 'pi_1_secret_s', 'email': member.email}
    sent = form.made('/payment_intents')[0][2]
    assert sent['amount'] == 1999 and sent['currency'] == 'eur' and sent['automatic_payment_methods[allow_redirects]'] == 'never'
    assert sent['metadata[purchase_id]'] == str(r.json['order']) and form.sessions == {}
    purchase = _purchase()
    assert purchase.channel == 'ios' and purchase.status == 'created' and purchase.agreed_at
    # The app's word isn't taken for it: nothing is ordered until Stripe says so
    assert phone.get(f"/orders/{r.json['order']}").json['status'] == 'created' and world['calls'] == []
    form.pay_intent()
    world['answers'] = [Answer(CHECK)]
    done = phone.get(f"/orders/{r.json['order']}").json
    assert done['status'] == 'delivered' and done['path'] and Car.query.one().watching
    # Stripe's own call, the job and asking again don't order another
    form_event = _event('payment_intent.succeeded', form.intents['pi_1'])
    assert phone.browser.post('/stripe/webhook', **_signed(form_event)).status_code == 204
    assert payments.sweep(datetime.utcnow() + timedelta(minutes=10)) == 0
    assert phone.get(f"/orders/{r.json['order']}").json['status'] == 'delivered' and len(world['calls']) == 1


def test_stripe_page_without_the_key_or_from_an_older_app(app, phone, world, form):
    assert phone.post('/shop/plate', registration=PLATE) and phone.order().json['url']
    for key in ('', 'pk_test_x', 'sk_live_x'):          # none, the other side's, and one that must never leave the site
        app.config['STRIPE_LIVE_PUBLISHABLE_KEY'] = key
        body = _order(phone).json
        assert body['url'] and 'sheet' not in body
    assert form.intents == {}


def test_the_webhook_delivers_it_when_the_app_never_comes_back(phone, world, form):
    _order(phone)
    form.pay_intent()
    world['answers'] = [Answer(CHECK)]
    event = _event('payment_intent.succeeded', form.intents['pi_1'])
    assert phone.browser.post('/stripe/webhook', **_signed(event)).status_code == 204
    assert _purchase().status == 'delivered' and CarReport.query.one().status == 'ready'


def test_the_job_delivers_it_when_nothing_else_does(phone, world, form):
    _order(phone)
    form.pay_intent()
    world['answers'] = [Answer(CHECK)]
    assert payments.sweep() == 0 and _purchase().status == 'created'               # the app has a moment to say so itself
    assert payments.sweep(datetime.utcnow() + timedelta(minutes=3)) == 1 and _purchase().status == 'delivered'


def test_the_job_cancels_one_left_unpaid(phone, world, form):
    _order(phone)
    assert payments.sweep(datetime.utcnow() + timedelta(minutes=10)) == 0 and form.intents['pi_1']['status'] == 'requires_payment_method'
    assert payments.sweep(datetime.utcnow() + timedelta(minutes=50)) == 1
    assert _purchase().status == 'expired' and form.intents['pi_1']['status'] == 'canceled'


def test_closed_without_paying(phone, world, form):
    order = _order(phone).json['order']
    assert phone.post(f'/orders/{order}/cancel').json['status'] == 'expired' and form.intents['pi_1']['status'] == 'canceled'
    assert phone.post(f'/orders/{order}/cancel').json['status'] == 'expired' and world['calls'] == []
    # Closed just as it went through: it is delivered, not lost
    order = _order(phone).json['order']
    form.pay_intent('pi_2')
    world['answers'] = [Answer(CHECK)]
    assert phone.post(f'/orders/{order}/cancel').json['status'] == 'delivered'


def test_refunded_when_it_cannot_be_had(phone, world, form):
    order = _order(phone).json['order']
    form.pay_intent()
    world['answers'] = [Answer(FAILED, 404)]
    body = phone.get(f'/orders/{order}').json
    assert body['status'] == 'refunded' and body['again'] is False and form.refunds == ['pi_1']


@pytest.mark.parametrize('wrong', [{'amount_received': 1}, {'currency': 'usd'}])
def test_a_payment_that_does_not_match_delivers_nothing(phone, world, form, wrong, caplog):
    order = _order(phone).json['order']
    form.pay_intent(**wrong)
    assert phone.get(f'/orders/{order}').json['status'] == 'created' and world['calls'] == [] and 'does not match' in caplog.text


def test_somebody_elses_order(app, phone, world, form):
    order = _order(phone).json['order']
    _db.session.get(Purchase, order).user_id = None
    _db.session.commit()
    assert phone.post(f'/orders/{order}/cancel').status_code == 404 and form.intents['pi_1']['status'] == 'requires_payment_method'


def test_a_page_paid_for_is_left_to_its_own_event(phone, world, form):
    """Stripe sends payment_intent.succeeded for its page too."""
    phone.post('/shop/plate', registration=PLATE)
    phone.order()
    paid = form.pay(_purchase().stripe_session_id)
    event = _event('payment_intent.succeeded', {'id': paid['payment_intent'], 'status': 'succeeded', 'amount_received': 1999, 'currency': 'eur'})
    assert phone.browser.post('/stripe/webhook', **_signed(event)).status_code == 204
    assert _purchase().status == 'created' and world['calls'] == []


def test_fees_are_not_asked_for_before_it_is_paid(phone, world, form):
    _order(phone)
    asked = len(form.calls)
    assert payments.record_fees() == 0 and len(form.calls) == asked


def test_test_cards_use_the_test_key(app, phone, world, form, member):
    app.config.update(STRIPE_TEST_SECRET_KEY='sk_test_x', STRIPE_TEST_PUBLISHABLE_KEY='pk_test_x', STRIPE_TEST_MODE=True)
    User.query.filter_by(id=member.id).update({'is_admin': True})
    _db.session.commit()
    assert _order(phone).json['sheet']['key'] == 'pk_test_x' and _purchase().live is False
    assert form.made('/payment_intents')[0][4][0] == 'sk_test_x'
    page = login(app.test_client(), member).get('/settings').get_data(as_text=True)
    assert 'The phone app takes cards on its own form' in page


def test_keys_from_two_stripe_accounts_fall_back_to_the_page(app, phone, world, form):
    """A sandbox has keys of its own, so its publishable key is easily paired with another's secret one."""
    one, other = '51AAAAAAAAAAAAAAA', '51BBBBBBBBBBBBBBB'
    rest = 'x' * 80
    app.config.update(STRIPE_LIVE_SECRET_KEY=f'sk_live_{one}{rest}', STRIPE_LIVE_PUBLISHABLE_KEY=f'pk_live_{other}{rest}')
    assert _order(phone).json['url'] and form.intents == {}
    app.config['STRIPE_LIVE_PUBLISHABLE_KEY'] = f'pk_live_{one}{rest}'
    assert _order(phone).json['sheet']['key'] == f'pk_live_{one}{rest}'
