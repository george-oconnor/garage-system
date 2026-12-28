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


def test_one_visitor_gets_so_many_a_day_and_the_site_has_a_cap(app, anon, provider):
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
    assert 'name="visitor_lookups_per_day"' in page and 'value="50"' in page
    assert '0 of 50 home page today' in client.get('/settings/cars').get_data(as_text=True)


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


def test_on_a_phone_the_form_asked_for_comes_before_the_car(app, anon, provider, paul):
    # Underneath the car, pressing Log in in the header looked as if it did nothing
    first = 'order-first order-lg-last'
    assert first not in _look_up(anon, '201D12345')
    assert first in anon.get('/login', follow_redirects=True).get_data(as_text=True)
    assert first in _log_in(anon, 'wrong').get_data(as_text=True)
    # So does a mistake in the sign-up form
    page = anon.post('/register', data=dict(FORM, confirm_password='something else')).get_data(as_text=True)
    assert first in page and 'Passwords must match' in page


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


# ── The same, from the phone app's own screens (garagesystem/api) ───

SIGN_UP = {'first_name': 'Mary', 'last_name': "O'Brien", 'email': 'Mary@Example.com', 'password': 'correct horse',
           'accept_terms': True}


@pytest.fixture
def robot(app, monkeypatch):
    """The robot check switched on, with Cloudflare answering yes to 'human'
    only. Returns the answers it was asked about."""
    app.config.update(TURNSTILE_SITE_KEY='site-key', TURNSTILE_SECRET_KEY='secret')
    asked = []

    class Answer:
        def __init__(self, ok):
            self.ok = ok

        def json(self):
            return {'success': self.ok}

    def fake(url, data=None, timeout=None):
        asked.append(data['response'])
        return Answer(data['response'] == 'human')

    monkeypatch.setattr('garagesystem.users.utils.requests.post', fake)
    return asked


def test_the_app_is_told_what_its_welcome_can_offer(app, anon, provider):
    r = anon.get('/api/v1/start')                          # no key: there is nobody to have one yet
    assert r.status_code == 200 and r.json == {'sign_up': True, 'lookup': True, 'reports': [], 'robot_check': None}
    assert anon.get('/api/v1/robot-check').status_code == 404
    app.config['VISITOR_LOOKUPS_PER_DAY'] = 0
    assert anon.get('/api/v1/start').json == {'sign_up': True, 'lookup': False, 'reports': [], 'robot_check': None}
    app.config['REGISTRATION_OPEN'] = False
    assert anon.get('/api/v1/start').json == {'sign_up': False, 'lookup': False, 'reports': [], 'robot_check': None}
    assert anon.post('/api/v1/lookup', json={'registration': '201D12345'}).json['error']['code'] == 'closed'
    assert anon.post('/api/v1/register', json=SIGN_UP).json['error']['code'] == 'closed'
    assert provider == [] and User.query.filter_by(email='mary@example.com').count() == 0


def test_the_app_looks_a_car_up_and_signing_up_keeps_it(app, anon, provider):
    r = anon.post('/api/v1/lookup', json={'registration': '201-d-12345'})
    assert r.status_code == 200 and provider == ['201D12345']
    car = r.json['car']
    assert car['found'] and car['registration'] == '201D12345' and car['name'] == '2020 Skoda Octavia'
    assert car['year'] == 2020 and car['county'] == 'Dublin' and car['picture'] == 'https://example.org/octavia.jpg'
    assert {f['label']: f['value'] for f in car['facts']} == {
        'Version': '1.6 TDI Ambition', 'Body': 'Hatchback', 'Colour': 'Grey', 'Engine': '1.6 litre diesel',
        'Gearbox': 'Manual', 'First registered': 'January 2020 in Dublin', 'NCT due': 'March 2031'}
    for never in ('TMBAG7NE0L0000001', 'CXX123456', '115', '109', 'mported'):       # as on the page
        assert never not in r.get_data(as_text=True), never
    lookup = VehicleLookup.query.one()
    assert lookup.user_id is None and lookup.visitor_key and lookup.charged

    anon.post('/api/v1/lookup', json={'registration': '201D12345'})
    assert provider == ['201D12345']                        # the second look is from the record

    r = anon.post('/api/v1/register', json=dict(SIGN_UP, registration='201D12345'))
    assert r.status_code == 201 and r.json == {'email': 'mary@example.com'}
    mary = User.query.filter_by(email='mary@example.com').one()
    assert not mary.is_verified and mary.terms_accepted_at and mary.first_name == 'Mary'
    assert bcrypt.check_password_hash(mary.password, 'correct horse')
    assert '/verify/' in mail.outbox[-1]['body']
    car = Car.query.filter_by(garage_id=mary.garage.id).one()
    assert car.registration == '201D12345' and car.make and car.model
    assert VehicleLookup.query.one().user_id == mary.id     # the lookup is theirs now
    # Nothing is signed in: the account is confirmed from the email first.
    r = anon.post('/api/v1/login', json={'email': 'mary@example.com', 'password': 'correct horse'})
    assert r.status_code == 403 and r.json['error']['code'] == 'unconfirmed'


def test_the_app_is_told_plainly_when_there_is_no_car_to_show(app, anon, provider):
    r = anon.post('/api/v1/lookup', json={'registration': '00-D-1'})
    assert r.status_code == 200 and r.json['car']['found'] is False and r.json['car']['facts'] == []
    r = anon.post('/api/v1/lookup', json={'registration': '!!'})
    assert r.status_code == 400 and r.json['error']['field'] == 'registration'
    assert anon.post('/api/v1/lookup', json={}).status_code == 400
    # An account all the same, with nothing in its garage.
    r = anon.post('/api/v1/register', json=dict(SIGN_UP, registration='00D1'))
    assert r.status_code == 201
    assert Car.query.count() == 0 and User.query.filter_by(email='mary@example.com').count() == 1
    # A plate nobody looked up isn't added either.
    r = anon.post('/api/v1/register', json=dict(SIGN_UP, email='pat@example.com', registration='191D999'))
    assert r.status_code == 201 and Car.query.count() == 0 and provider == ['00D1']


def test_the_apps_sign_up_keeps_the_pages_rules(app, anon, provider):
    for change, field in (({'password': 'short'}, 'password'), ({'email': 'not an address'}, 'email'),
                          ({'first_name': ''}, 'first_name'), ({'last_name': '<b>x</b>'}, 'last_name'),
                          ({'accept_terms': False}, 'accept_terms')):
        r = anon.post('/api/v1/register', json=dict(SIGN_UP, **change))
        assert r.status_code == 400 and r.json['error']['field'] == field, change
    assert User.query.filter_by(email='mary@example.com').count() == 0 and mail.outbox == []
    people = User.query.count()

    assert anon.post('/api/v1/register', json=SIGN_UP).status_code == 201
    User.query.filter_by(email='mary@example.com').one().email_verified_at = datetime.utcnow()
    _db.session.commit()
    first = len(mail.outbox)
    # An address that has an account gets the same answer, and an email instead of a second account.
    r = anon.post('/api/v1/register', json=dict(SIGN_UP, password='another password'))
    assert r.status_code == 201 and r.json == {'email': 'mary@example.com'}
    assert User.query.count() == people + 1 and len(mail.outbox) == first + 1
    assert bcrypt.check_password_hash(User.query.filter_by(email='mary@example.com').one().password, 'correct horse')


def test_the_app_passes_the_same_robot_check(app, anon, provider, robot):
    start = anon.get('/api/v1/start').json
    assert start['robot_check'].endswith('/api/v1/robot-check')
    page = anon.get('/api/v1/robot-check')
    assert page.status_code == 200 and '"site-key"' in page.get_data(as_text=True)
    assert 'messageHandlers.robot' in page.get_data(as_text=True)

    for sent in ({}, {'robot': 'a script'}, {'robot': 7}):
        r = anon.post('/api/v1/lookup', json=dict(sent, registration='201D12345'))
        assert r.status_code == 403 and r.json['error']['code'] == 'robot', sent
        r = anon.post('/api/v1/register', json=dict(SIGN_UP, **sent))
        assert r.status_code == 403 and r.json['error']['code'] == 'robot', sent
    assert provider == [] and User.query.filter_by(email='mary@example.com').count() == 0

    r = anon.post('/api/v1/lookup', json={'registration': '201D12345', 'robot': 'human'})
    assert r.status_code == 200 and r.json['car']['found'] and provider == ['201D12345']
    assert anon.post('/api/v1/register', json=dict(SIGN_UP, robot='human')).status_code == 201
    assert robot[-2:] == ['human', 'human']


def test_trouble_with_the_apps_robot_check_is_passed_on(app, anon, provider, robot, monkeypatch):
    """Nothing crashes when the check fails, so it is said out loud: a
    warning to Sentry for an answer turned down, and for whatever the
    check's own page reports from inside the app."""
    said = []
    monkeypatch.setattr('sentry_sdk.capture_message', lambda message, level=None, **k: said.append((level, message)))
    page = anon.get('/api/v1/robot-check').get_data(as_text=True)
    assert '"/api/v1/robot-check/trouble"' in page and 'turnstile.remove(widget)' in page

    # The app's check gave it nothing to send
    assert anon.post('/api/v1/lookup', json={'registration': '201D12345'}).status_code == 403
    assert said[-1] == ('warning', "The app's robot check: turned down (no answer sent)")
    # Cloudflare said no, in its own words
    class No:
        def json(self):
            return {'success': False, 'error-codes': ['timeout-or-duplicate']}
    monkeypatch.setattr('garagesystem.users.utils.requests.post', lambda *a, **k: No())
    assert anon.post('/api/v1/lookup', json={'registration': '201D12345', 'robot': 'used'}).status_code == 403
    assert said[-1] == ('warning', "The app's robot check: turned down (timeout-or-duplicate)")
    assert provider == []

    # The page inside the app: the check never answered, with the last thing it said was wrong
    r = anon.post('/api/v1/robot-check/trouble', json={'what': 'no answer', 'error': '300030'})
    assert r.status_code == 204 and said[-1] == ('warning', "The app's robot check: no answer (300030)")
    # Anything at all can be posted here, so it is cut down to plain words
    r = anon.post('/api/v1/robot-check/trouble', json={'what': '<b>No Answer</b>\n' + 'x' * 500, 'error': {'a': 1}})
    assert r.status_code == 204 and len(said[-1][1]) < 240 and '<' not in said[-1][1] and '\n' not in said[-1][1]
    assert anon.post('/api/v1/robot-check/trouble', data='not json').status_code == 204
    # ...and only a few times an hour from one address
    from garagesystem import limiter
    limiter.enabled = True
    limiter.reset()
    try:
        codes = [anon.post('/api/v1/robot-check/trouble', json={'what': 'no answer'}).status_code for _ in range(7)]
        assert codes == [204] * 6 + [429]
    finally:
        limiter.enabled = False


def test_the_pages_robot_check_still_reads_its_form(app, anon, provider, robot):
    _look_up(anon, '201D12345')
    assert provider == []                                   # no answer on the form: no look-up
    r = anon.post('/lookup', data={'registration': '201D12345', 'cf-turnstile-response': 'human'}, follow_redirects=True)
    assert r.status_code == 200 and provider == ['201D12345'] and robot[-1] == 'human'


def test_a_page_come_back_to_asks_for_a_fresh_robot_check(app, anon, provider, robot):
    """Each answer is good once, and the browser's back button brings the page back with the spent one."""
    page = anon.get('/').get_data(as_text=True)
    assert 'id="plate-check" class="cf-turnstile' in page and 'data-expired-callback="tmcPlateGone"' in page
    assert "addEventListener('pageshow'" in page and "turnstile.reset('#plate-check')" in page
    assert "addEventListener('pageshow'" in anon.get('/register').get_data(as_text=True)


def test_confirming_from_the_apps_link_goes_back_to_the_app(app, anon, provider):
    assert anon.post('/api/v1/register', json=SIGN_UP).status_code == 201
    link = re.search(r'https?://\S+/verify/\S+', mail.outbox[-1]['body']).group(0)
    assert link.endswith('?via=app')
    path = link[link.index('/verify/'):]
    page = anon.get(path)                                   # opening it only asks, as ever
    assert page.status_code == 200 and 'Confirm my email' in page.get_data(as_text=True)
    assert not User.query.filter_by(email='mary@example.com').one().is_verified
    done = anon.post(path)
    assert done.status_code == 200 and 'href="toomanycars://signin"' in done.get_data(as_text=True)
    assert User.query.filter_by(email='mary@example.com').one().is_verified
    again = anon.post(path)                                 # a second press says the same
    assert again.status_code == 200 and 'toomanycars://signin' in again.get_data(as_text=True)
    r = anon.post('/api/v1/login', json={'email': 'mary@example.com', 'password': 'correct horse'})
    assert r.status_code == 201 and r.json['key']              # confirmed, so the phone can sign in


def test_the_pages_own_confirmation_link_is_as_it_was(app, anon, provider):
    anon.post('/register', data=FORM)
    link = re.search(r'https?://\S+/verify/\S+', mail.outbox[-1]['body']).group(0)
    assert 'via=' not in link
    done = anon.post(link[link.index('/verify/'):])
    assert done.status_code == 302 and 'toomanycars' not in done.get_data(as_text=True)

    # Signing in on the phone before confirming sends a link that comes back to it.
    anon.post('/api/v1/register', json=dict(SIGN_UP, email='pat@example.com'))
    User.query.filter_by(email='pat@example.com').one().verification_sent_at = None
    _db.session.commit()
    r = anon.post('/api/v1/login', json={'email': 'pat@example.com', 'password': 'correct horse'})
    assert r.status_code == 403 and r.json['error']['code'] == 'unconfirmed'
    assert mail.outbox[-1]['to'] == 'pat@example.com' and '?via=app' in mail.outbox[-1]['body']



def _logged(car):
    from garagesystem.models import MileageLog
    return [log.mileage for log in MileageLog.query.filter_by(car_id=car.id)]


def test_mileage_is_asked_for_beside_the_car_and_never_insisted_on(app, anon, client, user, provider):
    page = _look_up(anon, '201D12345')
    assert page.count('name="mileage"') == 2 and 'Current Mileage' in page          # signing up, and logging in
    box = page[page.index('id="join-mileage"'):]
    assert 'required' not in box[:box.index('>')] and 'optional' not in page.lower()
    # A mistake elsewhere on the form doesn't lose it
    page = anon.post('/register', data=dict(FORM, mileage='90,500', confirm_password='no')).get_data(as_text=True)
    assert 'value="90,500"' in page
    anon.post('/register', data=dict(FORM, mileage='90,500', unit='km'))
    car = Car.query.filter_by(registration='201D12345').one()
    assert car.latest_mileage == 90500 and _logged(car) == [90500]
    # Left empty, or nonsense: the car still goes in
    for n, typed in enumerate(('', 'lots')):
        other = app.test_client()
        _look_up(other, f'201D7{n}', environ_base={'REMOTE_ADDR': f'10.0.0.{20 + n}'})
        other.post('/register', data=dict(FORM, email=f'p{n}@example.com', mileage=typed, unit='km'))
        assert Car.query.filter_by(registration=f'201D7{n}').one().latest_mileage is None
    # Logging in beside it, in miles
    back = app.test_client()
    _look_up(back, '201D99', environ_base={'REMOTE_ADDR': '10.0.0.30'})
    user.password = bcrypt.generate_password_hash('password123').decode()
    _db.session.commit()
    back.post('/login', data={'email': 'tester@example.com', 'password': 'password123', 'mileage': '10000', 'unit': 'miles'})
    assert Car.query.filter_by(registration='201D99').one().latest_mileage == 16093
    # A car that wasn't found isn't asked about
    assert 'name="mileage"' not in _look_up(app.test_client(), '00D1', environ_base={'REMOTE_ADDR': '10.0.0.31'})
