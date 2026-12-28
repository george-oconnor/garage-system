"""Selling inside the phone app: the site's own pages in the app's browser,
and the sales made there marked as the app's (garagesystem/inapp.py)."""
import base64
import json

import pytest

from garagesystem import db as _db, inapp, memberships
from garagesystem.api import sign_in
from garagesystem.models import AppleToken, Garage, MembershipPayment, Purchase
from tests.test_memberships import Billing, WEBHOOK_SECRET
from tests.test_payments import _start, api, buyer, stripe  # noqa: F401  (fixtures)

from garagesystem import payments


def _apple_token(purchase_id='11111111-2222-3333-4444-555555555555', kind='IN_APP', **more):
    fields = {'appAppleId': 1234567890, 'bundleId': 'ie.toomanycars.app', 'tokenCreationDate': 1750896000000,
              'externalPurchaseId': purchase_id, 'tokenType': kind, 'tokenExpirationDate': 1782432000000, **more}
    return base64.urlsafe_b64encode(json.dumps(fields).encode()).decode().rstrip('=')


@pytest.fixture
def phone(app, buyer):
    """The buyer's phone: a client for the interface with its key, and a
    second client standing in for the app's browser."""
    _, key = sign_in(buyer, 'iPhone')
    return app.test_client(), {'Authorization': f'Bearer {key}'}, app.test_client()


def _open(phone, path, token=None):
    """Ask for a link and open it in the app's browser."""
    client, key, browser = phone
    r = client.post('/api/v1/web-link', headers=key, json={'path': path, 'purchase_token': token})
    assert r.status_code == 200, r.json
    return r.json['url'].replace('http://localhost', ''), browser


# ── The link ────────────────────────────────────────────────

def test_a_link_signs_the_apps_browser_in_once(phone, buyer):
    url, browser = _open(phone, f'/cars/{buyer.car_id}')
    assert browser.get(f'/cars/{buyer.car_id}').status_code == 302          # not signed in yet
    r = browser.get(url)
    assert r.status_code == 302 and r.headers['Location'] == f'/cars/{buyer.car_id}'
    shown = browser.get(f'/cars/{buyer.car_id}')
    page = shown.get_data(as_text=True)
    assert shown.status_code == 200
    assert '<body class="in-app">' in page                                    # no bar or footer of the site's
    # Spent: the same address does nothing for anyone else.
    from flask import current_app
    stranger = current_app.test_client()
    assert stranger.get(url).headers['Location'].endswith('/login')
    assert stranger.get(f'/cars/{buyer.car_id}').status_code == 302


def test_a_link_goes_nowhere_but_this_site(phone):
    client, key, _ = phone
    for path in ('https://evil.example/', '//evil.example', '', '/api/v1/me', None):
        r = client.post('/api/v1/web-link', headers=key, json={'path': path})
        assert r.status_code == 400 and r.json['error']['field'] == 'path', path
    assert client.post('/api/v1/web-link', headers=key, json={'path': '/pricing', 'purchase_token': 'rubbish'}
                       ).json['error']['field'] == 'purchase_token'
    assert client.post('/api/v1/web-link', json={'path': '/pricing'}).status_code == 401


def test_a_stale_or_made_up_link(app, phone, monkeypatch):
    url, browser = _open(phone, '/pricing')
    monkeypatch.setattr(inapp, 'LINK_LASTS', -1)
    assert browser.get(url).headers['Location'].endswith('/login')
    assert browser.get('/app/open/made-up').headers['Location'].endswith('/login')


def test_the_token_apple_gave_the_app_is_kept(phone, buyer):
    _open(phone, '/pricing', _apple_token())
    _open(phone, '/pricing', _apple_token())                                  # the same one again: still one
    _open(phone, '/pricing', _apple_token('SANDBOX-0000-1111'))
    kept = AppleToken.query.order_by(AppleToken.id).all()
    assert [(t.external_purchase_id, t.token_type, t.sandbox, t.user_id) for t in kept] == [
        ('11111111-2222-3333-4444-555555555555', 'IN_APP', False, buyer.id), ('SANDBOX-0000-1111', 'IN_APP', True, buyer.id)]
    assert kept[0].created_at.year == 2025 and kept[0].expires_at > kept[0].created_at


# ── What is bought there ────────────────────────────────────

def test_a_report_bought_in_the_app_is_marked_as_the_apps(phone, buyer, stripe, api):
    url, browser = _open(phone, f'/cars/{buyer.car_id}/reports/order/valuation', _apple_token())
    browser.get(url)
    assert _start(browser, buyer).status_code == 303
    bought = Purchase.query.one()
    assert bought.channel == 'ios' and bought.apple_token_id == AppleToken.query.one().id


def test_the_same_report_bought_on_the_website_is_not(app, buyer, stripe, api):
    from tests.conftest import login
    assert _start(login(app.test_client(), buyer), buyer).status_code == 303
    bought = Purchase.query.one()
    assert bought.channel is None and bought.apple_token_id is None


def test_a_membership_started_in_the_app_and_its_payments(app, phone, buyer, monkeypatch):
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, MEMBERSHIPS_OPEN=True,
                      TIERS_ENFORCED=True)
    fake = Billing()
    monkeypatch.setattr(payments.requests, 'request', fake.request)
    monkeypatch.setattr(memberships, '_found', {})
    url, browser = _open(phone, '/pricing', _apple_token())
    browser.get(url)
    r = browser.post('/membership/start', data={'tier': 'few', 'interval': 'month', 'agree': '1'})
    assert r.status_code == 303
    asked = fake.made('/checkout/sessions')[-1][2]
    token = AppleToken.query.one()
    assert asked['subscription_data[metadata][channel]'] == 'ios'
    assert asked['subscription_data[metadata][apple_token]'] == str(token.id)
    # Stripe makes the subscription, carrying what it was told about it.
    garage = _db.session.get(Garage, buyer.garage.id)
    memberships.apply(garage, {'id': 'sub_1', 'status': 'active', 'customer': garage.stripe_customer_id,
                               'metadata': {'channel': 'ios', 'apple_token': str(token.id)},
                               'items': {'data': [{'current_period_end': 1800000000,
                                                   'price': list(fake.prices.values())[0]}]}})
    assert garage.tier == 'few' and garage.sub_channel == 'ios' and garage.sub_apple_token_id == token.id
    # Each payment it takes is the app's too.
    monkeypatch.setattr(memberships, '_stripe', lambda *a, **k: {'data': [
        {'id': 'ch_1', 'status': 'succeeded', 'created': 1766000000, 'amount': 399, 'amount_refunded': 0}]})
    assert memberships.record_payments(garage) == 1
    paid = MembershipPayment.query.one()
    assert paid.channel == 'ios' and paid.apple_token_id == token.id
    # When it ends, the garage is nobody's in particular again.
    memberships.apply(garage, {'id': 'sub_1', 'status': 'canceled'})
    assert garage.tier == 'free' and garage.sub_channel is None and garage.sub_apple_token_id is None


def test_a_membership_started_on_the_website_is_not_the_apps(app, buyer, monkeypatch):
    from tests.conftest import login
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=True)
    fake = Billing()
    monkeypatch.setattr(payments.requests, 'request', fake.request)
    monkeypatch.setattr(memberships, '_found', {})
    r = login(app.test_client(), buyer).post('/membership/start', data={'tier': 'few', 'interval': 'month', 'agree': '1'})
    assert r.status_code == 303
    assert not any('channel' in k for k in fake.made('/checkout/sessions')[-1][2])


# ── What the app lists ──────────────────────────────────────

def test_the_shop_lists_plans_reports_and_what_was_bought(app, phone, buyer, stripe, api):
    app.config.update(MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=True)
    client, key, _ = phone
    body = client.get('/api/v1/shop', headers=key).json
    assert body['selling'] is True and body['plans_path'] == '/pricing'
    assert [(p['key'], p['month'], p['year'], p['cars'], p['current']) for p in body['plans']] == [
        ('few', 3.99, 35.0, 5, False), ('many', 7.99, 69.0, None, False)]
    by_key = {r['key']: r for r in body['reports']}
    assert by_key['history_check']['price'] == 19.99 and by_key['valuation']['price'] == 2.99
    assert by_key['valuation']['path'] == f'/cars/{buyer.car_id}/reports/order/valuation'
    assert by_key['valuation']['car_id'] == buyer.car_id and by_key['valuation']['have'] is None
    assert 'refresh' not in by_key                                             # not sold on its own
    assert body['bought'] == []
    # A check on any car by its plate: the page that takes ?registration=.
    assert body['by_plate'] == {'key': 'history_check', 'name': 'History Check', 'price': 19.99, 'path': '/check',
                                'about': by_key['history_check']['about']}
    link = client.post('/api/v1/web-link', headers=key, json={'path': '/check?registration=201D12345'}).json['url']
    assert link.startswith('http')


def test_the_shop_when_nothing_is_for_sale(phone):
    client, key, _ = phone
    body = client.get('/api/v1/shop', headers=key).json
    assert body == {'selling': False, 'plans': [], 'plans_path': '/pricing', 'reports': [], 'bought': [], 'kept': [],
                    'by_plate': None, 'saving': None, 'site_credit': False}


def test_the_shop_lists_every_report_the_cars_hold(phone, buyer):
    """Paid for by this person or not: a report an administrator ordered, or
    one somebody else in the garage bought, is the car's all the same."""
    from datetime import datetime
    from garagesystem.models import CarReport
    client, key, _ = phone
    check = {'result': {'report_details': {'report_summary': {'is_finance_outstanding': False, 'is_written_off': False}}}}
    _db.session.add_all([
        CarReport(car_id=buyer.car_id, kind='history_check', status='ready', mileage=80000,
                  raw_response=json.dumps(check), date_added=datetime(2026, 11, 2, 9)),
        CarReport(car_id=buyer.car_id, kind='valuation', status='pending', date_added=datetime(2026, 12, 1, 9)),
        CarReport(car_id=buyer.car_id, kind='build_sheet', status='expired', date_added=datetime(2026, 10, 1, 9)),
        CarReport(car_id=buyer.car_id, kind='schedule', status='failed', date_added=datetime(2026, 9, 1, 9)),
        CarReport(car_id=buyer.car_id, kind='no_longer_a_kind', status='ready', date_added=datetime(2026, 8, 1, 9)),
    ])
    _db.session.commit()
    body = client.get('/api/v1/shop', headers=key).json
    assert body['bought'] == []                                                # nothing was paid for here
    kept = body['kept']
    assert [(k['key'], k['status']) for k in kept] == [('valuation', 'pending'), ('history_check', 'ready'),
                                                        ('build_sheet', 'expired')]     # not the one that failed
    check = kept[1]
    assert check['name'] == 'History Check' and check['car_id'] == buyer.car_id and check['date'] == '2026-11-02'
    assert check['mileage'] == 80000 and check['says'] == 'no finance owed · never written off'
    assert check['path'] == f"/cars/{buyer.car_id}/reports/{check['id']}" and kept[0]['path']
    assert kept[2]['path'] is None                                             # nothing in it to open
