"""Reports chosen and ordered on the app's own screens: a car looked up by
its plate, the order, Stripe's page and back (api.routes, api.pages)."""
from datetime import date

import pytest

from garagesystem import db as _db, payments
from garagesystem.api import sign_in
from garagesystem.models import AppleToken, Car, CarReport, MileageLog, Purchase, VehicleLookup
from tests.test_checks import CHECK, member, world  # noqa: F401  (fixtures)
from tests.test_inapp import _apple_token
from tests.test_payments import FAILED
from tests.test_reports import Answer, VALUATION

PLATE = '201-D-12345'


@pytest.fixture
def phone(app, member):
    _, key = sign_in(member, 'iPhone')
    client = app.test_client()

    class Phone:
        browser = app.test_client()

        def get(self, path):
            return client.get('/api/v1' + path, headers={'Authorization': f'Bearer {key}'})

        def post(self, where, **sent):
            return client.post('/api/v1' + where, json=sent, headers={'Authorization': f'Bearer {key}'})

        def put(self, where, **sent):
            return client.put('/api/v1' + where, json=sent, headers={'Authorization': f'Bearer {key}'})

        def order(self, report='history_check', price=19.99, **more):
            return self.post('/orders', **{'report': report, 'registration': PLATE, 'mileage': 90000, 'unit': 'km',
                                           'price': price, 'agree': True, **more})

        def follow(self, url):
            """The app's browser, from the link to wherever it stops on this site."""
            r = self.browser.get(url.replace('http://localhost', ''))
            while r.status_code in (302, 303) and not r.headers['Location'].startswith('https://checkout'):
                r = self.browser.get(r.headers['Location'].replace('http://localhost', ''))
            return r
    return Phone()


@pytest.fixture
def plans(app):
    app.config.update(MEMBERSHIPS_OPEN=True, TIERS_ENFORCED=True)


def _tier(member, tier):
    member.garage.tier = tier
    _db.session.commit()


# ── Choosing ────────────────────────────────────────────────

def test_a_plate_is_answered_with_the_car_and_its_reports(plans, phone, world):
    body = phone.post('/shop/plate', registration=PLATE).json
    assert body['car']['found'] and body['car']['name'] and body['car']['registration'] == '201D12345' and body['car_id'] is None
    assert [(r['key'], r['price'], r['plan_price'], r['asks_distance'], r['needs_mileage']) for r in body['reports']] == [
        ('history_check', 19.99, None, False, True), ('valuation', 2.99, 2.39, False, True), ('forecast', 3.99, 3.19, True, True),
        ('dealer_history', 5.99, 4.79, False, False), ('build_sheet', 4.99, 3.99, False, False)]
    assert body['later'] == []
    assert body['saving'] == {'plan': 'Too Many', 'percent': 20, 'month': 7.99}
    assert body['lookups_left'] == 2 and Car.query.count() == 0
    phone.post('/shop/plate', registration=PLATE)                      # a moment later: nothing more is used
    assert len(world['lookups']) == 1
    assert phone.post('/shop/plate', registration='!').status_code == 400


def test_someone_on_the_top_plan_has_the_discount_and_no_nudge(plans, phone, member):
    _tier(member, 'many')
    body = phone.post('/shop/plate', registration=PLATE).json
    assert [(r['price'], r['plan_price']) for r in body['reports']] == [
        (19.99, None), (2.39, None), (3.19, None), (4.79, None), (3.99, None)]
    assert body['saving'] is None and phone.get('/shop').json['saving'] is None


def test_no_saving_is_mentioned_while_plans_arent_sold(phone):
    body = phone.post('/shop/plate', registration=PLATE).json
    assert body['saving'] is None and all(r['plan_price'] is None for r in body['reports'])


def test_a_plate_the_register_doesnt_know(phone):
    body = phone.post('/shop/plate', registration='00D1').json
    assert body['car']['found'] is False and body['reports'] == [] and body['later'] == []


def test_a_car_already_in_the_garage(phone, member, world):
    car = Car(garage_id=member.garage.id, registration='201-D-12345', make='Skoda', model='Octavia', year=2020)
    _db.session.add(car)
    _db.session.commit()
    assert phone.post('/shop/plate', registration='201d12345').json['car_id'] == car.id and world['lookups'] == []


# ── Watching ────────────────────────────────────────────────

def test_a_looked_up_car_can_be_watched_for_nothing(plans, phone, member, world):
    assert phone.post('/cars/watch', registration=PLATE).status_code == 404            # not looked up yet
    assert phone.post('/cars/watch').status_code == 400 and Car.query.count() == 0
    phone.post('/shop/plate', registration=PLATE)
    r = phone.post('/cars/watch', registration=PLATE)
    assert r.status_code == 201, r.json
    sent, car = r.json['car'], Car.query.one()
    assert sent['id'] == car.id and sent['watching'] is True and sent['due'] == [] and sent['schedule'] == []
    assert car.garage_id == member.garage.id and car.registration == '201D12345' and car.lookup_data and car.vin
    assert (car.make, sent['make'], sent['model']) == ('SKODA', 'Skoda', 'Octavia')    # the register's capitals aren't shown
    assert len(world['lookups']) == 1 and Purchase.query.count() == 0                  # no second look-up, nothing owed
    again = phone.post('/cars/watch', registration='201d12345')
    assert again.status_code == 200 and again.json['car']['id'] == car.id and Car.query.count() == 1
    assert phone.post('/shop/plate', registration=PLATE).json['car_id'] == car.id
    phone.post('/shop/plate', registration='00D1')                                     # the register has nothing for it
    assert phone.post('/cars/watch', registration='00D1').status_code == 404


def test_a_watched_car_becomes_theirs(plans, phone, member):
    phone.post('/shop/plate', registration=PLATE)
    looking = phone.post('/cars/watch', registration=PLATE).json['car']['id']
    own = Car(garage_id=member.garage.id, registration='12D1', make='Ford', model='Focus')
    _db.session.add(own)                                                               # One Car is full: watching takes no room
    _db.session.commit()
    r = phone.post(f'/cars/{looking}/bought')
    assert r.status_code == 403 and r.json['error']['code'] == 'plan' and 'A Few' in r.json['error']['message']
    assert _db.session.get(Car, looking).watching is True
    _tier(member, 'few')
    r = phone.post(f'/cars/{looking}/bought')
    assert r.status_code == 200 and r.json['car']['watching'] is False
    assert [s['name'] for s in r.json['car']['schedule']] == ['Service']
    r = phone.post(f'/cars/{looking}/bought')                                          # pressed twice
    assert r.status_code == 200 and len(r.json['car']['schedule']) == 1


def test_saving_a_cars_details_as_shown_keeps_its_picture(phone, member):
    phone.post('/shop/plate', registration=PLATE)
    car = _db.session.get(Car, phone.post('/cars/watch', registration=PLATE).json['car']['id'])
    car.image_url = 'https://example.com/this-one.jpg'
    _db.session.commit()
    r = phone.put(f'/cars/{car.id}', registration=PLATE, make='Skoda', model='Octavia', year=2020)
    assert r.status_code == 200 and car.make == 'Skoda' and car.image_url == 'https://example.com/this-one.jpg'


def test_another_garages_watched_car_is_out_of_reach(phone, app):
    from garagesystem.tenancy import create_user_with_garage
    mary = create_user_with_garage('mary', 'mary@example.com', 'x', verified=True)
    _db.session.flush()
    theirs = Car(garage_id=mary.garage.id, registration='191D1', make='Ford', model='Focus', watching=True)
    _db.session.add(theirs)
    _db.session.commit()
    assert phone.post(f'/cars/{theirs.id}/bought').status_code == 404 and theirs.watching is True


def test_running_out_of_lookups_offers_the_next_plan(plans, phone, member):
    for n in range(3):
        assert phone.post('/shop/plate', registration=f'201D{n + 1}').status_code == 200
    r = phone.post('/shop/plate', registration='201D9')
    assert r.status_code == 403 and r.json['error'] == {
        'code': 'plan', 'message': "You've used the 3 plate lookups that come with One Car. A Few comes with 10 every 30 days."}
    assert phone.post('/shop/plate', registration='201D1').status_code == 200          # one already looked up is still there
    # The same when adding a car.
    added = phone.post('/cars/lookup', registration='201D9').json
    assert added['found'] is False and added['more_lookups'] == 'A Few comes with 10 every 30 days.'
    _tier(member, 'few')
    member.lookups_made = 0
    added = phone.post('/cars/lookup', registration='201D9').json
    assert added['found'] and added['more_lookups'] is None


def test_running_out_on_the_top_plan_offers_nothing(plans, phone, member):
    from datetime import datetime
    _tier(member, 'many')
    _db.session.add_all([VehicleLookup(user_id=member.id, garage_id=member.garage.id, registration=f'201D{n}', provider='oneauto',
                                       success=True, charged=True, date_added=datetime.utcnow()) for n in range(100, 130)])
    _db.session.commit()
    assert phone.post('/shop/plate', registration=PLATE).json['error'] == {
        'code': 'lookups', 'message': "You've used your 30 plate lookups for the last 30 days."}


def test_the_website_says_so_too(app, plans, member):
    from tests.conftest import login
    member.lookups_made = 3
    _db.session.commit()
    page = login(app.test_client(), member).get('/cars/new').get_data(as_text=True)
    assert 'A Few comes with 10 every 30 days.' in page and 'See the plans' in page


# ── Ordering ────────────────────────────────────────────────

def test_a_check_ordered_paid_for_and_read(phone, world):
    phone.post('/shop/plate', registration=PLATE)
    r = phone.order(purchase_token=_apple_token())
    assert r.status_code == 201, r.json
    purchase = Purchase.query.one()
    assert purchase.channel == 'ios' and purchase.apple_token_id == AppleToken.query.one().id and purchase.amount_cents == 1999
    # The browser goes straight on to Stripe's page.
    assert phone.follow(r.json['url']).headers['Location'].startswith('https://checkout.stripe.test/')
    assert phone.get(f'/orders/{purchase.id}').json == {
        'order': purchase.id, 'status': 'created', 'car_id': None, 'path': None, 'title': None, 'why': None, 'money': None, 'again': None}
    world['stripe'].pay(purchase.stripe_session_id)
    world['answers'] = [Answer(CHECK)]
    page = phone.browser.get(f'/app/paid/{purchase.id}').get_data(as_text=True)
    assert 'Your History Check is ready' in page and 'toomanycars://done' in page
    car = Car.query.one()
    assert car.watching and car.latest_mileage == 90000
    done = phone.get(f'/orders/{purchase.id}').json
    assert done['status'] == 'delivered' and done['path'] == f'/cars/{car.id}/reports/{done["path"].split("/")[-1]}'
    assert len(world['calls']) == 1                                     # asking again doesn't order again


def test_the_browser_shut_before_coming_back(phone, world):
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order().json['order']
    world['stripe'].pay(Purchase.query.one().stripe_session_id)
    world['answers'] = [Answer(CHECK)]
    assert phone.get(f'/orders/{order}').json['status'] == 'delivered'


def test_a_valuation_by_plate_is_of_a_car_being_looked_at(plans, phone, world):
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order('valuation', 2.99).json['order']
    world['stripe'].pay(Purchase.query.one().stripe_session_id)
    world['answers'] = [Answer(VALUATION)]
    assert phone.get(f'/orders/{order}').json['status'] == 'delivered'
    assert Car.query.one().watching                                     # the one space on the plan is still free


@pytest.mark.parametrize('report, price, answer', [
    ('dealer_history', 5.99, {'service_events': []}), ('build_sheet', 4.99, {'exterior_colour': 'GREY'})])
def test_a_report_asked_for_by_vin(plans, phone, world, report, price, answer):
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order(report, price, mileage=None).json['order']      # no reading is needed for it
    world['stripe'].pay(Purchase.query.one().stripe_session_id)
    world['answers'] = [Answer({'success': True, 'result': answer})]
    assert phone.get(f'/orders/{order}').json['status'] == 'delivered'
    car = Car.query.one()
    assert car.watching and car.latest_mileage is None
    assert world['calls'][0][1] == {'vehicle_identification_number': 'TMBAG7NE0L0000001'}


def test_no_vin_from_the_register(phone, world, monkeypatch):
    from tests.test_visitor_lookup import FOUND, RAW
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: ({**FOUND, 'vin': ''}, None, RAW))
    body = phone.post('/shop/plate', registration=PLATE).json
    assert [r['key'] for r in body['reports']] == ['history_check', 'valuation', 'forecast']
    assert body['later'] == ['Dealer Service History', 'Factory Build Sheet']
    assert phone.order('build_sheet', 4.99).json['error']['field'] == 'report' and Purchase.query.count() == 0


def test_one_that_cannot_be_fetched_is_refunded(phone, world):
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order().json['order']
    world['stripe'].pay(Purchase.query.one().stripe_session_id)
    world['answers'] = [Answer(FAILED, 400)]
    assert 'You have been refunded €19.99' in _signed_in(phone, order)
    assert phone.get(f'/orders/{order}').json['status'] == 'refunded' and Car.query.count() == 0


def _signed_in(phone, order):
    url = phone.post('/web-link', path=f'/app/paid/{order}').json['url']
    return phone.follow(url).get_data(as_text=True)


def test_backing_out_of_stripes_page(phone, world):
    phone.post('/shop/plate', registration=PLATE)
    assert 'No payment was taken' in _signed_in(phone, phone.order().json['order'])


def test_what_an_order_needs(plans, phone, world):
    assert phone.order().json['error']['field'] == 'registration'       # not looked up
    phone.post('/shop/plate', registration=PLATE)
    for sent, field in (({'agree': False}, 'agree'), ({'mileage': 'lots'}, 'mileage'), ({'price': 1}, 'price'),
                        ({'report': 'forecast', 'price': 3.99}, 'annual'), ({'report': 'refresh'}, 'report'),
                        ({'report': 'schedule', 'price': 4.99}, 'report'), ({'purchase_token': 'rubbish'}, 'purchase_token')):
        r = phone.order(**sent)
        assert r.status_code >= 400 and r.json['error']['field'] == field, (sent, r.json)
    assert Purchase.query.count() == 0
    assert phone.order('forecast', 3.99, annual=15000).status_code == 201


def test_a_car_in_the_garage(plans, phone, member, world):
    from datetime import date
    car = Car(garage_id=member.garage.id, registration='201D12345', make='Skoda', model='Octavia', year=2020)
    _db.session.add(car)
    _db.session.commit()
    listed = {r['key']: r for r in phone.get('/shop').json['reports']}
    assert listed['valuation']['needs_mileage'] and listed['valuation']['plan_price'] == 2.39
    assert listed['history_check']['plan_price'] is None and not listed['build_sheet']['needs_mileage']
    assert phone.order('valuation', 2.99, car_id=car.id).json['error']['code'] == 'needs'
    _db.session.add(MileageLog(car_id=car.id, date=date.today(), mileage=91000))
    _db.session.commit()
    assert {r['key']: r for r in phone.get('/shop').json['reports']}['valuation']['at_mileage'] == 91000
    assert phone.order('valuation', 2.99, car_id=car.id).status_code == 201
    purchase = Purchase.query.one()
    assert purchase.car_id == car.id and purchase.registration is None and purchase.channel == 'ios'
    assert phone.order('valuation', 2.99, car_id=999).status_code == 404


def test_an_order_is_its_buyers_alone(app, phone, world, user):
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order().json['order']
    from tests.conftest import login
    other = login(app.test_client(), user)
    assert other.get(f'/app/pay/{order}').status_code == 404 and other.get(f'/app/paid/{order}').status_code == 404
    _, key = sign_in(user, 'iPhone')
    assert app.test_client().get(f'/api/v1/orders/{order}', headers={'Authorization': f'Bearer {key}'}).status_code == 404


def test_stripe_not_answering(phone, monkeypatch):
    phone.post('/shop/plate', registration=PLATE)

    def broken(*a, **k):
        raise payments.PaymentError('down')
    monkeypatch.setattr(payments, 'open_page', broken)
    r = phone.order()
    assert r.status_code == 502 and 'Nothing was charged' in r.json['error']['message']


# ── On the site's own credit ────────────────────────────────

@pytest.fixture
def boss(phone, member):
    """An administrator with one car, read at 91,000 km."""
    member.is_admin = True
    car = Car(garage_id=member.garage.id, registration='201D1', make='Skoda', model='Octavia')
    _db.session.add(car)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=car.id, date=date.today(), mileage=91000))
    _db.session.commit()
    return car


def test_an_administrator_orders_on_the_sites_credit(phone, boss, world):
    body = phone.get('/shop').json
    assert body['site_credit'] is True
    assert {r['key']: r['site_cost'] for r in body['reports']}['valuation'] == 0.84
    world['answers'] = [Answer(VALUATION)]
    r = phone.post(f'/cars/{boss.id}/reports', report='valuation', cost=0.84)
    assert r.status_code == 201, r.json
    row = CarReport.query.one()
    assert r.json == {'report': row.id, 'status': 'ready', 'path': f'/cars/{boss.id}/reports/{row.id}'}
    assert (row.kind, row.mileage, row.cost_cents) == ('valuation', 91000, 84)
    assert Purchase.query.count() == 0 and world['stripe'].made('/checkout/sessions') == []


def test_nobody_else_can_use_the_sites_credit(phone, boss, member, world):
    member.is_admin = False
    _db.session.commit()
    body = phone.get('/shop').json
    assert body['site_credit'] is False and body['reports'] and all(r['site_cost'] is None for r in body['reports'])
    assert phone.post(f'/cars/{boss.id}/reports', report='valuation', cost=0.84).status_code == 404
    assert CarReport.query.count() == 0 and world['calls'] == []


def test_the_sites_credit_isnt_spent_by_mistake(app, phone, boss, world):
    def error(**sent):
        r = phone.post(f'/cars/{boss.id}/reports', **{'report': 'valuation', 'cost': 0.84, **sent})
        return r.status_code, r.json['error']['code']
    assert error(cost=0.5) == (409, 'price') and error(cost=None)[0] == 400
    assert error(report='nonsense') == (404, 'not_found')
    assert error(report='dealer_history', cost=3) == (409, 'needs')                    # no VIN
    app.config['CAR_REPORTS_DAILY_CAP_EUR'] = 0.5
    assert error() == (409, 'refused')
    assert CarReport.query.count() == 0 and world['calls'] == []
    app.config['CAR_REPORTS_DAILY_CAP_EUR'] = 20
    world['answers'] = [Answer(FAILED)]
    assert error() == (502, 'not_fetched')
    assert CarReport.query.one().cost_cents == 0
