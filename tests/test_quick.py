"""What is sold that isn't about a car in the garage: the VIN Decoder, and
a valuation by make and model. Paid for first, fetched once Stripe says so,
kept on the purchase, refunded if there is nothing to give."""
import json

import pytest

from garagesystem import db as _db, quick
from garagesystem.models import Car, Purchase
from tests.conftest import login
from tests.test_payments import Stripe, WEBHOOK_SECRET, api, buyer, shop, stripe   # noqa: F401 (fixtures)
from tests.test_reports import Answer, VALUATION

VIN = 'WMWXR31080TL12345'
DECODED = {'success': True, 'result': {
    'manufacturer_desc': 'MINI', 'model_range_desc': 'HATCH', 'model_desc': 'COOPER CLASSIC',
    'derivative_desc': '1.5 COOPER CLASSIC HATCHBACK 3dr PETROL MANUAL', 'body_type_desc': 'HATCHBACK',
    'fuel_type_desc': 'PETROL', 'transmission_desc': 'MANUAL', 'manufactured_year': 2020}}
MAKER = {'success': True, 'result': {
    'vehicle_identification_number': VIN, 'manufacturer_desc': 'MINI', 'oem_model_range_desc': 'Hatch (F56)',
    'oem_model_year': 2021, 'manufactured_year': 2020, 'oem_engine_desc': 'B38 A15 A', 'oem_drivetrain_desc': 'Front-wheel drive',
    'power_bhp': 136, 'power_kw': 100, 'oem_colour_desc': 'Moonwalk Grey metallic (B71)', 'oem_interior_trim_desc': 'Leather'}}
FOUND = {'success': True, 'result': {'search_results': [
    {'brego_derivative_id': 'aaa-111', 'brego_vehicle_description': 'VOLKSWAGEN GOLF 2.0 TDI Highline 5dr (2017 - 2020)'},
    {'brego_derivative_id': 'bbb-222', 'brego_vehicle_description': 'VOLKSWAGEN GOLF 1.6 TDI Comfortline 5dr (2017 - 2020)'}]}}


def _paths(api):
    return [url.replace('https://sandbox.example', '') for url, _ in api['calls']]


def test_the_vin_page_is_public_and_sells_to_a_visitor_with_no_account(app, stripe, api, monkeypatch):
    sent = []
    monkeypatch.setattr('garagesystem.mail.send_email', lambda to, subject, body, **more: sent.append((to, subject, body)) or True)
    anon = app.test_client()
    page = anon.get('/vin').get_data(as_text=True)
    assert 'VIN decoder' in page and '€1.99' in page and 'Decode this VIN' in page and 'What is a VIN?' in page
    assert 'application/ld+json' in page and 'rel="canonical" href="https://localhost/vin"' in page
    assert '/vin</loc>' in anon.get('/sitemap.xml').get_data(as_text=True)
    # Every report sold on its own is a page search engines are told of.
    listed = anon.get('/sitemap.xml').get_data(as_text=True)
    for path in ('/check', '/valuation', '/valuation/by-model', '/vin', '/services'):
        assert f'<loc>https://localhost{path}</loc>' in listed
    was, app.config['SYSTEM'] = app.config.get('SYSTEM'), 'PRODUCTION'          # development is noindex throughout
    by_model = anon.get('/valuation/by-model').get_data(as_text=True)
    app.config['SYSTEM'] = was
    assert 'name="robots"' not in by_model and 'rel="canonical" href="https://localhost/valuation/by-model"' in by_model
    assert '<title>Value a car by make and model, without the reg | ' in by_model and 'for €2.99' in by_model
    assert 'href="/vin">VIN decoder' in anon.get('/').get_data(as_text=True)
    # Not a VIN: said there, nothing asked of anybody
    assert '17 letters and digits' in anon.get('/vin?vin=NOTAVIN').get_data(as_text=True)
    # A VIN: the page becomes the order, with no account asked for
    page = anon.get('/vin?vin=wmwxr3-1080+tl12345').get_data(as_text=True)
    assert 'Pay €1.99' in page and 'name="agree"' in page and f'value="{VIN}"' in page and 'Decode this VIN' not in page
    assert 'What is a VIN?' in page and api['calls'] == [] and stripe.calls == []
    assert 'delivered straight away' in anon.post('/vin', data={'vin': VIN}, follow_redirects=True).get_data(as_text=True)
    r = anon.post('/vin', data={'vin': VIN, 'agree': '1'})
    assert r.status_code == 303 and r.headers['Location'].startswith('https://checkout.stripe.test/')
    purchase = Purchase.query.one()
    assert (purchase.user_id, purchase.kind, purchase.amount_cents) == (None, 'vin_decode', 199)
    asked = stripe.made('/checkout/sessions')[0][2]
    assert 'customer_email' not in asked and f'/vin?vin={VIN}' in asked['cancel_url']        # Stripe asks for the email itself
    # Paid: read straight away at its private address, which is also emailed
    stripe.pay(purchase.stripe_session_id)
    stripe.sessions[purchase.stripe_session_id]['customer_details'] = {'email': 'Buyer@Example.com'}
    api['answers'] = [Answer(DECODED), Answer(MAKER)]
    page = anon.get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert '2020 Mini Hatch' in page and 'Moonwalk Grey metallic (B71)' in page and 'Add this car to my garage' in page
    assert 'href="/account"' not in page
    purchase = Purchase.query.one()
    assert (purchase.status, purchase.email, purchase.user_id) == ('delivered', 'buyer@example.com', None)
    assert len(sent) == 1 and sent[0][0] == 'buyer@example.com' and f'/bought/{purchase.token}' in sent[0][2] and VIN in sent[0][2]
    # Another browser with the link reads it too, and nothing is fetched or sent twice
    assert 'Moonwalk Grey' in app.test_client().get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert len(api['calls']) == 2 and len(sent) == 1
    # Closed to the public: no page for a visitor
    app.config['REPORT_SALES_OPEN'] = False
    assert anon.get('/vin').status_code == 404
    assert '/vin</loc>' not in anon.get('/sitemap.xml').get_data(as_text=True)


def test_a_visitor_who_bought_one_keeps_it_by_making_an_account(app, buyer, stripe, api, monkeypatch):
    monkeypatch.setattr('garagesystem.mail.send_email', lambda *a, **k: True)
    anon = app.test_client()
    anon.post('/vin', data={'vin': VIN, 'agree': '1'})
    purchase = Purchase.query.one()
    stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer(DECODED), Answer(MAKER)]
    anon.get(f'/bought/{purchase.token}')
    # Adding the car needs a garage: off to make an account, and back to what they bought
    r = anon.post(f'/bought/{purchase.token}/add')
    assert r.status_code == 302 and '/login?next=/bought/' in r.headers['Location']     # /register while sign-up is open
    login(anon, buyer)
    with anon.session_transaction() as s:
        assert s['quick_bought'] == purchase.token
    page = anon.get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert Purchase.query.one().user_id == buyer.id and 'href="/account"' in page
    assert f'href="/bought/{purchase.token}">VIN Decoder' in anon.get('/account').get_data(as_text=True)
    page = anon.post(f'/bought/{purchase.token}/add', follow_redirects=True).get_data(as_text=True)
    assert 'placeholder="The plate on the car"' in page and f'value="{VIN}"' in page
    # Now it is in an account, the link alone no longer opens it
    assert app.test_client().get(f'/bought/{purchase.token}').status_code == 302


def test_a_vin_is_decoded_once_paid_for_and_read_again_from_the_account(shop, buyer, stripe, api):
    page = shop.get('/vin').get_data(as_text=True)
    assert 'Pay €1.99' in page and 'name="agree"' in page and 'Decode this VIN' not in page and 'What is a VIN?' not in page
    assert 'delivered straight away' in shop.post('/vin', data={'vin': VIN}, follow_redirects=True).get_data(as_text=True)
    r = shop.post('/vin', data={'vin': VIN, 'agree': '1'})
    assert r.status_code == 303 and r.headers['Location'].startswith('https://checkout.stripe.test/')
    purchase = Purchase.query.one()
    assert (purchase.kind, purchase.amount_cents, purchase.status, purchase.car_id) == ('vin_decode', 199, 'created', None)
    sent = stripe.made('/checkout/sessions')[0][2]
    assert sent['line_items[0][price_data][product_data][name]'] == 'VIN Decoder' and VIN in sent['line_items[0][price_data][product_data][description]']
    assert api['calls'] == []                                    # nothing is fetched until it is paid for
    # Coming back without paying: nothing taken, nothing fetched
    shop.get(f'/bought/{purchase.token}')
    assert api['calls'] == []
    stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer(DECODED), Answer(MAKER)]
    page = shop.get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert _paths(api) == ['/cartell/vindecoder/', '/ezyvin/vinlookup/']
    assert '2020 Mini Hatch' in page and 'Moonwalk Grey metallic (B71)' in page and '136 bhp / 100 kW' in page and VIN in page
    purchase = Purchase.query.one()
    assert purchase.status == 'delivered' and json.loads(purchase.details)['cost_cents'] == 54
    # Read again: not asked for again, and listed on the Account page
    assert 'Moonwalk Grey' in shop.get(f'/bought/{purchase.token}').get_data(as_text=True) and len(api['calls']) == 2
    account = shop.get('/account').get_data(as_text=True)
    assert f'href="/bought/{purchase.token}">VIN Decoder' in account and VIN in account and '€1.99' in account
    # And the car can be added from it, with only the plate to type
    page = shop.post(f'/bought/{purchase.token}/add', follow_redirects=True).get_data(as_text=True)
    assert 'placeholder="The plate on the car"' in page and f'value="{VIN}"' in page and 'value="MINI"' in page
    assert len(api['calls']) == 2                                # no second lookup for that


def test_a_vin_with_only_half_an_answer_is_still_delivered_and_one_with_none_is_refunded(shop, buyer, stripe, api):
    shop.post('/vin', data={'vin': VIN, 'agree': '1'})
    first = Purchase.query.one()
    stripe.pay(first.stripe_session_id)
    api['answers'] = [Answer(DECODED), Answer({}, 204)]
    page = shop.get(f'/bought/{first.token}').get_data(as_text=True)
    assert '2020 Mini Hatch' in page and 'Paint' not in page
    assert json.loads(Purchase.query.one().details)['cost_cents'] == 18 and stripe.refunds == []

    shop.post('/vin', data={'vin': 'WMWXR31080TL99999', 'agree': '1'})
    second = Purchase.query.order_by(Purchase.id.desc()).first()
    stripe.pay(second.stripe_session_id)
    api['answers'] = [Answer({}, 204), Answer({}, 204)]
    page = shop.get(f'/bought/{second.token}', follow_redirects=True).get_data(as_text=True)
    assert Purchase.query.get(second.id).status == 'refunded' and stripe.refunds == [f'pi_{second.stripe_session_id}']
    assert 'Nothing is on record for that VIN. You have been refunded €1.99.' in page


def test_stripes_own_call_delivers_it_too_and_only_once(app, shop, buyer, stripe, api):
    shop.post('/vin', data={'vin': VIN, 'agree': '1'})
    purchase = Purchase.query.one()
    paid = stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer(DECODED), Answer(MAKER)]
    from garagesystem import payments
    payments.handle_event({'type': 'checkout.session.completed', 'livemode': True, 'data': {'object': paid}})
    assert Purchase.query.one().status == 'delivered' and len(api['calls']) == 2
    shop.get(f'/bought/{purchase.token}')
    assert len(api['calls']) == 2


def test_somebody_elses_purchase_is_not_found(app, shop, buyer, stripe, api, client):
    shop.post('/vin', data={'vin': VIN, 'agree': '1'})
    purchase = Purchase.query.one()
    assert client.get(f'/bought/{purchase.token}').status_code == 404
    assert client.post(f'/bought/{purchase.token}/add').status_code == 404
    assert app.test_client().get(f'/bought/{purchase.token}').status_code == 302          # to log in


def test_an_administrator_orders_on_the_sites_credit(client, user, stripe, api):
    user.is_admin = True
    _db.session.commit()
    page = client.get('/vin').get_data(as_text=True)
    assert 'Get it for €0.54' in page and 'Pay by card instead' in page
    api['answers'] = [Answer(DECODED), Answer(MAKER)]
    page = client.post('/vin', data={'vin': VIN}, follow_redirects=True).get_data(as_text=True)
    assert '2020 Mini Hatch' in page and stripe.made('/checkout/sessions') == []
    assert (Purchase.query.one().amount_cents, Purchase.query.one().status) == (0, 'delivered')
    # Nothing found: no money to give back, and said plainly
    api['answers'] = [Answer({}, 204), Answer({}, 204)]
    page = client.post('/vin', data={'vin': 'WMWXR31080TL99999'}, follow_redirects=True).get_data(as_text=True)
    assert 'Nothing is on record for that VIN.' in page and stripe.refunds == []


def test_a_model_is_valued_with_no_registration(shop, buyer, stripe, api):
    assert 'Make and model' in shop.application.test_client().get('/valuation/by-model').get_data(as_text=True)   # no account needed
    page = shop.get('/valuation/by-model').get_data(as_text=True)
    assert 'Make and model' in page and 'name="version"' not in page and api['calls'] == []
    api['answers'] = [Answer(FOUND)]
    page = shop.get('/valuation/by-model?q=volkswagen+golf&year=2018').get_data(as_text=True)
    assert api['calls'][0] == ('https://sandbox.example/brego/ireland/search/v2',
                               {'vehicle_desc': 'volkswagen golf', 'first_registration_year': 2018})
    assert '2.0 TDI Highline' in page and 'value="bbb-222"' in page and 'Pay €2.99' in page
    # A version that wasn't on the list isn't taken
    api['answers'] = [Answer(FOUND)]
    page = shop.post('/valuation/by-model', data={'q': 'volkswagen golf', 'year': '2018', 'version': 'zzz', 'registered': '2018-03',
                                                  'mileage': '90000', 'unit': 'km', 'agree': '1'}).get_data(as_text=True)
    assert 'Choose the version from the list.' in page and Purchase.query.count() == 0
    api['answers'] = [Answer(FOUND)]
    r = shop.post('/valuation/by-model', data={'q': 'volkswagen golf', 'year': '2018', 'version': 'aaa-111', 'registered': '2018-03',
                                               'mileage': '60,000', 'unit': 'miles', 'agree': '1'})
    assert r.status_code == 303
    purchase = Purchase.query.one()
    assert (purchase.kind, purchase.amount_cents) == ('model_value', 299)
    stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer(VALUATION)]
    page = shop.get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert api['calls'][-1] == ('https://sandbox.example/brego/ireland/valuationfromid/v2',
                                {'brego_derivative_id': 'aaa-111', 'current_kms': 96561, 'registration_date': '2018-03-01'})
    assert 'VOLKSWAGEN GOLF 2.0 TDI Highline' in page and '€22,767' in page and '€17,239' in page and 'at 96,561 km' in page
    assert json.loads(Purchase.query.one().details)['cost_cents'] == 79
    assert f'href="/bought/{purchase.token}">Valuation' in shop.get('/account').get_data(as_text=True)


def test_a_model_with_no_valuation_is_refunded_and_a_search_with_nothing_says_so(shop, buyer, stripe, api):
    api['answers'] = [Answer({}, 204)]
    assert 'Nothing matched.' in shop.get('/valuation/by-model?q=delorean').get_data(as_text=True)
    api['answers'] = [Answer(FOUND)]
    shop.post('/valuation/by-model', data={'q': 'volkswagen golf', 'version': 'aaa-111', 'registered': '2018-03',
                                           'mileage': '90000', 'unit': 'km', 'agree': '1'})
    purchase = Purchase.query.one()
    stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer({'success': False, 'error': 'No data found'}, 404)]
    page = shop.get(f'/bought/{purchase.token}', follow_redirects=True).get_data(as_text=True)
    assert Purchase.query.one().status == 'refunded' and 'You have been refunded €2.99.' in page


def test_the_public_valuation_page_offers_the_way_without_a_registration(app, stripe, api, shop):
    assert 'No registration to hand?' in app.test_client().get('/valuation').get_data(as_text=True)
    assert 'href="/valuation/by-model"' in shop.get('/valuation').get_data(as_text=True)


def test_a_model_is_valued_by_a_visitor_with_no_account(app, stripe, api, monkeypatch):
    sent = []
    monkeypatch.setattr('garagesystem.mail.send_email', lambda to, subject, body, **more: sent.append((to, subject, body)) or True)
    anon = app.test_client()
    api['answers'] = [Answer(FOUND), Answer(FOUND)]
    assert 'Pay €2.99' in anon.get('/valuation/by-model?q=volkswagen+golf&year=2018').get_data(as_text=True)
    r = anon.post('/valuation/by-model', data={'q': 'volkswagen golf', 'year': '2018', 'version': 'aaa-111', 'registered': '2018-03',
                                               'mileage': '90000', 'unit': 'km', 'agree': '1'})
    assert r.status_code == 303
    purchase = Purchase.query.one()
    assert purchase.user_id is None and 'q=volkswagen+golf' in stripe.made('/checkout/sessions')[0][2]['cancel_url']
    stripe.pay(purchase.stripe_session_id)
    stripe.sessions[purchase.stripe_session_id]['customer_details'] = {'email': 'buyer@example.com'}
    api['answers'] = [Answer(VALUATION)]
    page = anon.get(f'/bought/{purchase.token}').get_data(as_text=True)
    assert 'VOLKSWAGEN GOLF 2.0 TDI Highline' in page and '€22,767' in page
    assert len(sent) == 1 and 'your Valuation' in sent[0][1] and f'/bought/{purchase.token}' in sent[0][2]


def test_a_visitor_whose_vin_is_unknown_is_refunded(app, stripe, api, monkeypatch):
    sent = []
    monkeypatch.setattr('garagesystem.mail.send_email', lambda *a, **k: sent.append(a) or True)
    anon = app.test_client()
    anon.post('/vin', data={'vin': VIN, 'agree': '1'})
    purchase = Purchase.query.one()
    stripe.pay(purchase.stripe_session_id)
    api['answers'] = [Answer({}, 204), Answer({}, 204)]
    page = anon.get(f'/bought/{purchase.token}', follow_redirects=True).get_data(as_text=True)
    assert Purchase.query.one().status == 'refunded' and 'You have been refunded €1.99.' in page and sent == []
