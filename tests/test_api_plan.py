"""Changing a membership on the app's own screen (api.routes, memberships.quote
and switch), against a stand-in for Stripe that keeps its sums."""
import base64
import json
import time
from datetime import datetime

import pytest
import requests

from garagesystem import db as _db, memberships, payments, sharing, tiers
from garagesystem.api import sign_in
from garagesystem.models import Car, Garage, GarageInvite, MembershipPayment, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.test_memberships import RENEWS, WEBHOOK_SECRET, Billing
from tests.test_payments import _event, _signed
from tests.test_reports import Answer


class Changing(Billing):
    """A year that is half used, a customer's balance, and a bank that can say no."""
    def __init__(self):
        super().__init__()
        self.balance, self.refused, self.taken, self.previews = 0, False, [], 0
        self.lists_renewal, self.new_style = True, False

    def _sum(self, sub, price):
        old = sub['items']['data'][0]['price']
        if old['recurring']['interval'] == price['recurring']['interval']:
            lines = [(-(old['unit_amount'] // 2), True, RENEWS), (price['unit_amount'] // 2, True, RENEWS)]
            return lines + ([(price['unit_amount'], False, RENEWS + 365 * 86400)] if self.lists_renewal else [])
        return [(-(old['unit_amount'] // 2), True, RENEWS), (price['unit_amount'], False, RENEWS + 1000)]

    def more(self, method, path, data):
        if self.down:
            return super().more(method, path, data)
        if path == '/invoices/create_preview':
            self.previews += 1
            sub = self.subs[data['subscription']]
            assert data['subscription_details[items][0][id]'] == sub['items']['data'][0]['id']
            lines = [{'amount': a, 'period': {'end': end}, **({'parent': {'subscription_item_details': {'proration': p}}}
                                                             if self.new_style else {'proration': p})}
                     for a, p, end in self._sum(sub, self.prices[data['subscription_details[items][0][price]']])]
            return Answer({'lines': {'data': lines}, 'starting_balance': self.balance})
        if method == 'GET' and path.startswith('/customers/'):
            return Answer({'id': path.rsplit('/', 1)[1], 'balance': self.balance})
        if (method, path) == ('GET', '/charges'):
            return Answer({'data': self.taken})
        if method == 'POST' and path.startswith('/subscriptions/'):
            sub = self.subs[path.rsplit('/', 1)[1]]
            if 'items[0][price]' in data:
                assert (data['proration_behavior'], data['payment_behavior']) == ('always_invoice', 'error_if_incomplete')
                price = self.prices[data['items[0][price]']]
                same = price['recurring']['interval'] == sub['items']['data'][0]['price']['recurring']['interval']
                owed = sum(a for a, p, _ in self._sum(sub, price) if p or not same) + self.balance
                if owed > 0 and self.refused:
                    return Answer({'error': {'type': 'card_error', 'code': 'card_declined', 'message': 'No.'}}, 402)
                self.balance = min(0, owed)
                if owed > 0:
                    self.taken.append({'id': f'ch_{len(self.taken) + 1}', 'status': 'succeeded', 'amount': owed, 'created': int(time.time())})
                sub['items']['data'][0]['price'] = price
            if 'cancel_at_period_end' in data:
                sub['cancel_at_period_end'] = data['cancel_at_period_end'] == 'true'
            if 'cancel_at' in data:
                sub['cancel_at'] = data['cancel_at'] or None
            sub.setdefault('metadata', {}).update({k[9:-1]: v for k, v in data.items() if k.startswith('metadata[')})
            return Answer(sub)
        return super().more(method, path, data)


@pytest.fixture
def stripe(app, monkeypatch):
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=True)
    fake = Changing()
    monkeypatch.setattr(payments.requests, 'request', fake.request)
    monkeypatch.setattr(memberships, '_found', {})
    return fake


@pytest.fixture
def bea(app, stripe):
    """Bea on her phone. bea.join() puts her on a plan, bought on the website."""
    user = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True, last_name='Byrne')
    _db.session.commit()
    _, key = sign_in(user, 'iPhone')
    client = app.test_client()

    def call(method, where, **sent):
        return client.open('/api/v1' + where, method=method, json=sent or None, headers={'Authorization': f'Bearer {key}'})

    def join(tier, interval='year'):
        web = login(app.test_client(), user)
        sid = web.post('/membership/start', data={'tier': tier, 'interval': interval, 'agree': '1'}).headers['Location'].rsplit('/', 1)[1]
        sub = stripe.subscribe(sid)
        sub['items']['data'][0]['id'] = 'si_1'
        sub['default_payment_method'] = {'card': {'brand': 'visa', 'last4': '4242'}}
        web.get(f'/membership/return?session_id={sid}')
        assert call.garage().tier == tier
        return sub
    call.join, call.user_id = join, user.id
    call.garage = lambda: _db.session.get(Garage, _db.session.get(User, user.id).garage.id)
    return call


def _token(name='SANDBOX_abcdefgh'):
    return base64.urlsafe_b64encode(json.dumps({'externalPurchaseId': name}).encode()).decode().rstrip('=')


def _quote(bea, plan, interval='year'):
    answer = bea('POST', '/membership/quote', plan=plan, interval=interval)
    assert answer.status_code == 200, answer.json
    return answer.json


# ── What the screen is told ─────────────────────────────────

def test_before_joining(bea):
    assert 'plan' in bea('GET', '/garage').json['can']
    body = bea('GET', '/membership').json
    assert (body['member'], body['interval'], body['credit']) == (False, None, None)
    assert [(p['key'], p['current']) for p in body['plans']] == [('free', True), ('few', False), ('many', False)]
    # What a plan doesn't do yet is marked, as it is on the pricing page
    lines = body['plans'][1]['includes']
    assert 'Up to five cars' in lines and 'NCT date re-checked twice a year (soon)' in lines
    for where in ('/membership/cancel', '/membership/keep'):
        assert bea('POST', where).json['error']['code'] == 'no_membership'
    assert bea('POST', '/membership/quote', plan='few', interval='year').status_code == 409


@pytest.mark.parametrize('new_style', [False, True])
@pytest.mark.parametrize('lists_renewal', [False, True])
def test_a_bigger_plan_is_quoted_then_charged_that(bea, stripe, new_style, lists_renewal):
    sub = bea.join('few')
    stripe.new_style, stripe.lists_renewal = new_style, lists_renewal
    said = _quote(bea, 'many')
    # Half of €69 less half of €35, never the next year's bill as well
    assert (said['charge'], said['credit'], said['price'], said['card']) == (17.0, 0, 69.0, 'Visa ending 4242')
    assert said['renews'] == datetime.utcfromtimestamp(RENEWS).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert bea.garage().tier == 'few' and not stripe.taken          # asking changes nothing
    body = bea('POST', '/membership/switch', ticket=said['ticket'], purchase_token=_token()).json
    assert body['garage']['plan']['key'] == 'many' and body['interval'] == 'year' and body['credit'] is None
    assert [c['amount'] for c in stripe.taken] == [1700]
    # Sold in the app, so it is told to Apple
    assert sub['metadata']['channel'] == 'ios' and bea.garage().sub_channel == 'ios'
    paid = MembershipPayment.query.one()
    assert (paid.tier, paid.amount_cents, paid.channel) == ('many', 1700, 'ios') and paid.apple_token_id
    # Sent twice (a dropped answer), it is done once
    assert bea('POST', '/membership/switch', ticket=said['ticket']).status_code == 200
    assert len(stripe.taken) == 1


def test_a_smaller_plan_leaves_credit(bea, stripe):
    sub = bea.join('many')
    said = _quote(bea, 'few')
    assert (said['charge'], said['credit']) == (0, 17.0)
    body = bea('POST', '/membership/switch', ticket=said['ticket'], purchase_token=_token()).json
    assert (body['garage']['plan']['key'], body['credit']) == ('few', 17.0)
    assert not stripe.taken and not (sub.get('metadata') or {}).get('channel')      # nothing was sold
    # The credit comes off what the next change costs
    assert _quote(bea, 'many')['charge'] == 0


def test_from_monthly_to_yearly(bea, stripe):
    bea.join('few', 'month')
    said = _quote(bea, 'few', 'year')
    assert said['charge'] == 33.01                                  # €35 less half of €3.99
    assert said['renews'] > datetime.utcfromtimestamp(RENEWS).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert bea('POST', '/membership/switch', ticket=said['ticket']).json['interval'] == 'year'


def test_the_answer_is_lost_and_stripes_callback_puts_it_right(app, bea, stripe, monkeypatch):
    """Stripe took the payment but the site never heard back: the webhook says so."""
    sub = bea.join('few')
    said, asked = _quote(bea, 'many'), stripe.request

    def cut_off(method, url, **kw):
        answer = asked(method, url, **kw)
        if method == 'POST' and '/subscriptions/' in url:
            raise requests.ConnectionError('gone')
        return answer
    monkeypatch.setattr(payments.requests, 'request', cut_off)
    assert bea('POST', '/membership/switch', ticket=said['ticket'], purchase_token=_token()).status_code == 503
    assert bea.garage().tier == 'few' and MembershipPayment.query.count() == 0
    monkeypatch.setattr(payments.requests, 'request', asked)
    assert app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.updated', sub))).status_code == 204
    paid = MembershipPayment.query.one()
    assert bea.garage().tier == 'many' and (paid.amount_cents, paid.channel) == (1700, 'ios') and paid.apple_token_id
    # Trying again finds it done, and takes nothing more
    assert bea('POST', '/membership/switch', ticket=said['ticket']).json['garage']['plan']['key'] == 'many'
    assert len(stripe.taken) == 1


# ── When it can't be done ───────────────────────────────────

def test_the_bank_says_no(bea, stripe):
    bea.join('few')
    stripe.refused = True
    said = _quote(bea, 'many')
    answer = bea('POST', '/membership/switch', ticket=said['ticket'])
    assert (answer.status_code, answer.json['error']['code']) == (402, 'card')
    assert bea.garage().tier == 'few' and bea.garage().sub_channel is None


def test_only_at_the_price_that_was_shown(app, bea, stripe, monkeypatch):
    bea.join('few')
    said = _quote(bea, 'many')
    stripe.balance = 500
    late = bea('POST', '/membership/switch', ticket=said['ticket'])
    assert late.status_code == 409 and 'price has moved' in late.json['error']['message']
    stripe.balance = 0
    assert bea('POST', '/membership/switch', ticket=said['ticket'] + 'x').status_code == 409
    monkeypatch.setattr(memberships, 'QUOTE_LASTS', -1)
    assert 'took a while' in bea('POST', '/membership/switch', ticket=said['ticket']).json['error']['message']
    assert bea.garage().tier == 'few' and not stripe.taken
    # Nor with somebody else's quote
    monkeypatch.setattr(memberships, 'QUOTE_LASTS', 900)
    other = create_user_with_garage('Cat', 'cat@example.com', 'x', verified=True, last_name='Daly')
    _db.session.commit()
    garage = _db.session.get(Garage, other.garage.id)
    with pytest.raises(memberships.NoChange):
        memberships.switch(garage, said['ticket'])


def test_what_is_not_a_change(bea, stripe):
    sub = bea.join('few')
    ask = lambda **sent: bea('POST', '/membership/quote', **sent)
    assert ask(plan='free', interval='year').status_code == 400
    assert ask(plan='gold', interval='year').status_code == 400
    assert ask(plan='many', interval='week').status_code == 400
    assert "on A Few already" in ask(plan='few', interval='year').json['error']['message']
    sub['status'] = 'past_due'
    assert "last payment" in ask(plan='many', interval='year').json['error']['message']
    assert bea('GET', '/membership').json['late'] is True
    sub['status'] = 'canceled'
    assert 'ended' in ask(plan='many', interval='year').json['error']['message']


def test_stripe_out_of_reach(bea, stripe):
    bea.join('few')
    stripe.down = True
    assert bea('GET', '/membership').json['credit'] is None
    for where, sent in (('/membership/quote', {'plan': 'many', 'interval': 'year'}), ('/membership/cancel', {})):
        assert bea('POST', where, **sent).status_code == 503
    assert bea.garage().tier == 'few' and not bea.garage().sub_ending


def test_cancelling_and_keeping(bea, stripe):
    sub = bea.join('few')
    body = bea('POST', '/membership/cancel').json
    assert body['member'] and body['garage']['plan']['ending'] is True and body['garage']['plan']['key'] == 'few'
    assert 'Keep it first' in bea('POST', '/membership/quote', plan='many', interval='year').json['error']['message']
    assert bea('POST', '/membership/keep').json['garage']['plan']['ending'] is False
    # Cancelled for a day, as Stripe's own pages may do it
    sub['cancel_at'] = RENEWS
    assert bea('POST', '/membership/keep').json['garage']['plan']['ending'] is False and sub['cancel_at'] is None


def test_down_to_the_free_plan(bea, stripe):
    assert 'plan-free' in bea('GET', '/garage').json['can']
    # Paid for: it runs out first, like any cancelling
    bea.join('few')
    body = bea('POST', '/membership/free').json
    assert body['member'] and body['garage']['plan']['key'] == 'few' and body['garage']['plan']['ending'] is True


def test_down_from_a_plan_that_was_given(bea, stripe):
    bea.garage().tier = 'many'
    _db.session.commit()
    asked = len(stripe.calls)
    body = bea('POST', '/membership/free').json
    assert body['garage']['plan']['key'] == 'free' and not body['member'] and len(stripe.calls) == asked
    assert [p['key'] for p in body['plans'] if p['current']] == ['free'] and bea.garage().tier == 'free'
    assert bea('POST', '/membership/free').json['garage']['plan']['key'] == 'free'         # again changes nothing


def test_a_real_membership_is_not_dropped_while_trying_test_cards(app, bea, stripe):
    bea.join('few')
    app.config.update(STRIPE_LIVE_SECRET_KEY='sk_live_x', STRIPE_TEST_SECRET_KEY='sk_test_x', STRIPE_TEST_MODE=True)
    _db.session.get(User, bea.user_id).is_admin = True
    _db.session.commit()
    answer = bea('POST', '/membership/free')
    assert answer.status_code == 409 and 'real card' in answer.json['error']['message']
    assert bea.garage().tier == 'few' and bea.garage().stripe_subscription_id


def test_an_administrators_cars_are_not_said_to_be_locked(bea, stripe):
    bea.garage().tier = 'many'
    _db.session.add_all([Car(registration=f'12D{n}', make='Skoda', model='Fabia', garage_id=bea.garage().id) for n in range(3)])
    _db.session.commit()
    loses = lambda: {p['key']: p['loses'] for p in bea('GET', '/membership').json['plans']}['free']
    assert 'One of your 3 cars stays open' in loses()[0]
    _db.session.get(User, bea.user_id).is_admin = True
    _db.session.commit()
    assert loses() == []


def test_only_the_owner(app, bea, stripe):
    bea.join('many')
    mary = create_user_with_garage('Mary', 'mary@example.com', 'x', verified=True, last_name='Murphy')
    _db.session.commit()
    bea('POST', '/garage/invites', email='mary@example.com')
    sharing.accept(GarageInvite.query.filter_by(accepted_at=None).one(), mary)
    _db.session.add_all([Car(registration=f'12D{n}', make='Skoda', model='Fabia', garage_id=bea.garage().id) for n in range(6)])
    _db.session.commit()
    _, key = sign_in(mary, 'iPhone')
    ask = lambda method, where, **sent: app.test_client().open('/api/v1' + where, method=method, json=sent or None,
                                                              headers={'Authorization': f'Bearer {key}'})
    assert ask('GET', '/membership').status_code == 403
    assert ask('POST', '/membership/quote', plan='few', interval='year').status_code == 403
    assert ask('POST', '/membership/cancel').status_code == 403
    assert ask('POST', '/membership/free').status_code == 403
    # And the owner is told what she would lose
    loses = {p['key']: p['loses'] for p in bea('GET', '/membership').json['plans']}
    assert loses['many'] == []
    assert loses['few'] == ["Mary Murphy won't be able to open your garage.",
                            "5 of your 6 cars stay open, and you can pick which, once. The other is locked, "
                            "with nothing deleted, until you move to a bigger plan."]
    assert _quote(bea, 'few')['loses'] == loses['few']


# ── Stripe's own pages, opened from the app ─────────────────

def test_the_pages_for_a_card_and_for_the_banks_approval(app, bea, stripe):
    sub = bea.join('few')
    user = _db.session.get(User, bea.user_id)
    web = login(app.test_client(), user)
    assert web.get('/membership/card').status_code == 303
    assert stripe.portals[-1]['flow_data[type]'] == 'payment_method_update'
    assert web.get('/membership/switch/many/year').status_code == 303
    asked = stripe.portals[-1]
    at = 'flow_data[subscription_update_confirm]'
    assert asked['flow_data[type]'] == 'subscription_update_confirm' and asked[f'{at}[subscription]'] == sub['id']
    assert asked[f'{at}[items][0][price]'] == memberships.price_id(tiers.TIERS['many'], 'year')
    for path in ('/membership/switch/free/year', '/membership/switch/many/week', '/membership/switch/gold/year'):
        assert web.get(path).status_code == 404
    stranger = create_user_with_garage('Cat', 'cat@example.com', 'x', verified=True, last_name='Daly')
    _db.session.commit()
    assert login(app.test_client(), stranger).get('/membership/card').status_code == 404


@pytest.mark.parametrize('comes_back', [True, False])
@pytest.mark.parametrize('via_app', [True, False])
def test_a_dearer_plan_agreed_on_stripes_page(app, bea, stripe, via_app, comes_back):
    """It is sold in the app when the app opened the page, whether they follow
    the way back or just shut the browser and Stripe's webhook says it."""
    sub = bea.join('few')
    web = login(app.test_client(), _db.session.get(User, bea.user_id))
    with web.session_transaction() as kept:
        kept['via_app'], kept['app_token'] = via_app, 7 if via_app else None
    web.get('/membership/switch/many/year')
    sub['items']['data'][0]['price'] = stripe.prices[memberships.price_id(tiers.TIERS['many'], 'year')]
    stripe.taken.append({'id': 'ch_9', 'status': 'succeeded', 'amount': 1700, 'created': int(time.time())})
    told = lambda: app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.updated', sub)))
    if comes_back:
        web.get('/membership/back')
    told()
    told()                                          # Stripe may say it more than once
    assert bea.garage().tier == 'many'
    paid = MembershipPayment.query.one()
    assert (paid.channel, paid.apple_token_id) == (('ios', 7) if via_app else (None, None))
    assert (sub.get('metadata') or {}).get('channel') == ('ios' if via_app else None)


def test_a_page_opened_in_the_app_long_ago_or_for_a_smaller_plan(app, bea, stripe):
    sub = bea.join('many')
    price = lambda key: stripe.prices[memberships.price_id(tiers.TIERS[key], 'year')]
    told = lambda: app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.updated', sub)))
    sub['metadata'] = {'app_page': str(int(time.time())), 'app_page_token': '7'}
    sub['items']['data'][0]['price'] = price('few')
    told()
    assert bea.garage().tier == 'few' and bea.garage().sub_channel is None
    sub['metadata']['app_page'] = str(int(time.time()) - memberships.APP_PAGE_LASTS - 60)
    sub['items']['data'][0]['price'] = price('many')
    told()
    assert bea.garage().tier == 'many' and bea.garage().sub_channel is None
