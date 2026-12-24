"""Memberships: a garage's tier, paid for through Stripe and kept in step
with the subscription Stripe holds."""
import time
from datetime import datetime

import pytest

from garagesystem import db as _db, memberships, payments
from garagesystem.models import Garage, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.test_payments import WEBHOOK_SECRET, Stripe, _event, _signed
from tests.test_reports import Answer

RENEWS = int(datetime(2027, 1, 24, 12).timestamp())


class Billing(Stripe):
    """Stripe with customers, prices, subscriptions and its manage pages."""
    def __init__(self):
        super().__init__()
        self.customers, self.products, self.prices, self.subs, self.portals, self.configs = {}, {}, {}, {}, [], {}
        self.down = False

    def more(self, method, path, data):
        if self.down:
            return Answer({'error': {'type': 'api_error', 'message': 'Down'}}, 500)
        if (method, path) == ('POST', '/customers'):
            cid = f'cus_{len(self.customers) + 1}'
            self.customers[cid] = {'id': cid, **data}
            return Answer(self.customers[cid])
        if path.startswith('/products'):
            if method == 'GET':
                found = self.products.get(path.rsplit('/', 1)[1])
                return Answer(found) if found else Answer({'error': {'type': 'invalid_request_error', 'code': 'resource_missing', 'message': 'No such product'}}, 404)
            self.products[data['id']] = dict(data)
            return Answer(self.products[data['id']])
        if (method, path) == ('GET', '/prices'):
            return Answer({'data': [p for p in self.prices.values() if p['lookup_key'] == data['lookup_keys[]']]})
        if (method, path) == ('POST', '/prices'):
            pid = f'price_{len(self.prices) + 1}'
            self.prices[pid] = {'id': pid, 'lookup_key': data['lookup_key'], 'unit_amount': int(data['unit_amount']),
                                'product': data['product'], 'recurring': {'interval': data['recurring[interval]']}}
            return Answer(self.prices[pid])
        if (method, path) == ('POST', '/checkout/sessions') and data.get('mode') == 'subscription':
            sid = f'cs_sub_{len(self.sessions) + 1}'
            self.sessions[sid] = {'id': sid, 'url': f'https://checkout.stripe.test/{sid}', 'mode': 'subscription',
                                  'status': 'open', 'payment_status': 'unpaid', 'customer': data['customer'],
                                  'subscription': None, '_price': data['line_items[0][price]']}
            return Answer(self.sessions[sid])
        if method == 'GET' and path.startswith('/checkout/sessions/'):
            session = self.sessions.get(path.rsplit('/', 1)[1])
            if session is None:
                return Answer({'error': {'type': 'invalid_request_error', 'message': 'No such session'}}, 404)
            if session.get('mode') != 'subscription':
                return None
            return Answer({**session, 'subscription': self.subs.get(session['subscription'])})
        if path.startswith('/subscriptions/'):
            sub = self.subs.get(path.rsplit('/', 1)[1])
            if sub is None:
                return Answer({'error': {'type': 'invalid_request_error', 'code': 'resource_missing', 'message': 'No such subscription'}}, 404)
            if method == 'DELETE':
                sub['status'] = 'canceled'
            return Answer(sub)
        if path == '/billing_portal/configurations':
            if method == 'GET':
                return Answer({'data': list(self.configs.values())})
            cid = f'bpc_{len(self.configs) + 1}'
            self.configs[cid] = {'id': cid, 'metadata': {'tmc': data['metadata[tmc]']}, '_asked': data}
            return Answer(self.configs[cid])
        if (method, path) == ('POST', '/billing_portal/sessions'):
            self.portals.append(data)
            return Answer({'id': 'bps_1', 'url': f'https://billing.stripe.test/{data["customer"]}'})
        return None

    def subscribe(self, sid):
        """The customer pays on Stripe's page; Stripe makes the subscription."""
        session = self.sessions[sid]
        sub_id = f'sub_{len(self.subs) + 1}'
        self.subs[sub_id] = {'id': sub_id, 'object': 'subscription', 'status': 'active', 'customer': session['customer'],
                             'cancel_at_period_end': False, 'cancel_at': None,
                             'items': {'data': [{'current_period_end': RENEWS, 'price': self.prices[session['_price']]}]}}
        session.update(status='complete', payment_status='paid', subscription=sub_id)
        return self.subs[sub_id]


@pytest.fixture
def stripe(app, monkeypatch):
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=True)
    fake = Billing()
    monkeypatch.setattr(payments.requests, 'request', fake.request)
    monkeypatch.setattr(memberships, '_found', {})
    return fake


@pytest.fixture
def bea(app):
    user = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True, last_name='Byrne')
    _db.session.commit()
    return user


@pytest.fixture
def shop(app, bea):
    return login(app.test_client(), bea)


def _garage(user):
    return _db.session.get(Garage, user.garage.id)


def _join(shop, stripe, tier='few', interval='year'):
    """Choose a plan, pay on Stripe's page, come back."""
    r = shop.post('/membership/start', data={'tier': tier, 'interval': interval, 'agree': '1'})
    assert r.status_code == 303, r.status_code
    sid = r.headers['Location'].rsplit('/', 1)[1]
    sub = stripe.subscribe(sid)
    back = shop.get(f'/membership/return?session_id={sid}')
    return sub, back


# ── Who can buy ─────────────────────────────────────────────

def test_closed_until_there_are_live_keys_and_the_switch_is_on(app, shop, bea):
    app.config['TIERS_ENFORCED'] = True
    assert 'Opening soon' in shop.get('/pricing').get_data(as_text=True)
    assert shop.post('/membership/start', data={'tier': 'few', 'interval': 'year'}).status_code == 404
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', MEMBERSHIPS_OPEN=False)
    assert memberships.state() == 'closed'
    assert shop.post('/membership/start', data={'tier': 'few', 'interval': 'year'}).status_code == 404
    # Nothing to sell while everyone has everything
    app.config.update(MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=False)
    assert memberships.state() == 'limits'
    assert shop.post('/membership/start', data={'tier': 'few', 'interval': 'year'}).status_code == 404
    app.config['TIERS_ENFORCED'] = True
    # A test card is free and the allowances are not
    app.config.update(STRIPE_SECRET_KEY='sk_test_x', MEMBERSHIPS_OPEN=True)
    assert memberships.state() == 'test'
    assert shop.post('/membership/start', data={'tier': 'few', 'interval': 'year'}).status_code == 404
    assert 'Opening soon' in shop.get('/pricing').get_data(as_text=True)


def test_the_pricing_page_offers_both_ways_to_pay(app, shop, stripe):
    page = shop.get('/pricing').get_data(as_text=True)
    assert 'Opening soon' not in page
    for words in ('€35 a year', '€3.99 a month', '€69 a year', '€7.99 a month'):
        assert f'>{words}</button>' in page
    # Signed out: sent to make an account, not to Stripe
    page = app.test_client().get('/pricing').get_data(as_text=True)
    assert 'Create a free account first' in page and 'membership/start' not in page


def test_only_real_plans_and_intervals(shop, stripe):
    for data in ({'tier': 'free', 'interval': 'year'}, {'tier': 'gold', 'interval': 'year'}, {'tier': 'few', 'interval': 'week'}):
        assert shop.post('/membership/start', data=data).status_code == 404
    assert stripe.calls == []


# ── Joining ─────────────────────────────────────────────────

def test_joining(app, shop, bea, stripe):
    sub, back = _join(shop, stripe)
    garage = _garage(bea)
    assert (garage.tier, garage.sub_status, garage.sub_interval, garage.sub_ending) == ('few', 'active', 'year', False)
    assert garage.stripe_subscription_id == sub['id'] and garage.stripe_live is True
    assert garage.sub_renews_at == datetime.utcfromtimestamp(RENEWS)
    assert back.headers['Location'].endswith('/account')

    # What Stripe was asked for
    asked = stripe.made('/checkout/sessions')[0][2]
    assert asked['mode'] == 'subscription' and asked['customer'] == 'cus_1' and asked['managed_payments[enabled]'] == 'false'
    assert asked['success_url'].endswith('/membership/return?session_id={CHECKOUT_SESSION_ID}')
    assert 'until you cancel' in asked['custom_text[submit][message]']
    price = stripe.prices[asked['line_items[0][price]']]
    assert (price['unit_amount'], price['recurring']['interval'], price['product']) == (3500, 'year', 'tmc-few')
    assert stripe.customers['cus_1']['email'] == 'bea@example.com' and stripe.customers['cus_1']['name'] == 'Bea Byrne'

    page = shop.get('/account').get_data(as_text=True)
    assert 'A Few · €35.00 a year' in page and 'Renews 24 January 2027' in page and 'Manage membership' in page
    assert 'You&#39;re on A Few.' in page
    page = shop.get('/pricing').get_data(as_text=True)
    assert 'Manage membership' in page and 'Change to Too Many' in page and 'membership/start' not in page


def test_the_price_is_made_once_and_found_again(app, shop, bea, stripe):
    with app.app_context():
        from garagesystem import tiers
        first = memberships.price_id(tiers.TIERS['many'], 'month')
        memberships._found.clear()                       # another worker, or after a restart
        assert memberships.price_id(tiers.TIERS['many'], 'month') == first
    assert len(stripe.prices) == 1 and len(stripe.products) == 1
    assert stripe.prices[first]['lookup_key'] == 'tmc-many-month-799'


def test_coming_back_without_paying_changes_nothing(shop, bea, stripe):
    r = shop.post('/membership/start', data={'tier': 'few', 'interval': 'month', 'agree': '1'})
    sid = r.headers['Location'].rsplit('/', 1)[1]
    back = shop.get(f'/membership/return?session_id={sid}')
    assert back.headers['Location'].endswith('/pricing') and _garage(bea).tier == 'free'
    assert 'No payment was taken.' in shop.get('/pricing').get_data(as_text=True)
    assert shop.get('/membership/return?session_id=nonsense').status_code == 302 and _garage(bea).tier == 'free'


def test_someone_elses_payment_page_gives_you_nothing(app, shop, bea, stripe):
    _sub, _ = _join(shop, stripe, 'many')
    sid = next(iter(stripe.sessions))
    other = create_user_with_garage('Cal', 'cal@example.com', 'x', verified=True)
    _db.session.commit()
    theirs = login(app.test_client(), other)
    theirs.get(f'/membership/return?session_id={sid}')
    assert _garage(other).tier == 'free' and _garage(other).stripe_subscription_id is None
    assert theirs.post('/membership/manage').status_code == 404


def test_the_webhook_is_enough_if_they_never_come_back(app, shop, bea, stripe):
    r = shop.post('/membership/start', data={'tier': 'many', 'interval': 'month', 'agree': '1'})
    sid = r.headers['Location'].rsplit('/', 1)[1]
    sub = stripe.subscribe(sid)
    session = {'id': sid, 'object': 'checkout.session', 'mode': 'subscription', 'customer': 'cus_1', 'subscription': sub['id']}
    assert app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session))).status_code == 204
    garage = _garage(bea)
    assert (garage.tier, garage.sub_interval, garage.stripe_subscription_id) == ('many', 'month', sub['id'])
    # A test-mode event says nothing about live memberships
    sub['status'] = 'canceled'
    app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.deleted', sub, livemode=False)))
    assert _garage(bea).tier == 'many'


# ── Keeping in step ─────────────────────────────────────────

def test_changing_plan_cancelling_and_ending(app, shop, bea, stripe):
    sub, _ = _join(shop, stripe, 'few', 'month')
    post = lambda kind, thing: app.test_client().post('/stripe/webhook', **_signed(_event(kind, thing)))

    # Up to Too Many, yearly, in Stripe's pages
    with app.app_context():
        from garagesystem import tiers
        sub['items']['data'][0]['price'] = stripe.prices[memberships.price_id(tiers.TIERS['many'], 'year')]
    assert post('customer.subscription.updated', sub).status_code == 204
    assert (_garage(bea).tier, _garage(bea).sub_interval) == ('many', 'year')

    # Cancelled: kept until the end of what is paid for
    sub['cancel_at_period_end'] = True
    post('customer.subscription.updated', sub)
    assert _garage(bea).tier == 'many' and _garage(bea).sub_ending is True
    assert 'Ends 24 January 2027' in shop.get('/account').get_data(as_text=True)

    # A renewal that failed is retried by Stripe: still a member meanwhile
    sub.update(cancel_at_period_end=False, status='past_due')
    post('customer.subscription.updated', sub)
    assert _garage(bea).tier == 'many'
    assert 'Payment failed' in shop.get('/account').get_data(as_text=True)

    # Over
    sub['status'] = 'canceled'
    post('customer.subscription.deleted', sub)
    garage = _garage(bea)
    assert (garage.tier, garage.stripe_subscription_id, garage.sub_status, garage.sub_renews_at) == ('free', None, None, None)
    assert garage.stripe_customer_id == 'cus_1'                  # kept, so rejoining is the same customer
    page = shop.get('/account').get_data(as_text=True)
    assert 'Manage membership' not in page and 'One Car' in page


def test_stale_news_is_checked_with_stripe(app, shop, bea, stripe):
    """Events arrive out of order: what one says is not believed over Stripe."""
    sub, _ = _join(shop, stripe)
    old = {**sub, 'status': 'canceled'}                          # Stripe still says active
    app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.deleted', old)))
    assert _garage(bea).tier == 'few'


def test_an_old_subscription_ending_does_not_end_the_new_one(app, shop, bea, stripe):
    first, _ = _join(shop, stripe, 'few', 'month')
    first['status'] = 'canceled'
    app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.deleted', first)))
    second, _ = _join(shop, stripe, 'many', 'year')
    app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.deleted', first)))
    assert (_garage(bea).tier, _garage(bea).stripe_subscription_id) == ('many', second['id'])
    assert len(stripe.customers) == 1


def test_a_tier_set_by_hand_is_left_alone(app, bea, stripe):
    garage = _garage(bea)
    garage.tier = 'many'
    _db.session.commit()
    assert memberships.sync_all() == (0, 0) and _garage(bea).tier == 'many'
    stray = {'id': 'sub_stray', 'object': 'subscription', 'status': 'canceled', 'customer': 'cus_unknown'}
    app.test_client().post('/stripe/webhook', **_signed(_event('customer.subscription.deleted', stray)))
    assert _garage(bea).tier == 'many'


def test_the_nightly_check(app, shop, bea, stripe):
    sub, _ = _join(shop, stripe)
    sub['status'] = 'unpaid'                                    # and the webhook never arrived
    assert memberships.sync_all() == (1, 0) and _garage(bea).tier == 'free'
    # Stripe being down loses nobody their membership
    sub2, _ = _join(shop, stripe, 'many')
    stripe.down = True
    assert memberships.sync_all() == (0, 1) and _garage(bea).tier == 'many'


def test_memberships_made_with_test_keys_do_not_carry_over(app, bea, stripe):
    app.config['STRIPE_SECRET_KEY'] = 'sk_test_x'
    admin = _db.session.get(User, bea.id)
    admin.is_admin = True
    _db.session.commit()
    shop = login(app.test_client(), admin)
    _join(shop, stripe, 'many')
    assert _garage(bea).tier == 'many' and _garage(bea).stripe_live is False
    assert shop.get('/settings').get_data(as_text=True).count('0 paying.') == 1     # test ones aren't counted
    # Live keys go in
    app.config['STRIPE_SECRET_KEY'] = 'sk_live_x'
    assert memberships.has_membership(_garage(bea)) is False
    memberships.sync(_garage(bea))
    garage = _garage(bea)
    assert (garage.tier, garage.stripe_customer_id, garage.stripe_subscription_id) == ('free', None, None)


# ── Managing ────────────────────────────────────────────────

def test_manage_goes_to_stripes_pages(app, shop, bea, stripe):
    assert shop.post('/membership/manage').status_code == 404        # nothing to manage yet
    _join(shop, stripe)
    r = shop.post('/membership/manage')
    assert r.status_code == 303 and r.headers['Location'] == 'https://billing.stripe.test/cus_1'
    assert stripe.portals[0]['return_url'].endswith('/membership/back') and stripe.portals[0]['configuration'] == 'bpc_1'
    asked = stripe.configs['bpc_1']['_asked']
    assert asked['features[subscription_cancel][mode]'] == 'at_period_end'
    assert asked['features[subscription_update][products][0][product]'] == 'tmc-few'
    assert asked['features[subscription_update][products][1][product]'] == 'tmc-many'
    assert len([k for k in asked if '[prices]' in k]) == 4 and len(stripe.prices) == 4
    # Made once
    memberships._found.clear()
    shop.post('/membership/manage')
    assert len(stripe.configs) == 1
    # A member choosing another plan on the pricing page is sent there too, not to a second subscription
    r = shop.post('/membership/start', data={'tier': 'many', 'interval': 'year'})
    assert r.headers['Location'] == 'https://billing.stripe.test/cus_1' and len(stripe.sessions) == 1


def test_back_from_stripes_pages_picks_up_the_change(app, shop, bea, stripe):
    sub, _ = _join(shop, stripe)
    sub['cancel_at_period_end'] = True
    assert shop.get('/membership/back').headers['Location'].endswith('/account')
    assert _garage(bea).sub_ending is True


def test_stripe_down(app, shop, bea, stripe):
    stripe.down = True
    r = shop.post('/membership/start', data={'tier': 'few', 'interval': 'year', 'agree': '1'}, follow_redirects=True)
    assert 'Nothing was charged.' in r.get_data(as_text=True) and _garage(bea).tier == 'free'


# ── Leaving ─────────────────────────────────────────────────

def test_deleting_the_account_stops_the_subscription(app, shop, bea, stripe):
    from garagesystem import bcrypt
    user = _db.session.get(User, bea.id)
    user.password = bcrypt.generate_password_hash('correct horse').decode()
    _db.session.commit()
    sub, _ = _join(shop, stripe)
    # Stripe can't be told: nothing is deleted, so nobody is left paying for nothing
    stripe.down = True
    shop.post('/account/delete', data={'del-password': 'correct horse', 'del-confirm': 'DELETE'})
    assert _db.session.get(User, bea.id) is not None and sub['status'] == 'active'
    stripe.down = False
    shop.post('/account/delete', data={'del-password': 'correct horse', 'del-confirm': 'DELETE'})
    assert User.query.filter_by(email='bea@example.com').count() == 0 and sub['status'] == 'canceled'


def test_joining_needs_the_box_ticked(app, shop, bea, stripe):
    """Starting at once, with no refund once anything is fetched, is asked for
    before paying and kept with the membership."""
    page = shop.get('/pricing').get_data(as_text=True)
    assert page.count('name="agree" value="1" required') == 2 and "no refund once anything is fetched" in page
    r = shop.post('/membership/start', data={'tier': 'few', 'interval': 'year'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/pricing') and not stripe.sessions
    assert 'Tick the box to join' in shop.get('/pricing').get_data(as_text=True)
    sub, _ = _join(shop, stripe)
    sent = next(data for method, path, data, *_ in stripe.calls if (method, path) == ('POST', '/checkout/sessions'))
    assert sent['subscription_data[metadata][agreed_no_refund_once_fetched]'].startswith('20')
    assert 'nothing has yet been fetched for your cars' in ' '.join(shop.get('/terms').get_data(as_text=True).split())


# ── Google Analytics hears of it (garagesystem/analytics.py) ─

def test_analytics_hears_of_the_membership_journey(app, shop, bea, stripe):
    import json
    import re
    from datetime import date

    def events(html):
        return json.loads(re.search(r"data-events='([^']*)'", html).group(1))

    page = shop.get('/pricing').get_data(as_text=True)
    assert 'data-ga-submit' not in page and 'data-events' not in page       # off without a measurement id
    app.config['GA_MEASUREMENT_ID'] = 'G-TEST123456'

    # The pricing page lists the plans; each button says which plan and how it is paid
    page = shop.get('/pricing').get_data(as_text=True)
    listed, = events(page)
    assert listed['name'] == 'view_item_list' and listed['params']['item_list_id'] == 'memberships'
    assert [(i['item_id'], i['item_variant'], i['price']) for i in listed['params']['items']] == [
        ('few', 'year', 35.0), ('many', 'year', listed['params']['items'][1]['price'])]
    buttons = [json.loads(b) for b in re.findall(r"<button type=\"submit\" name=\"interval\"[^>]*data-ga-submit='([^']*)'", page)]
    assert len(buttons) == 4 and all(b['name'] == 'begin_checkout' for b in buttons)
    year = {'item_id': 'few', 'item_name': 'A Few', 'item_category': 'Membership', 'item_variant': 'year', 'price': 35.0, 'quantity': 1}
    assert buttons[0]['params'] == {'currency': 'EUR', 'value': 35.0, 'items': [year]}
    assert buttons[1]['params']['items'][0]['item_variant'] == 'month'

    # Joined: the account page they land on says so, once
    sub, back = _join(shop, stripe)
    bought, = [e for e in events(shop.get(back.headers['Location']).get_data(as_text=True)) if e['name'] == 'purchase']
    assert bought['params'] == {'currency': 'EUR', 'value': 35.0, 'items': [year],
                                'transaction_id': f'm{bea.garage.id}-{date.today():%Y%m%d}'}
    assert events(shop.get('/account').get_data(as_text=True)) == []

    # Cancelled on Stripe's pages, then thought better of it
    sub['cancel_at_period_end'] = True
    shop.get('/membership/back')
    assert events(shop.get('/account').get_data(as_text=True)) == [{'name': 'membership_cancel', 'params': {'tier': 'few'}}]
    sub['cancel_at_period_end'] = False
    shop.get('/membership/back')
    assert events(shop.get('/account').get_data(as_text=True)) == [{'name': 'membership_resume', 'params': {'tier': 'few'}}]
