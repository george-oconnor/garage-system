"""The plate box on the front page: a visitor looks their car up before they
have an account, sees a little of it, and takes it with them when they sign up."""
import json
import re
from datetime import datetime, timedelta

import pytest

from garagesystem import db as _db, mail
from garagesystem.account import purge_stale_data
from garagesystem.cars.lookup import VISITOR_PER_DAY
from garagesystem.models import Car, User, VehicleLookup

FOUND = {'make': 'Skoda', 'model': 'Octavia', 'variant': '1.6 TDI', 'colour': 'Grey', 'fuel_type': 'Diesel',
         'engine_size': '1.6', 'transmission': 'Manual', 'year': '2020', 'vin': 'TMBAG7NE0L0000001',
         'description': 'Skoda Octavia 1.6 TDI', 'nct_due_date': '2031-03-14'}
RAW = json.dumps({'success': True, 'result': {'manufacturer_desc': 'Skoda', 'nct_due_date': '2031-03-14'}})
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
    assert '2020 Skoda Octavia' in page and '201-D-12345' in page and 'Dublin' in page
    assert 'March 2031' in page and '14' not in page.split('March 2031')[0][-40:]     # the month, not the day
    assert 'https://example.org/octavia.jpg' in page
    assert 'Add It To Your Garage' in page and 'action="/register"' in page and 'name="with_car"' in page
    for held_back in ('TMBAG7NE0L0000001', 'Grey', '1.6 TDI', 'Diesel', 'Manual'):
        assert held_back not in page, held_back
    assert 'name="robots" content="noindex' in page

    lookup = VehicleLookup.query.one()
    assert lookup.user_id is None and lookup.visitor_key and lookup.charged and '127.0.0.1' not in lookup.visitor_key

    r = anon.post('/register', data=FORM)
    assert 'Check your email' in r.get_data(as_text=True)
    user = User.query.filter_by(email='mary@example.com').one()
    car = Car.query.filter_by(garage_id=user.garage.id).one()
    assert (car.registration, car.make, car.model, car.year, car.color) == ('201D12345', 'Skoda', 'Octavia', 2020, 'Grey')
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
    assert 'Skoda' in page and 'Octavia' in page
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
    assert client.get('/your-car').headers['Location'].endswith('/home')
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
