"""A History Check for a car you might buy: paid for first, with or without
an account, and collected into "Cars I'm Looking At"."""
import re

import pytest

from garagesystem import bcrypt, checks, db as _db, mail, payments
from garagesystem.cars import reports
from garagesystem.models import Car, CarReport, MaintenanceSchedule, MileageLog, Purchase, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.test_payments import FAILED, WEBHOOK_SECRET, Stripe, _event, _signed
from tests.test_reports import Answer, VALUATION
from tests.test_visitor_lookup import FOUND, RAW

CHECK = {'success': True, 'result': {'report_details': {
    'car_history_check_report_id': 'IET-12A34B',
    'report_summary': {'is_finance_outstanding': True, 'is_written_off': False, 'is_mileage_discrepancy': False},
    'report_details': {'vehicle_identity': {'number_owners': 2}, 'finance_data': {'finance_company': 'Acme Finance'}}}}}
FORM = {'first_name': 'Mary', 'last_name': "O'Brien", 'email': 'mary@example.com', 'password': 'correct horse',
        'confirm_password': 'correct horse', 'accept_terms': 'y'}
ORDER = {'mileage': '62,000', 'unit': 'miles', 'agree': '1'}


@pytest.fixture
def world(app, monkeypatch):
    """Live keys, sales open, sign-up open, and stand-ins for Stripe, the
    lookup provider and One Auto."""
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, REPORT_SALES_OPEN=True,
                      REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', ONEAUTOAPI_API_KEY='k',
                      ONEAUTOAPI_BASE_URL='https://sandbox.example', CAR_REPORTS_ENABLED=True, VISITOR_LOOKUPS_PER_DAY=50)
    stripe = Stripe()
    monkeypatch.setattr(payments.requests, 'request', stripe.request)
    state = {'stripe': stripe, 'lookups': [], 'answers': [], 'calls': []}

    def lookup(reg):
        state['lookups'].append(reg)
        return (None, 'Vehicle not found', '{}') if reg.startswith('00') else (dict(FOUND), None, RAW)

    def get(url, params=None, headers=None, timeout=None):
        state['calls'].append((url, params))
        return state['answers'].pop(0)
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lookup)
    monkeypatch.setattr('garagesystem.cars.utils.fetch_car_image', lambda *a, **k: 'https://example.org/octavia.jpg')
    monkeypatch.setattr(reports.requests, 'get', get)
    monkeypatch.setattr(reports.time, 'sleep', lambda s: None)
    return state


@pytest.fixture
def anon(app):
    return app.test_client()


def _pay(world, purchase, email='mary@example.com'):
    """The customer pays on Stripe's page, giving it their email."""
    world['stripe'].pay(purchase.stripe_session_id)['customer_details'] = {'email': email}


def _visitor_buys(anon, world, reg='201D12345', email='mary@example.com'):
    """Look the car up on the front page, order its check, pay. Returns the purchase."""
    anon.post('/lookup', data={'registration': reg})
    r = anon.post('/check', data=ORDER)
    assert r.status_code == 303 and r.headers['Location'].startswith('https://checkout.stripe.test/'), r.status_code
    purchase = Purchase.query.order_by(Purchase.id.desc()).first()
    _pay(world, purchase, email)
    return purchase


def _confirm(anon):
    """Open the link in the confirmation email and press its button."""
    link = re.search(r'https?://\S+/verify/\S+', mail.outbox[-1]['body']).group(0)
    return anon.post(link)


# ── Offered, or not ─────────────────────────────────────────

def test_only_offered_when_it_can_be_sold(app, anon, world):
    anon.post('/lookup', data={'registration': '201D12345'})
    page = anon.get('/your-car').get_data(as_text=True)
    assert 'Thinking Of Buying It?' in page and '€19.99' in page and 'href="/check"' in page
    page = anon.get('/check').get_data(as_text=True)
    assert '2020 Skoda Octavia' in page and 'Mileage in the advert' in page and 'Pay €19.99' in page
    assert "You'll create a free account to read it." in page

    # Test keys: a pretend card would buy a real check
    app.config['STRIPE_SECRET_KEY'] = 'sk_test_x'
    assert 'Thinking Of Buying It?' not in anon.get('/your-car').get_data(as_text=True)
    assert anon.get('/check').status_code == 404 and anon.post('/check', data=ORDER).status_code == 404
    app.config.update(STRIPE_SECRET_KEY='sk_live_x', REPORT_SALES_OPEN=False)
    assert anon.get('/check').status_code == 404
    assert Purchase.query.count() == 0


def test_check_has_a_public_page_that_search_engines_can_find(app, anon, world):
    """Someone searching for a car reg check lands on /check: a page about
    the check, with a plate box that leads straight to ordering one."""
    app.config.update(SITE_URL='https://cars.example', SYSTEM='PRODUCTION')     # development is noindex throughout
    r = anon.get('/check')
    page = r.get_data(as_text=True)
    head = page[:page.index('</head>')]
    assert r.status_code == 200 and '>Car history check by reg.<br>' in page
    assert '<title>Car reg check Ireland: car history check by reg | ' in head
    assert 'name="robots"' not in head and 'rel="canonical" href="https://cars.example/check">' in head
    assert 'outstanding finance, write-offs, mileage, owners' in head and '€19.99' in head     # the description, with the price
    assert '"@type": "FAQPage"' in head and '"price": "19.99"' in head
    assert 'How much does it cost?' in page and 'Mileage in the advert' not in page
    assert 'name="after" value="check"' in page and 'action="/lookup"' in page
    # Listed for search engines, at exactly that address: the pages under it are private
    assert '<loc>https://cars.example/check</loc>' in anon.get('/sitemap.xml').get_data(as_text=True)
    assert 'Allow: /check$\n' in anon.get('/robots.txt').get_data(as_text=True)
    # The front page says so too, and leads there, as does the footer
    front = anon.get('/').get_data(as_text=True)
    assert 'car reg check, service history, NCT and tax tracker</title>' in front
    assert 'Buy a car report, with no account' in front and front.count('href="/check"') == 2

    # A mistyped plate comes back here, not to the front page
    assert anon.post('/lookup', data={'registration': '!', 'after': 'check'}).headers['Location'].endswith('/check')
    # A car that is found goes straight to its order page, at the same address
    assert anon.post('/lookup', data={'registration': '201D12345', 'after': 'check'}).headers['Location'].endswith('/check')
    order = anon.get('/check').get_data(as_text=True)
    assert 'Mileage in the advert' in order and 'Car history check by reg.' not in order
    # One that isn't is shown as the front page's lookup would show it
    other = app.test_client()
    assert other.post('/lookup', data={'registration': '00D1', 'after': 'check'}).headers['Location'].endswith('/your-car')

    # Not on sale: no page, no listing, no links
    app.config['REPORT_SALES_OPEN'] = False
    fresh = app.test_client()
    assert fresh.get('/check').status_code == 404
    assert '/check' not in fresh.get('/sitemap.xml').get_data(as_text=True)
    assert '/check' not in fresh.get('/robots.txt').get_data(as_text=True)
    front = fresh.get('/').get_data(as_text=True)
    assert 'href="/check"' not in front and 'look up your car and track its NCT, tax and servicing</title>' in front


def test_valuation_has_a_public_page_that_leads_to_its_order_page(app, anon, world):
    """Someone searching for a car valuation lands on /valuation, whose plate
    box leads to the order form for that car. Someone who goes back and signs
    up first is still taken to the valuation, on the car's own order page."""
    from datetime import date
    app.config.update(SITE_URL='https://cars.example', SYSTEM='PRODUCTION')     # development is noindex throughout
    r = anon.get('/valuation')
    page = r.get_data(as_text=True)
    head = page[:page.index('</head>')]
    assert r.status_code == 200 and '>Car valuation by reg.<br>' in page
    assert '<title>Car valuation Ireland: value your car by reg | ' in head
    assert 'name="robots"' not in head and 'rel="canonical" href="https://cars.example/valuation">' in head
    assert 'to buy from a dealer and as a trade-in' in head and '€2.99' in head
    assert '"@type": "FAQPage"' in head and '"price": "2.99"' in head
    assert 'How is the car valued?' in page and '€3.99' in page                  # the forecast is offered too
    assert 'name="after" value="valuation"' in page and 'action="/lookup"' in page
    assert '<loc>https://cars.example/valuation</loc>' in anon.get('/sitemap.xml').get_data(as_text=True)
    assert 'Allow: /valuation\n' in anon.get('/robots.txt').get_data(as_text=True)
    assert anon.get('/').get_data(as_text=True).count('href="/valuation"') == 2    # a section, and the footer

    # A mistyped plate comes back here
    assert anon.post('/lookup', data={'registration': '!', 'after': 'valuation'}).headers['Location'].endswith('/valuation')
    # A car that is found goes to its order form, at the same address
    assert anon.post('/lookup', data={'registration': '201D12345', 'after': 'valuation'}).headers['Location'].endswith('/valuation')
    # Going back from it shows the car beside the sign-up form, which says where signing up leads
    beside = anon.get('/your-car').get_data(as_text=True)
    assert 'be taken straight to it' in beside and '€2.99' in beside
    # Signing up and confirming lands on the valuation's order page for that car
    anon.post('/register', data=FORM)
    r = _confirm(anon)
    car = Car.query.order_by(Car.id.desc()).first()
    order = f'/cars/{car.id}/reports/order/valuation'
    assert r.headers['Location'].endswith(order)
    # The car is new and has no mileage: the page asks for it, and saving it comes straight back
    page = anon.get(order).get_data(as_text=True)
    assert 'mileage today' in page and 'Pay €2.99' not in page
    reading = {'mileage': '52000', 'mileage_unit': 'km', 'date': date.today().isoformat()}
    assert anon.post(f'/cars/{car.id}/mileage/add', data={**reading, 'next': order}).headers['Location'].endswith(order)
    assert 'Pay €2.99' in anon.get(order).get_data(as_text=True)
    # Only to a page on this site
    r = anon.post(f'/cars/{car.id}/mileage/add', data={**reading, 'mileage': '52100', 'next': 'https://evil.example/x'})
    assert r.headers['Location'].endswith(f'/cars/{car.id}')

    # Someone logged in is pointed at their cars; the page isn't listed for them
    page = anon.get('/valuation').get_data(as_text=True)
    assert 'Choose a car to value' in page and 'action="/lookup"' not in page and '<meta name="robots" content="noindex">' in page

    # A lookup from the front page is for the garage, not a valuation
    other = app.test_client()
    other.post('/lookup', data={'registration': '201D12345', 'after': 'valuation'})
    other.post('/lookup', data={'registration': '201D12345'})
    assert 'be taken straight to it' not in other.get('/your-car').get_data(as_text=True)

    # Not on sale: no page, no listing, no links
    app.config['REPORT_SALES_OPEN'] = False
    fresh = app.test_client()
    assert fresh.get('/valuation').status_code == 404
    assert '/valuation' not in fresh.get('/sitemap.xml').get_data(as_text=True)
    assert 'href="/valuation"' not in fresh.get('/').get_data(as_text=True)


def test_a_visitor_buys_a_valuation_from_its_page(app, anon, world):
    """Paid for before there is an account, like the History Check; but the
    car is their own, so it goes into their garage as an ordinary car."""
    anon.post('/lookup', data={'registration': '201D12345', 'after': 'valuation'})
    page = anon.get('/valuation').get_data(as_text=True)
    assert '2020 Skoda Octavia' in page and 'mileage today' in page and 'Pay €2.99' in page
    assert 'Mileage in the advert' not in page and '<h1>Valuation</h1>' in page and "You'll create a free account" in page.replace('&#39;', "'")
    assert '>Car valuation by reg.<br>' in anon.get('/valuation?other=1').get_data(as_text=True)      # to value a different car
    # The mileage and the tick are needed
    assert 'mileage, in numbers' in anon.post('/valuation', data={'mileage': 'lots', 'agree': '1'}).get_data(as_text=True)
    assert 'Tick the box' in anon.post('/valuation', data={'mileage': '52000'}).get_data(as_text=True)
    assert Purchase.query.count() == 0

    r = anon.post('/valuation', data={'mileage': '52,000', 'unit': 'km', 'agree': '1'})
    assert r.status_code == 303 and r.headers['Location'].startswith('https://checkout.stripe.test/')
    purchase = Purchase.query.one()
    assert (purchase.kind, purchase.amount_cents, purchase.mileage, purchase.user_id) == ('valuation', 299, 52000, None)
    asked = world['stripe'].made('/checkout/sessions')[0][2]
    assert asked['success_url'].endswith(f'/collect/{purchase.token}') and asked['cancel_url'].endswith('/valuation')
    assert asked['line_items[0][price_data][product_data][name]'] == 'Valuation'

    # Back from Stripe: paid, held, nothing fetched, and a link in the post
    _pay(world, purchase)
    page = anon.get(f'/collect/{purchase.token}').get_data(as_text=True)
    assert 'Create Your Account To Read It' in page and '>Paid<' in page
    assert '<p class="tmc-due-head mb-0">Valuation</p>' in page and f'/collect/{purchase.token}?login=1' in page
    assert Purchase.query.one().status == 'held' and world['calls'] == []
    sent = mail.outbox[-1]
    assert f'/collect/{purchase.token}' in sent['body'] and 'your Valuation for 201D12345' in sent['subject']

    # Sign up and confirm: straight to the valuation
    anon.post('/register', data=FORM)
    assert Car.query.count() == 0
    world['answers'] = [Answer(VALUATION)]
    r = _confirm(anon)
    assert r.headers['Location'].endswith(f'/collect/{purchase.token}')
    r = anon.get(r.headers['Location'])
    car = Car.query.filter_by(registration='201D12345').one()
    report = CarReport.query.one()
    assert r.headers['Location'].endswith(f'/cars/{car.id}/reports/{report.id}')
    assert '€22,767' in anon.get(r.headers['Location']).get_data(as_text=True)
    purchase = Purchase.query.one()
    assert (purchase.status, purchase.car_id, purchase.report_id) == ('delivered', car.id, report.id)
    assert world['calls'][0][1]['current_kms'] == 52000
    # It is their own car: in the garage, with its mileage and a service schedule, not set apart
    log = MileageLog.query.filter_by(car_id=car.id).one()
    assert car.watching is False and (log.mileage, log.notes) == (52000, None)
    assert MaintenanceSchedule.query.filter_by(car_id=car.id).count() > 0
    assert 'Skoda' in anon.get('/dashboard').get_data(as_text=True)
    # The link keeps working, and is nobody else's way in
    assert anon.get(f'/collect/{purchase.token}').headers['Location'].endswith(f'/reports/{report.id}')
    assert '/login' in app.test_client().get(f'/collect/{purchase.token}').headers['Location']


def test_a_visitor_buys_a_valuation_with_its_forecast(app, anon, world):
    """The same form, switched to the forecast: it also asks how far the car
    is driven in a year, and the forecast is worked out at that."""
    # The page's plate box, come to for the forecast, leads to the forecast's form
    assert 'name="after" value="forecast"' in anon.get('/valuation?forecast=1').get_data(as_text=True)
    r = anon.post('/lookup', data={'registration': '201D12345', 'after': 'forecast'})
    assert r.headers['Location'].endswith('/valuation?forecast=1')
    plain = anon.get('/valuation').get_data(as_text=True)
    assert 'href="/valuation?forecast=1">Valuation with Forecast €3.99</a>' in plain and 'name="annual"' not in plain
    assert 'Pay €2.99' in plain and 'aria-current="true">Valuation €2.99</a>' in plain
    page = anon.get('/valuation?forecast=1').get_data(as_text=True)
    assert 'Pay €3.99' in page and 'name="annual"' in page and '<h1>Valuation with Forecast</h1>' in page
    assert 'aria-current="true">Valuation with Forecast €3.99</a>' in page

    # The yearly distance is needed, and has to be believable
    for annual in ('', 'lots', '900000'):
        r = anon.post('/valuation?forecast=1', data={'mileage': '52000', 'unit': 'km', 'annual': annual, 'agree': '1'})
        assert 'driven in a year, in numbers' in r.get_data(as_text=True), annual
    assert Purchase.query.count() == 0

    r = anon.post('/valuation?forecast=1', data={'mileage': '32,000', 'unit': 'miles', 'annual': '10,000', 'agree': '1'})
    assert r.status_code == 303
    purchase = Purchase.query.one()
    assert (purchase.kind, purchase.amount_cents, purchase.mileage) == ('forecast', 399, 51499)
    asked = world['stripe'].made('/checkout/sessions')[0][2]
    assert asked['success_url'].endswith(f'/collect/{purchase.token}') and asked['cancel_url'].endswith('/valuation?forecast=1')
    assert asked['line_items[0][price_data][product_data][name]'] == 'Valuation with Forecast'

    _pay(world, purchase)
    page = anon.get(f'/collect/{purchase.token}').get_data(as_text=True)
    assert '<p class="tmc-due-head mb-0">Valuation with Forecast</p>' in page
    assert 'your Valuation with Forecast for 201D12345' in mail.outbox[-1]['subject']
    anon.post('/register', data=FORM)
    now = dict(VALUATION['result'])
    world['answers'] = [Answer({'success': True, 'result': {
        'valuations': [now, {**now, 'retail_average_valuation': 20000}], 'vehicle_desc': 'Skoda'}})]
    r = anon.get(_confirm(anon).headers['Location'])
    report = anon.get(r.headers['Location']).get_data(as_text=True)
    assert 'In a year' in report and '€20,000' in report
    sent = world['calls'][0][1]
    assert (sent['current_kms'], sent['kms_per_annum']) == (51499, 16093)          # the 10,000 miles a year they gave
    car = Car.query.filter_by(registration='201D12345').one()
    assert car.watching is False and Purchase.query.one().status == 'delivered'
    # Not paying leads back to the forecast's form, not the plain valuation's
    again = app.test_client()
    again.post('/lookup', data={'registration': '211G777', 'after': 'forecast'})
    again.post('/valuation?forecast=1', data={'mileage': '30000', 'unit': 'km', 'annual': '12000', 'agree': '1'})
    unpaid = Purchase.query.order_by(Purchase.id.desc()).first()
    assert again.get(f'/collect/{unpaid.token}').headers['Location'].endswith('/valuation')


def test_everything_sold_is_on_one_page(app, anon, world, member):
    app.config.update(SITE_URL='https://cars.example', SYSTEM='PRODUCTION')
    page = anon.get('/services').get_data(as_text=True)
    assert '<title>Car reports by reg: history check, valuation and forecast | ' in page
    assert '<link rel="canonical" href="https://cars.example/services">' in page and 'noindex' not in page
    assert '"@type": "OfferCatalog"' in page and 'name="after" value="services"' in page
    # The three bought by reg, each with its price and a way to it
    for title, price, link in (('Car history check', '€19.99', '/check'), ('Car valuation', '€2.99', '/valuation'),
                               ('Valuation with forecast', '€3.99', '/valuation?forecast=1')):
        assert f'<h3>{title}</h3><strong>{price}</strong>' in page, title
        assert f'<a href="{link}" class="btn btn-primary">' in page, link
    # ...and the ones that need the car in a garage, with theirs
    for title, price in (('Dealer Service History', '€5.99'), ('Factory Build Sheet', '€4.99')):
        assert f'<h3>{title}</h3><strong>{price}</strong>' in page, title
    assert 'Service Schedule' not in page       # off sale: it came back empty for most cars
    assert 'Create a free garage' in page
    # ...and the two for a car with no plate to go by
    assert '<h3>VIN decoder</h3><strong>€1.99</strong>' in page and '<a href="/vin" class="btn btn-primary">Decode a VIN</a>' in page
    assert '<h3>Valuation by make and model</h3><strong>€2.99</strong>' in page and 'href="/valuation/by-model"' in page
    # The footer lists every report under its own heading
    footer = page[page.index('<footer'):page.index('</footer>')]
    assert '<h2>Reports</h2>' in footer and '<li><a href="/register">Create a free account</a></li>' in footer
    for link in ('/check', '/valuation', '/valuation?forecast=1', '/vin', '/valuation/by-model', '/services'):
        assert f'<li><a href="{link}">' in footer, link
    # Search engines are told, and the footer and the front page lead here
    assert '<loc>https://cars.example/services</loc>' in anon.get('/sitemap.xml').get_data(as_text=True)
    assert 'Allow: /services\n' in anon.get('/robots.txt').get_data(as_text=True)
    front = anon.get('/').get_data(as_text=True)
    assert front.count('href="/services"') == 2 and 'Valuation with forecast</h3><strong>€3.99' in front
    # ...with the two that go by no registration, and one card for the rest, which has no single price
    assert '<h3>VIN decoder</h3><strong>€1.99</strong>' in front and '<a href="/vin" class="btn btn-primary">Decode a VIN</a>' in front
    assert '<h3>Valuation by make and model</h3><strong>€2.99</strong>' in front and 'href="/valuation/by-model"' in front
    assert '<h3>For a car in your garage</h3></div>' in front and 'from €4.99 each' in front
    assert '<a href="/services" class="btn btn-primary">All services</a>' in front
    assert '<a href="/valuation?forecast=1" class="btn btn-primary">Value and forecast</a>' in front

    # A car looked up here is shown, and the cards then lead to its order forms
    assert anon.post('/lookup', data={'registration': '!', 'after': 'services'}).headers['Location'].endswith('/services')
    assert anon.post('/lookup', data={'registration': '201D12345', 'after': 'services'}).headers['Location'].endswith('/services')
    page = anon.get('/services').get_data(as_text=True)
    assert 'Buy for this car' in page and '201-D-12345' in page and 'name="after"' not in page
    assert 'Pay €3.99' in anon.get('/valuation?forecast=1').get_data(as_text=True)
    assert 'name="after" value="services"' in anon.get('/services?other=1').get_data(as_text=True)

    # Someone logged in values a car from its own page
    page = login(app.test_client(), member).get('/services').get_data(as_text=True)
    assert 'noindex' in page and page.count('<a href="/cars" class="btn btn-primary">Choose a car</a>') == 2
    assert '<a href="/check" class="btn btn-primary">Check a car</a>' in page and 'Go to your cars' in page
    # Gone when reports aren't sold
    app.config['REPORT_SALES_OPEN'] = False
    closed = app.test_client()
    assert closed.get('/services').status_code == 404
    front = closed.get('/').get_data(as_text=True)
    assert 'Buy a car report' not in front and 'href="/services"' not in front


def test_a_valuation_for_a_full_garage_and_one_that_fails(app, anon, world):
    # An account on the free plan that already has its one car: the valued car is set apart, not refused
    app.config['TIERS_ENFORCED'] = True
    user = create_user_with_garage('Mary', 'mary@example.com', bcrypt.generate_password_hash('correct horse').decode(), verified=True)
    _db.session.commit()
    _db.session.add(Car(garage_id=user.garage.id, registration='191C999', make='Ford', model='Focus', year=2019))
    _db.session.commit()
    anon.post('/lookup', data={'registration': '201D12345', 'after': 'valuation'})
    anon.post('/valuation', data={'mileage': '52000', 'unit': 'km', 'agree': '1'})
    purchase = Purchase.query.one()
    _pay(world, purchase)
    assert 'Log in and read it' in anon.get(f'/collect/{purchase.token}').get_data(as_text=True)
    world['answers'] = [Answer(VALUATION)]
    r = anon.post('/login', data={'email': 'mary@example.com', 'password': 'correct horse'})
    assert r.headers['Location'].endswith(f'/collect/{purchase.token}')
    assert '/reports/' in anon.get(r.headers['Location']).headers['Location']
    car = Car.query.filter_by(registration='201D12345').one()
    assert car.watching is True and Purchase.query.one().status == 'delivered'

    # One that can't be fetched is refunded; a car of their own stays in the garage, an empty watched one doesn't
    app.config['TIERS_ENFORCED'] = False
    other = app.test_client()
    other.post('/lookup', data={'registration': '211G777', 'after': 'valuation'})
    other.post('/valuation', data={'mileage': '30000', 'unit': 'km', 'agree': '1'})
    second = Purchase.query.order_by(Purchase.id.desc()).first()
    _pay(world, second, email='joe@example.com')
    other.get(f'/collect/{second.token}')
    other.post('/register', data={**FORM, 'email': 'joe@example.com', 'first_name': 'Joe'})
    world['answers'] = [Answer(FAILED, 404)]
    r = other.get(_confirm(other).headers['Location'])
    page = other.get(r.headers['Location']).get_data(as_text=True)
    assert 'You have been refunded €2.99.' in page
    assert Purchase.query.order_by(Purchase.id.desc()).first().status == 'refunded'
    assert Car.query.filter_by(registration='211G777').one().watching is False


def test_nothing_to_check_without_a_lookup(anon, world):
    assert anon.get('/check').status_code == 200                         # the public page about the check
    assert anon.post('/check', data=ORDER).headers['Location'].endswith('/check')
    anon.post('/lookup', data={'registration': '00D1'})                  # not found
    assert 'Thinking Of Buying It?' not in anon.get('/your-car').get_data(as_text=True)
    assert anon.post('/check', data=ORDER).headers['Location'].endswith('/your-car')
    assert Purchase.query.count() == 0


def test_the_mileage_and_the_tick_are_needed(anon, world):
    anon.post('/lookup', data={'registration': '201D12345'})
    for data, words in (({**ORDER, 'mileage': 'low'}, 'Enter the mileage from the advert'),
                        ({**ORDER, 'mileage': '0'}, 'Enter the mileage from the advert'),
                        ({'mileage': '62000', 'unit': 'km'}, 'Tick the box')):
        assert words in anon.post('/check', data=data).get_data(as_text=True)
    assert Purchase.query.count() == 0 and world['stripe'].calls == []


# ── Without an account ──────────────────────────────────────

def test_pay_then_sign_up_then_read_it(app, anon, world):
    purchase = _visitor_buys(anon, world)
    assert (purchase.registration, purchase.mileage, purchase.user_id, purchase.amount_cents) == ('201D12345', 99779, None, 1999)
    asked = world['stripe'].made('/checkout/sessions')[0][2]
    assert 'customer_email' not in asked and 'For 201D12345.' in asked['line_items[0][price_data][product_data][description]']
    assert asked['success_url'].endswith(f'/check/{purchase.token}')

    # Back from Stripe: paid, held, nothing fetched yet, and a link in the post
    page = anon.get(f'/check/{purchase.token}').get_data(as_text=True)
    assert 'Create Your Account To Read It' in page and '>Paid<' in page and '201-D-12345' in page
    assert 'value="mary@example.com"' in page                                # the address they gave Stripe
    purchase = Purchase.query.one()
    assert (purchase.status, purchase.email) == ('held', 'mary@example.com') and world['calls'] == []
    assert Car.query.filter_by(registration='201D12345').count() == 0
    sent = mail.outbox[-1]
    assert sent['to'] == 'mary@example.com' and f'/check/{purchase.token}' in sent['body'] and '201D12345' in sent['subject']

    # Sign up: the car is not added to their garage as their own
    r = anon.post('/register', data=FORM)
    assert 'Check your email' in r.get_data(as_text=True)
    assert Car.query.filter_by(registration='201D12345').count() == 0 and world['calls'] == []

    # Confirm the address: straight to the check
    world['answers'] = [Answer(CHECK)]
    r = _confirm(anon)
    assert r.headers['Location'].endswith(f'/check/{purchase.token}')
    r = anon.get(r.headers['Location'])
    car = Car.query.filter_by(registration='201D12345').one()
    report = CarReport.query.one()
    assert r.headers['Location'].endswith(f'/cars/{car.id}/reports/{report.id}')
    assert 'Acme Finance' in anon.get(r.headers['Location']).get_data(as_text=True)
    purchase = Purchase.query.one()
    user = User.query.filter_by(email='mary@example.com').one()
    assert (purchase.status, purchase.user_id, purchase.car_id, purchase.report_id) == ('delivered', user.id, car.id, report.id)
    assert car.watching is True and car.garage_id == user.garage.id and car.make == 'SKODA'
    assert world['calls'][0][1]['current_mileage'] == 62000                 # asked in miles, as Cartell wants
    assert MileageLog.query.filter_by(car_id=car.id).one().mileage == 99779
    assert MaintenanceSchedule.query.filter_by(car_id=car.id).count() == 0

    # In the garage it sits apart, and isn't counted as one of their cars
    page = anon.get('/cars').get_data(as_text=True)
    assert "Cars I'm Looking At" in page and 'No cars yet' in page and f'/cars/{car.id}/reports/{report.id}' in page
    # Its own page is cut down to what matters before buying
    page = anon.get(f'/cars/{car.id}').get_data(as_text=True)
    assert "A car you're looking at" in page and f'action="/cars/{car.id}/bought"' in page
    tabs = re.findall(r'data-bs-target="#(\w+)" type="button" role="tab"', page)
    assert tabs == ['reports', 'past', 'spec']
    assert 'class="tab-pane fade show active" id="reports"' in page and 'class="tab-pane fade" id="now"' in page
    header = page[page.index('cp-hero'):page.index('id="records"')]
    for owners in ('Add event', 'Log fill-up', 'Update mileage', 'Edit car', 'Next service', 'Insurance', 'Add a photo', 'Book now'):
        assert owners not in header, owners
    assert f'/cars/{car.id}/reports/{report.id}' in header and '>Remove<' in header
    assert 'Skoda' not in anon.get('/dashboard').get_data(as_text=True)
    # The link keeps working, and is nobody else's way in
    assert anon.get(f'/check/{purchase.token}').headers['Location'].endswith(f'/reports/{report.id}')
    assert '/login' in app.test_client().get(f'/check/{purchase.token}').headers['Location']
    assert len(world['calls']) == 1


def test_logging_in_to_an_account_you_already_have(app, anon, world):
    user = create_user_with_garage('Mary', 'mary@example.com', bcrypt.generate_password_hash('correct horse').decode(), verified=True)
    _db.session.commit()
    purchase = _visitor_buys(anon, world)
    assert 'Log in and read it' in anon.get(f'/check/{purchase.token}').get_data(as_text=True)
    world['answers'] = [Answer(CHECK)]
    r = anon.post('/login', data={'email': 'mary@example.com', 'password': 'correct horse'})
    assert r.headers['Location'].endswith(f'/check/{purchase.token}')
    assert '/reports/' in anon.get(r.headers['Location']).headers['Location']
    car = Car.query.filter_by(garage_id=user.garage.id).one()
    assert car.watching and Purchase.query.one().status == 'delivered'


def test_the_email_link_on_another_device(app, anon, world):
    """They paid on a phone and closed it; the webhook holds the check and the
    link in the email is the way back, with nothing in this browser's session."""
    anon.post('/lookup', data={'registration': '201D12345'})
    anon.post('/check', data=ORDER)
    purchase = Purchase.query.one()
    _pay(world, purchase, 'Mary@Example.com')
    session = world['stripe'].sessions[purchase.stripe_session_id]
    assert app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session))).status_code == 204
    assert Purchase.query.one().status == 'held' and len([m for m in mail.outbox if '/check/' in m['body']]) == 1
    # The same news twice sends one email
    app.test_client().post('/stripe/webhook', **_signed(_event('checkout.session.completed', session)))
    assert len([m for m in mail.outbox if '/check/' in m['body']]) == 1

    laptop = app.test_client()
    assert 'Create Your Account To Read It' in laptop.get(f'/check/{purchase.token}').get_data(as_text=True)
    laptop.post('/register', data=FORM)
    # ...and the confirmation is opened on a third, which knows nothing but the email address
    world['answers'] = [Answer(CHECK)]
    tablet = app.test_client()
    r = _confirm(tablet)
    assert r.headers['Location'].endswith(f'/check/{purchase.token}')
    assert '/reports/' in tablet.get(r.headers['Location']).headers['Location']
    assert Purchase.query.one().status == 'delivered'


def test_collected_once(app, anon, world):
    purchase = _visitor_buys(anon, world)
    anon.get(f'/check/{purchase.token}')
    one = create_user_with_garage('One', 'one@example.com', 'x', verified=True)
    two = create_user_with_garage('Two', 'two@example.com', 'x', verified=True)
    _db.session.commit()
    world['answers'] = [Answer(CHECK)]
    first, second = login(app.test_client(), one), login(app.test_client(), two)
    assert '/reports/' in first.get(f'/check/{purchase.token}').headers['Location']
    assert second.get(f'/check/{purchase.token}').status_code == 404
    assert len(world['calls']) == 1 and Car.query.filter_by(garage_id=two.garage.id).count() == 0


def test_refunded_if_it_cannot_be_fetched(app, anon, world):
    purchase = _visitor_buys(anon, world)
    anon.get(f'/check/{purchase.token}')
    anon.post('/register', data=FORM)
    world['answers'] = [Answer(FAILED, 404)]
    r = anon.get(_confirm(anon).headers['Location'])
    page = anon.get(r.headers['Location']).get_data(as_text=True)
    assert 'id="refundModal"' in page and 'You have been refunded €19.99.' in page
    purchase = Purchase.query.one()
    assert purchase.status == 'refunded' and world['stripe'].refunds == [f'pi_{purchase.stripe_session_id}']
    assert Car.query.filter_by(registration='201D12345').count() == 0       # no empty car left behind
    # Not fetched or refunded a second time
    anon.get(f'/check/{purchase.token}')
    assert len(world['calls']) == 1 and len(world['stripe'].refunds) == 1


def test_not_paid(anon, world):
    anon.post('/lookup', data={'registration': '201D12345'})
    anon.post('/check', data=ORDER)
    purchase = Purchase.query.one()
    r = anon.get(f'/check/{purchase.token}', follow_redirects=True)
    assert 'No payment was taken.' in r.get_data(as_text=True) and Purchase.query.one().status == 'created'
    assert anon.get('/check/' + 'x' * 43).status_code == 404 and anon.get('/check/short').status_code == 404
    assert mail.outbox == [] or all('/check/' not in m['body'] for m in mail.outbox)


# ── With an account ─────────────────────────────────────────

@pytest.fixture
def member(app, world):
    user = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True)
    _db.session.commit()
    return user


def test_a_member_checks_a_car(app, member, world):
    shop = login(app.test_client(), member)
    assert "Cars I'm Looking At" in shop.get('/cars').get_data(as_text=True)
    assert 'name="registration"' in shop.get('/check').get_data(as_text=True)
    assert shop.get('/check?registration=00D1').headers['Location'].endswith('/check')       # not found
    page = shop.get('/check?registration=201-D-12345').get_data(as_text=True)
    assert '2020 Skoda Octavia' in page and 'create a free account' not in page
    r = shop.post('/check', data={**ORDER, 'registration': '201D12345', 'unit': 'km', 'mileage': '99000'})
    assert r.status_code == 303
    purchase = Purchase.query.one()
    assert world['stripe'].made('/checkout/sessions')[0][2]['customer_email'] == 'bea@example.com'
    _pay(world, purchase, 'bea@example.com')
    world['answers'] = [Answer(CHECK)]
    r = shop.get(f'/check/{purchase.token}')
    car = Car.query.one()
    assert '/reports/' in r.headers['Location'] and car.watching and car.latest_mileage == 99000
    assert Purchase.query.one().status == 'delivered' and mail.outbox == []
    # Asking again for a car that is already here goes to its own page
    assert shop.get('/check?registration=201D12345').headers['Location'].endswith(f'/cars/{car.id}/reports/order/history_check')


def test_i_bought_it(app, member, world):
    app.config['TIERS_ENFORCED'] = True
    garage = member.garage
    mine = Car(garage_id=garage.id, registration='12D1', make='Ford', model='Focus')
    looking = Car(garage_id=garage.id, registration='201D12345', make='SKODA', model='OCTAVIA', watching=True)
    _db.session.add_all([mine, looking])
    _db.session.commit()
    shop = login(app.test_client(), member)
    # The free plan's one car is taken, and a car being looked at isn't it
    from garagesystem import tiers
    with app.test_request_context():
        assert tiers.room_for_a_car(garage) is False
    r = shop.post(f'/cars/{looking.id}/bought')
    assert _db.session.get(Car, looking.id).watching is True and r.status_code in (302, 303, 402, 403, 200)
    _db.session.delete(_db.session.get(Car, mine.id))
    _db.session.commit()
    shop.post(f'/cars/{looking.id}/bought')
    car = _db.session.get(Car, looking.id)
    assert car.watching is False and MaintenanceSchedule.query.filter_by(car_id=car.id).count() == 1
    page = shop.get('/cars').get_data(as_text=True)
    assert 'No cars yet' not in page and 'I bought it' not in page


def test_a_watched_car_is_left_out_of_reminders_and_the_whiteboard(app, member, world):
    from garagesystem.board.utils import sync_auto_tasks
    from garagesystem.models import Task
    from datetime import date
    looking = Car(garage_id=member.garage.id, registration='201D12345', make='SKODA', model='OCTAVIA', watching=True,
                  lookup_data=RAW.replace('2031-03-14', '2020-01-01'))
    _db.session.add(looking)
    _db.session.flush()
    _db.session.add(MaintenanceSchedule(car_id=looking.id, name='Service', interval_months=12, is_service=True,
                                        last_done_date=date(2020, 1, 1)))
    _db.session.commit()
    sync_auto_tasks(garage_id=member.garage.id)
    assert Task.query.filter_by(garage_id=member.garage.id).count() == 0
    # and adding it as your own while it's being looked at is caught, not a crash
    shop = login(app.test_client(), member)
    assert shop.get('/check?registration=201D12345').status_code == 302


# ── From the phone app, with no account ─────────────────────

def _apple_token(purchase_id='11111111-2222-3333-4444-555555555555'):
    import base64
    import json
    fields = {'appAppleId': 1234567890, 'bundleId': 'ie.toomanycars.app', 'tokenCreationDate': 1750896000000,
              'externalPurchaseId': purchase_id, 'tokenType': 'IN_APP', 'tokenExpirationDate': 1782432000000}
    return base64.urlsafe_b64encode(json.dumps(fields).encode()).decode().rstrip('=')


def test_the_app_is_told_what_a_visitor_can_buy(app, anon, world):
    offered = anon.get('/api/v1/start').json['reports']
    assert [(r['key'], r['name']) for r in offered] == [('history_check', 'History Check'), ('valuation', 'Valuation')]
    assert offered[0]['price'] == checks.price_cents() / 100 and offered[0]['about']
    assert offered[1]['price'] == checks.price_cents(None, checks.VALUATION) / 100
    # Nothing when reports aren't being sold
    app.config['REPORT_SALES_OPEN'] = False
    assert anon.get('/api/v1/start').json['reports'] == []
    assert anon.post('/api/v1/lookup/order', json={'registration': '201D12345', 'report': 'history_check'}).status_code == 404


def test_a_visitor_in_the_app_orders_a_check_for_the_car_they_looked_up(app, anon, world):
    from garagesystem.models import AppleToken
    phone, browser = app.test_client(), anon
    # Only for a car that was looked up, and only for what is on offer
    r = phone.post('/api/v1/lookup/order', json={'registration': '201D12345', 'report': 'history_check'})
    assert r.status_code == 404 and r.json['error']['field'] == 'registration' and world['lookups'] == []
    assert phone.post('/api/v1/lookup', json={'registration': '201-D-12345'}).json['car']['found'] is True
    assert phone.post('/api/v1/lookup/order', json={'registration': '201D12345', 'report': 'dealer_history'}).status_code == 404
    r = phone.post('/api/v1/lookup/order', json={'registration': '201D12345', 'report': 'history_check',
                                                 'purchase_token': 'not one'})
    assert r.status_code == 400 and r.json['error']['field'] == 'purchase_token'
    r = phone.post('/api/v1/lookup/order', json={'registration': '201-d-12345', 'report': 'history_check',
                                                 'purchase_token': _apple_token()})
    assert r.status_code == 200 and r.json['expires_in'] == 60 and world['lookups'] == ['201D12345']    # not looked up again
    token = AppleToken.query.one()
    assert token.user_id is None
    # The link takes the app's browser straight to the order page for that car, signed in as nobody
    url = r.json['url'].replace('http://localhost', '')
    opened = browser.get(url)
    assert opened.status_code == 302 and opened.headers['Location'] == '/check'
    page = browser.get('/check').get_data(as_text=True)
    assert 'Skoda Octavia' in page and '<body class="in-app">' in page
    # Paid for there, it is the app's sale, against the token the app sent
    r = browser.post('/check', data=ORDER)
    assert r.status_code == 303 and r.headers['Location'].startswith('https://checkout.stripe.test/')
    bought = Purchase.query.one()
    assert (bought.channel, bought.apple_token_id, bought.user_id) == ('ios', token.id, None)
    # Then an account to read it, as on the website
    _pay(world, bought)
    page = browser.get(f'/check/{bought.token}').get_data(as_text=True)
    assert 'name="confirm_password"' in page and 'Skoda Octavia' in page
    # A made-up or stale link opens nothing
    stranger = app.test_client()
    assert stranger.get('/app/order/nonsense').headers['Location'] == '/'
    assert stranger.get('/check').get_data(as_text=True).count('Skoda Octavia') == 0


def test_a_visitor_in_the_app_orders_a_valuation(app, anon, world):
    phone = app.test_client()
    phone.post('/api/v1/lookup', json={'registration': '201D12345'})
    r = phone.post('/api/v1/lookup/order', json={'registration': '201D12345', 'report': 'valuation'})
    opened = anon.get(r.json['url'].replace('http://localhost', ''))
    assert opened.status_code == 302 and opened.headers['Location'] == '/valuation'
    assert 'Skoda Octavia' in anon.get('/valuation').get_data(as_text=True)
    # Without a purchase token it is still marked as bought in the app
    world['answers'] = []
    r = anon.post('/valuation', data=ORDER)
    assert r.status_code == 303 and Purchase.query.one().channel == 'ios' and Purchase.query.one().apple_token_id is None
