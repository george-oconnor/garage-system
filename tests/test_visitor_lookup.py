"""The plate box on the front page: a visitor looks their car up before they
have an account, sees a little of it, and takes it with them when they sign up."""
import json
import re
from datetime import datetime, timedelta

import pytest

from garagesystem import bcrypt, db as _db, mail
from garagesystem.account import purge_stale_data
from garagesystem.cars.lookup import VISITOR_CAR_WAITS, VISITOR_PER_DAY
from garagesystem.cars.utils import fetch_car_image
from garagesystem.models import Car, User, VehicleLookup
from garagesystem.tenancy import create_user_with_garage

FOUND = {'make': 'SKODA', 'model': 'OCTAVIA', 'variant': '1.6 TDI AMBITION', 'colour': 'Grey', 'fuel_type': 'DIESEL',
         'engine_size': '1.6', 'transmission': 'MANUAL', 'year': '2020', 'vin': 'TMBAG7NE0L0000001',
         'description': 'Skoda Octavia 1.6 TDI', 'nct_due_date': '2031-03-14', 'first_registration_date': '2020-01-15'}
RAW = json.dumps({'success': True, 'result': {
    'manufacturer_desc': 'SKODA', 'nct_due_date': '2031-03-14', 'body_type_desc': 'HATCHBACK', 'number_owners': 4,
    'engine_number': 'CXX123456', 'is_imported': True, 'power_bhp': 115, 'co2_gkm': 109}})
FORM = {'first_name': 'Mary', 'last_name': "O'Brien", 'email': 'mary@example.com', 'password': 'correct horse',
        'confirm_password': 'correct horse', 'accept_terms': 'y', 'with_car': '1'}


@pytest.fixture
def provider(app, monkeypatch):
    """Sign-up open, a provider in place, and a count of the paid calls made.
    Registrations starting 00 aren't found."""
    app.config.update(REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', ONEAUTOAPI_API_KEY='k',
                      VISITOR_LOOKUPS_PER_DAY=50)
    calls = []

    def fake(reg):
        calls.append(reg)
        if reg.startswith('00'):
            return None, 'Vehicle not found by One Auto API', '{}'
        return dict(FOUND), None, RAW

    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', fake)
    monkeypatch.setattr('garagesystem.cars.utils.fetch_car_image', lambda *a, **k: 'https://example.org/octavia.jpg')
    return calls


@pytest.fixture
def anon(app):
    return app.test_client()


def _look_up(client, reg, **kw):
    r = client.post('/lookup', data={'registration': reg}, follow_redirects=True, **kw)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_plate_box_only_when_it_can_work(app, anon, provider):
    page = anon.get('/').get_data(as_text=True)
    assert 'action="/lookup"' in page and 'Look up my car' in page and 'name="registration"' in page
    assert '#plate=' in page                  # the phone app's way in: /#plate=201D12345 fills the box and sends it
    app.config['VISITOR_LOOKUPS_PER_DAY'] = 0
    page = anon.get('/').get_data(as_text=True)
    assert 'action="/lookup"' not in page and 'Create a free account' in page
    assert anon.post('/lookup', data={'registration': '201D1'}).headers['Location'].endswith('/')
    app.config.update(VISITOR_LOOKUPS_PER_DAY=50, REGISTRATION_OPEN=False)
    assert 'action="/lookup"' not in anon.get('/').get_data(as_text=True)
    assert provider == []


def test_teaser_shows_a_little_and_signing_up_keeps_the_car(app, anon, provider):
    page = _look_up(anon, '201-d-12345')
    assert provider == ['201D12345']
    assert '<h1>2020 Skoda Octavia</h1>' in page and 'Dublin' in page
    assert '<span class="reg-plate">201-D-12345</span>' in page                       # the plate used everywhere else
    assert 'https://example.org/octavia.jpg' in page
    assert 'Add It To Your Garage' in page and 'action="/register"' in page and 'name="with_car"' in page
    # Enough to show the lookup is real...
    facts = dict(re.findall(r'<li><span>([^<]+)</span><strong>([^<]+)</strong></li>', page))
    assert facts == {'Version': '1.6 TDI Ambition', 'Body': 'Hatchback', 'Colour': 'Grey', 'Engine': '1.6 litre diesel',
                     'Gearbox': 'Manual', 'First registered': 'January 2020 in Dublin', 'NCT due': 'March 2031'}
    assert page[page.index('class="tmc-facts"'):page.index('</ul>')].count('NCT') == 1     # said once
    # ...with the rest held back, and some things never shown
    locked = page[page.index('class="locked"'):page.index('</ul>')]
    assert 'Power and CO₂' in locked and 'Motor tax estimate' in locked and 'Previous owners' in locked
    for never in ('TMBAG7NE0L0000001', 'CXX123456', '115', '109', 'mported'):
        assert never not in page, never
    assert 'name="robots" content="noindex' in page

    lookup = VehicleLookup.query.one()
    assert lookup.user_id is None and lookup.visitor_key and lookup.charged and '127.0.0.1' not in lookup.visitor_key

    r = anon.post('/register', data=FORM)
    assert 'Check your email' in r.get_data(as_text=True)
    user = User.query.filter_by(email='mary@example.com').one()
    car = Car.query.filter_by(garage_id=user.garage.id).one()
    assert (car.registration, car.make, car.model, car.year, car.color) == ('201D12345', 'SKODA', 'OCTAVIA', 2020, 'Grey')
    assert car.fuel_type == 'Diesel' and car.transmission == 'Manual'
    assert car.vin == 'TMBAG7NE0L0000001' and car.lookup_data == RAW and car.image_url == 'https://example.org/octavia.jpg'
    assert [i.name for i in car.schedule_items] == ['Service']
    lookup = VehicleLookup.query.one()
    assert lookup.user_id == user.id and lookup.garage_id == user.garage.id      # the first off their allowance

    # Confirming the address lets them straight in, onto the car
    link = re.search(r'https?://[^/]+(/verify/\S+)', mail.outbox[-1]['body']).group(1)
    assert 'Confirm my email' in anon.get(link).get_data(as_text=True)
    r = anon.post(link)
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/cars/{car.id}')
    page = anon.get(r.headers['Location']).get_data(as_text=True)
    assert 'Octavia' in page
    # The link has done its job: it doesn't log anyone else in afterwards
    other = app.test_client()
    assert other.post(link).headers['Location'].endswith('/login')
    assert other.get('/cars').status_code == 302
    # ...and the car isn't waiting for the next person on this browser
    assert provider == ['201D12345']


def test_one_visitor_gets_a_couple_a_day_and_the_site_has_a_cap(app, anon, provider):
    for n in range(VISITOR_PER_DAY):
        assert 'Skoda Octavia' in _look_up(anon, f'201D{n}')
    page = _look_up(anon, '191G77')
    assert len(provider) == VISITOR_PER_DAY and 'Skoda' not in page
    assert '2019, Galway' in page and "couldn't look this one up" in page and 'Create Your Garage' in page
    # Someone else still can, until the site's day is used up
    elsewhere = {'REMOTE_ADDR': '10.0.0.9'}
    assert 'Skoda Octavia' in _look_up(anon, '191G77', environ_base=elsewhere)
    app.config['VISITOR_LOOKUPS_PER_DAY'] = VISITOR_PER_DAY + 1
    assert 'Skoda' not in _look_up(anon, '191G78', environ_base={'REMOTE_ADDR': '10.0.0.10'})
    assert len(provider) == VISITOR_PER_DAY + 1
    # A plate somebody already looked up costs nothing, so it is always answered
    assert 'Skoda Octavia' in _look_up(anon, '201D0', environ_base={'REMOTE_ADDR': '10.0.0.11'})
    assert len(provider) == VISITOR_PER_DAY + 1
    # Tomorrow the visitor can look again
    VehicleLookup.query.update({VehicleLookup.date_added: datetime.utcnow() - timedelta(days=1, minutes=1)})
    _db.session.commit()
    app.config['VEHICLE_LOOKUP_CACHE_DAYS'] = 0
    assert 'Skoda Octavia' in _look_up(anon, '191G79')


def test_not_found_and_nonsense(app, anon, provider):
    page = _look_up(anon, '00D1')
    assert "couldn't look this one up" in page and 'Skoda' not in page
    anon.post('/register', data=FORM)
    user = User.query.filter_by(email='mary@example.com').one()
    assert Car.query.filter_by(garage_id=user.garage.id).count() == 0        # nothing to build a car from

    fresh = app.test_client()
    for nonsense in ('', '!!', 'DROP TABLE CARS; --'):
        page = _look_up(fresh, nonsense)
        assert 'Enter your registration' in page and 'Look up my car' in page
    assert provider == ['00D1']
    assert fresh.get('/your-car').headers['Location'].endswith('/')         # nothing looked up yet


def test_mistake_in_the_form_is_shown_beside_the_car(anon, provider):
    _look_up(anon, '201D12345')
    r = anon.post('/register', data=dict(FORM, confirm_password='something else'))
    page = r.get_data(as_text=True)
    assert 'Passwords must match' in page and '2020 Skoda Octavia' in page and 'Add It To Your Garage' in page
    assert User.query.filter_by(email='mary@example.com').count() == 0
    assert 'Check your email' in anon.post('/register', data=FORM).get_data(as_text=True)
    assert Car.query.filter_by(registration='201D12345').count() == 1


def test_existing_account_and_logged_in_people(app, anon, client, user, provider):
    # Someone with an account signs up again from the teaser: no second car, no hint
    _look_up(anon, '201D12345')
    r = anon.post('/register', data=dict(FORM, email='tester@example.com'))
    assert 'Check your email' in r.get_data(as_text=True)
    assert Car.query.count() == 0 and VehicleLookup.query.one().user_id is None
    # Logged in, the box isn't for you
    assert client.post('/lookup', data={'registration': '201D5'}).headers['Location'].endswith('/cars/new')
    assert client.get('/your-car').headers['Location'].endswith('/dashboard')
    assert provider == ['201D12345']


def test_visitor_is_forgotten_after_a_few_days(app, anon, provider):
    _look_up(anon, '201D12345')
    assert VehicleLookup.query.one().visitor_key
    purge_stale_data(now=datetime.utcnow() + timedelta(days=1))
    assert VehicleLookup.query.one().visitor_key
    purge_stale_data(now=datetime.utcnow() + timedelta(days=3))
    lookup = VehicleLookup.query.one()
    assert lookup.visitor_key is None and lookup.registration == '201D12345'


def test_admin_page_has_the_switch(app, client, provider):
    page = client.get('/settings').get_data(as_text=True)
    assert 'name="visitor_lookups_per_day"' in page and 'value="50"' in page and '0 of 50 home page today' in page


# ── Someone who already has an account ──────────────────────

@pytest.fixture
def paul(app):
    """An account that exists already, with a password."""
    user = create_user_with_garage('Paul', 'paul@example.com', bcrypt.generate_password_hash('correct horse').decode(),
                                   verified=True)
    _db.session.commit()
    return user


def _log_in(client, password='correct horse', **kw):
    return client.post('/login', data={'email': 'paul@example.com', 'password': password}, **kw)


def test_logging_in_beside_the_car_keeps_it(app, anon, provider, paul):
    page = _look_up(anon, '201D12345')
    # Both forms are on the page; the link swaps them without leaving it
    assert 'action="/login"' in page and 'data-show="login"' in page and 'Log in and add it' in page
    assert '<div id="login" hidden>' in page and '<div id="join">' in page
    assert 'In Your Garage' in page and 'Reminders before the NCT' in page      # what fills the space under the short form
    # Any other way to the login page comes back here, on the login form
    r = anon.get('/login')
    assert r.status_code == 302 and r.headers['Location'].endswith('/your-car?login=1')
    page = anon.get('/your-car?login=1').get_data(as_text=True)
    assert '<div id="login">' in page and '<div id="join" hidden>' in page and 'Skoda Octavia' in page
    # A wrong password is shown beside the car, which is still there
    page = _log_in(anon, 'wrong').get_data(as_text=True)
    assert 'Invalid email or password' in page and 'Skoda Octavia' in page and '<div id="login">' in page
    assert 'value="paul@example.com"' in page
    # The right one adds it and goes to it
    r = _log_in(anon)
    car = Car.query.filter_by(garage_id=paul.garage.id).one()
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/cars/{car.id}')
    assert car.registration == '201D12345' and car.image_url == 'https://example.org/octavia.jpg'
    assert '201D12345 added to your garage' in anon.get(r.headers['Location']).get_data(as_text=True)
    lookup = VehicleLookup.query.one()
    assert lookup.user_id == paul.id and _db.session.get(User, paul.id).lookups_made == 1
    # Looking the same car up again and logging in doesn't make a second one
    again = app.test_client()
    _look_up(again, '201-D-12345')
    assert _log_in(again).headers['Location'].endswith(f'/cars/{car.id}')
    assert Car.query.filter_by(garage_id=paul.garage.id).count() == 1 and provider == ['201D12345']


def test_a_forgotten_lookup_is_not_added_later(app, anon, provider, paul):
    _look_up(anon, '201D12345')
    with anon.session_transaction() as sess:
        looked_up = dict(sess['visitor_car'])
        looked_up['at'] = (datetime.utcnow() - VISITOR_CAR_WAITS - timedelta(minutes=1)).isoformat()
        sess['visitor_car'] = looked_up
    assert anon.get('/login').status_code == 200                         # the ordinary login page
    assert _log_in(anon).headers['Location'].endswith('/dashboard')
    assert Car.query.filter_by(garage_id=paul.garage.id).count() == 0


def test_logging_in_with_a_car_respects_the_tier(app, anon, provider, paul):
    app.config['TIERS_ENFORCED'] = True
    _db.session.add(Car(garage_id=paul.garage.id, registration='191G1', make='Ford', model='Focus'))
    _db.session.commit()
    _look_up(anon, '201D12345')
    r = _log_in(anon)
    assert r.headers['Location'].endswith('/pricing')
    assert 'One Car covers one car' in anon.get('/pricing').get_data(as_text=True)
    assert Car.query.filter_by(garage_id=paul.garage.id).count() == 1


# ── The picture ─────────────────────────────────────────────

class _Commons:
    """Wikimedia's search, answering with these file titles in this order."""
    def __init__(self, titles):
        self.titles, self.asked = titles, []

    def get(self, url, params=None, **kw):
        self.asked.append(params['gsrsearch'])
        pages = {str(900 - i): {'index': i + 1, 'title': title, 'imageinfo': [
            {'mime': 'image/jpeg', 'thumburl': 'https://img.example/' + title.split(':')[1].replace(' ', '_')}]}
            for i, title in enumerate(self.titles)}
        return type('Response', (), {'json': lambda self: {'query': {'pages': pages}}})()


@pytest.mark.parametrize('make, model, titles, expected', [
    # Irish records call an A-Class an "A SERIES"; a Black Series CLK is not one
    ('MERCEDES BENZ', 'A SERIES', ['File:Mercedes CLK 63 AMG Black Series.jpg', 'File:2019 Mercedes-Benz A180 AMG Line.jpg'],
     '2019_Mercedes-Benz_A180_AMG_Line.jpg'),
    ('MERCEDES BENZ', 'A SERIES', ['File:Mercedes CLK 63 AMG Black Series.jpg', 'File:Mercedes-Benz SLA concept.jpg'], None),
    ('MERCEDES BENZ', 'C SERIES', ['File:Mercedes-Benz C-Klasse W205.jpg'], 'Mercedes-Benz_C-Klasse_W205.jpg'),
    ('LAND ROVER', 'RANGE ROVER', ['File:Land Rover Discovery 3.jpg', 'File:Range Rover L322 front.jpg'], 'Range_Rover_L322_front.jpg'),
    ('SAAB', '9-3', ['File:Saab 9-5 Aero.jpg', 'File:Saab 9-3 SportCombi.jpg'], 'Saab_9-3_SportCombi.jpg'),
    ('BMW', '3 SERIES', ['File:BMW 5 Series G30.jpg', 'File:BMW 3 series E90.jpg'], 'BMW_3_series_E90.jpg'),
    ('SKODA', 'OCTAVIA', ['File:Skoda Fabia.jpg'], None),
])
def test_picture_must_be_named_for_the_model(monkeypatch, make, model, titles, expected):
    commons = _Commons(titles)
    monkeypatch.setattr('requests.get', commons.get)
    url = fetch_car_image(make, model, 2020)
    assert url == (('https://img.example/' + expected) if expected else None)
    assert commons.asked[0].endswith(' 2020')                             # the year is tried first


def test_picture_of_the_same_age_is_preferred(monkeypatch):
    titles = ['File:Range Rover Evoque 2016.jpg', 'File:2016 Range Rover Autobiography.jpg', 'File:Range Rover Vogue 2008 TDV8.jpg']
    monkeypatch.setattr('requests.get', _Commons(titles).get)
    assert fetch_car_image('LAND ROVER', 'RANGE ROVER', 2007).endswith('Range_Rover_Vogue_2008_TDV8.jpg')
    assert fetch_car_image('LAND ROVER', 'RANGE ROVER', 2007, same_age=True).endswith('Range_Rover_Vogue_2008_TDV8.jpg')
    # Nothing of that age: the garage takes the model anyway, a stranger's teaser goes without
    monkeypatch.setattr('requests.get', _Commons(titles[:2]).get)
    assert fetch_car_image('LAND ROVER', 'RANGE ROVER', 2007).endswith('Range_Rover_Evoque_2016.jpg')
    assert fetch_car_image('LAND ROVER', 'RANGE ROVER', 2007, same_age=True) is None
