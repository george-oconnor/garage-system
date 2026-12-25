"""The app's data interface (garagesystem/api)."""
import io
from datetime import date, timedelta

import pytest

from garagesystem import bcrypt, db
from garagesystem.api import sign_in
from garagesystem.models import Car, Device, FuelLog, MileageLog, ServiceEvent, User
from garagesystem.tenancy import create_user_with_garage
from tests.factories import make_car, make_event

PASSWORD = 'a long enough password'


@pytest.fixture
def phone(app, user):
    """A client with no cookie, and the header a signed-in phone sends."""
    user.password = bcrypt.generate_password_hash(PASSWORD).decode()
    db.session.commit()
    _, key = sign_in(user, 'iPhone')
    return app.test_client(), {'Authorization': f'Bearer {key}'}


def _jpeg(size=(1200, 800)):
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', size, 'white').save(out, 'JPEG')
    out.seek(0)
    return out


# ── Signing in ──────────────────────────────────────────────

def test_signing_in_gives_the_phone_its_own_key(app, user):
    user.password = bcrypt.generate_password_hash(PASSWORD).decode()
    db.session.commit()
    client = app.test_client()
    r = client.post('/api/v1/login', json={'email': 'Tester@Example.com', 'password': PASSWORD,
                                           'device_name': 'iPhone', 'app_version': '1.0'})
    assert r.status_code == 201
    key = r.json['key']
    assert key.startswith('tmc_') and r.json['user']['email'] == 'tester@example.com'
    device = Device.query.one()
    assert key not in device.key_hash and device.name == 'iPhone'       # only its hash is kept
    assert client.get('/api/v1/me', headers={'Authorization': f'Bearer {key}'}).json['device']['this_phone']


def test_a_wrong_password_and_an_unconfirmed_address(app, user):
    user.password = bcrypt.generate_password_hash(PASSWORD).decode()
    db.session.commit()
    client = app.test_client()
    r = client.post('/api/v1/login', json={'email': user.email, 'password': 'nope'})
    assert r.status_code == 401 and r.json['error']['code'] == 'wrong_login'
    user.email_verified_at = None
    db.session.commit()
    r = client.post('/api/v1/login', json={'email': user.email, 'password': PASSWORD})
    assert r.status_code == 403 and r.json['error']['code'] == 'unconfirmed'
    assert Device.query.count() == 0


def test_nothing_answers_without_a_key(app, client):
    """`client` is logged in by cookie, as a browser is: that counts for nothing here."""
    for path in ('/api/v1/me', '/api/v1/garage', '/api/v1/cars/1', '/api/v1/nothing/here'):
        r = client.get(path)
        assert r.status_code == 401 and r.json['error']['code'] == 'signed_out', path
    assert app.test_client().get('/api/v1/garage', headers={'Authorization': 'Bearer tmc_made-up'}).status_code == 401
    assert app.test_client().get('/api/v1/status').json['api'] == 1


def test_signing_out_and_signing_another_phone_out(phone, user):
    client, key = phone
    _, other_key = sign_in(user, 'iPad')
    listed = client.get('/api/v1/devices', headers=key).json['devices']
    assert [d['name'] for d in listed] == ['iPhone', 'iPad'] and listed[0]['this_phone'] and not listed[1]['this_phone']
    assert client.delete(f"/api/v1/devices/{listed[1]['id']}", headers=key).status_code == 204
    assert client.get('/api/v1/me', headers={'Authorization': f'Bearer {other_key}'}).status_code == 401
    assert client.post('/api/v1/logout', headers=key).status_code == 204
    assert client.get('/api/v1/me', headers=key).status_code == 401
    assert Device.query.count() == 0


def test_a_new_password_signs_every_phone_out(phone, client, user):
    app_client, key = phone
    r = client.post('/account/password', data={'pw-current_password': PASSWORD, 'pw-password': 'another long password',
                                                'pw-confirm_password': 'another long password'})
    assert r.status_code == 302
    assert app_client.get('/api/v1/me', headers=key).status_code == 401


def test_the_account_page_lists_phones_and_signs_one_out(phone, client):
    page = client.get('/account').get_data(as_text=True)
    assert 'Phones' in page and 'iPhone' in page
    device = Device.query.one()
    assert client.post(f'/account/phones/{device.id}/sign-out').status_code == 302
    assert Device.query.count() == 0
    assert 'Phones' not in client.get('/account').get_data(as_text=True)


def test_the_phone_says_where_its_notifications_go(phone, user):
    client, key = phone
    r = client.put('/api/v1/device', headers=key, json={'push_token': 'ab' * 32, 'sandbox': True, 'app_version': '1.1'})
    assert r.status_code == 200 and r.json['device']['notifications'] and r.json['device']['app_version'] == '1.1'
    device = Device.query.one()
    assert device.push_token == 'ab' * 32 and device.push_sandbox
    # The same phone signed in again takes the token with it.
    _, second = sign_in(user, 'iPhone')
    client.put('/api/v1/device', headers={'Authorization': f'Bearer {second}'}, json={'push_token': 'ab' * 32})
    db.session.expire_all()
    assert [bool(d.push_token) for d in Device.query.order_by(Device.id)] == [False, True]
    client.put('/api/v1/device', headers=key, json={'push_token': ''})
    assert not Device.query.get(device.id).push_token


# ── The garage ──────────────────────────────────────────────

def test_the_garage_with_what_is_due(phone):
    client, key = phone
    today = date.today()
    car = make_car(current_mileage=80000)
    make_event(car, today - timedelta(days=350), 'Insurance', expiry_date=today + timedelta(days=10))
    make_event(car, today - timedelta(days=400), 'Tax', expiry_date=today - timedelta(days=5))
    db.session.commit()
    r = client.get('/api/v1/garage', headers=key)
    assert r.status_code == 200
    body = r.json
    assert body['garage']['plan']['key'] == 'free' and body['garage']['cars'] == 1
    [sent] = body['cars']
    assert sent['registration'] == '201D12345' and sent['make'] == 'Skoda'
    stages = {d['kind']: d['stage'] for d in sent['due']}
    assert stages['insurance'] == 'soon' and stages['tax'] == 'overdue'
    insurance = next(d for d in sent['due'] if d['kind'] == 'insurance')
    assert insurance['due_date'] == (today + timedelta(days=10)).isoformat() and insurance['days_left'] == 10
    assert {a['kind'] for a in body['attention']} >= {'insurance', 'tax'}
    assert body['attention'][0]['stage'] == 'overdue' and body['attention'][0]['car_id'] == car.id


def test_a_car_in_full_and_nobody_elses(phone):
    client, key = phone
    car = make_car(vin='TMBJG7NE0L0000001')
    make_event(car, date(2026, 3, 1), 'Service', title='Oil and filters', mileage=70000,
               provider_type='ThirdParty', total_cost_override=220.0)
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = make_car('191G1', garage_id=other.garage.id)
    db.session.commit()
    body = client.get(f'/api/v1/cars/{car.id}', headers=key).json['car']
    assert body['vin'] == 'TMBJG7NE0L0000001' and body['events_in_all'] == 1
    assert body['events'][0] == {
        'id': body['events'][0]['id'], 'car_id': car.id, 'title': 'Oil and filters', 'type': 'Service',
        'date': '2026-03-01', 'mileage': 70000, 'cost': 220.0, 'done_by': 'garage', 'garage_name': None,
        'notes': None, 'expires': None, 'result': None, 'files': []}
    r = client.get(f'/api/v1/cars/{theirs.id}', headers=key)
    assert r.status_code == 404 and r.json['error']['code'] == 'not_found'
    assert client.post(f'/api/v1/cars/{theirs.id}/mileage', headers=key, json={'mileage': 5}).status_code == 404


# ── Logging ─────────────────────────────────────────────────

def test_logging_a_reading(phone):
    client, key = phone
    car = make_car(current_mileage=50000)
    db.session.commit()
    r = client.post(f'/api/v1/cars/{car.id}/mileage', headers=key, json={'mileage': 40000, 'unit': 'miles'})
    assert r.status_code == 201
    assert r.json['reading']['mileage'] == 64374 and r.json['reading']['date'] == date.today().isoformat()
    assert r.json['car']['mileage'] == 64374 and Car.query.get(car.id).current_mileage == 64374
    for bad in ({}, {'mileage': 'lots'}, {'mileage': -4}, {'mileage': 10, 'unit': 'furlongs'},
                {'mileage': 10, 'date': 'yesterday'}, {'mileage': 10, 'date': '2999-01-01'}):
        r = client.post(f'/api/v1/cars/{car.id}/mileage', headers=key, json=bad)
        assert r.status_code == 400 and r.json['error']['field'], bad
    log = MileageLog.query.one()
    assert client.delete(f'/api/v1/cars/{car.id}/mileage/{log.id}', headers=key).status_code == 204
    assert MileageLog.query.count() == 0


def test_logging_a_fill_up(phone):
    client, key = phone
    car = make_car()
    db.session.commit()
    r = client.post(f'/api/v1/cars/{car.id}/fuel', headers=key,
                    json={'litres': 41.2, 'cost': 68.5, 'mileage': 81234, 'station': 'Circle K'})
    assert r.status_code == 201 and r.json['fill']['litres'] == 41.2 and r.json['fill']['full_tank'] is True
    fuel = FuelLog.query.one()
    assert fuel.total_cost == 68.5 and fuel.station == 'Circle K'
    assert MileageLog.query.one().source_fuel_id == fuel.id            # the reading came with it
    assert client.post(f'/api/v1/cars/{car.id}/fuel', headers=key, json={'cost': 5}).json['error']['field'] == 'litres'
    assert client.delete(f'/api/v1/cars/{car.id}/fuel/{fuel.id}', headers=key).status_code == 204
    assert FuelLog.query.count() == 0 and MileageLog.query.count() == 0


def test_logging_a_job_with_photos_of_the_receipt(phone, app):
    client, key = phone
    car = make_car()
    db.session.commit()
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, content_type='multipart/form-data', data={
        'title': 'Front brake pads', 'type': 'Repair', 'cost': '189.50', 'mileage': '90100',
        'garage_name': 'Main Street Motors', 'receipt': [(_jpeg(), 'one.jpg'), (_jpeg((800, 1200)), 'two.jpg')]})
    assert r.status_code == 201, r.json
    sent = r.json['event']
    assert sent['done_by'] == 'garage' and sent['cost'] == 189.5 and sent['files'][0]['kind'] == 'receipt'
    event = ServiceEvent.query.one()
    assert event.provider_type == 'ThirdParty' and event.invoice_filename.endswith('.pdf')
    assert MileageLog.query.one().source_event_id == event.id
    # It is kept as a PDF with a page for each photo, and comes back through the interface...
    got = client.get(sent['files'][0]['url'].replace('http://localhost', ''), headers=key)
    assert got.status_code == 200 and got.data.startswith(b'%PDF-') and got.mimetype == 'application/pdf'
    from pypdf import PdfReader
    assert len(PdfReader(io.BytesIO(got.data)).pages) == 2
    # ...and on the site's own page for the event.
    assert app.test_client().get(f'/events/{event.id}/invoice').status_code in (302, 401)


def test_a_job_done_yourself_and_a_renewal(phone):
    client, key = phone
    car = make_car()
    db.session.commit()
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, json={'title': 'Wiper blades'})
    assert r.status_code == 201 and r.json['event']['done_by'] == 'me' and r.json['event']['type'] == 'Maintenance'
    soon = (date.today() + timedelta(days=365)).isoformat()
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key,
                    json={'title': 'Insurance', 'type': 'Insurance', 'cost': 640, 'expires': soon})
    assert r.status_code == 201 and r.json['event']['expires'] == soon
    assert any(d['kind'] == 'insurance' and d['stage'] == 'later' for d in r.json['car']['due'])
    for bad in ({'type': 'Repair'}, {'title': 'x', 'type': 'Party'}, {'title': 'x', 'cost': 'dear'}):
        assert client.post(f'/api/v1/cars/{car.id}/events', headers=key, json=bad).status_code == 400


def test_a_receipt_that_is_not_one_and_adding_one_later(phone):
    client, key = phone
    car = make_car()
    event = make_event(car, date(2026, 5, 1), 'Repair', title='Exhaust')
    db.session.commit()
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, content_type='multipart/form-data',
                    data={'title': 'Nonsense', 'receipt': (io.BytesIO(b'not a picture at all'), 'r.jpg')})
    assert r.status_code == 400 and r.json['error']['field'] == 'receipt'
    assert ServiceEvent.query.count() == 1                             # nothing was half-saved
    r = client.put(f'/api/v1/events/{event.id}/receipt', headers=key, content_type='multipart/form-data',
                   data={'receipt': (io.BytesIO(b'%PDF-1.4 a receipt'), 'r.pdf')})
    assert r.status_code == 200 and r.json['event']['files'][0]['pdf'] is True
    assert ServiceEvent.query.get(event.id).invoice_filename


def test_a_photo_of_the_car(phone):
    client, key = phone
    car = make_car()
    db.session.commit()
    assert client.get(f'/api/v1/cars/{car.id}/picture', headers=key).status_code == 404
    r = client.put(f'/api/v1/cars/{car.id}/picture', headers=key, content_type='multipart/form-data',
                   data={'photo': (_jpeg(), 'car.jpg')})
    assert r.status_code == 200 and r.json['car']['own_picture']
    got = client.get(r.json['car']['picture'].replace('http://localhost', ''), headers=key)
    assert got.status_code == 200 and got.mimetype == 'image/jpeg'
    r = client.put(f'/api/v1/cars/{car.id}/picture', headers=key, content_type='multipart/form-data',
                   data={'photo': (io.BytesIO(b'hello'), 'car.jpg')})
    assert r.status_code == 400


# ── The account ─────────────────────────────────────────────

def test_deleting_the_account_from_the_app(app):
    person = create_user_with_garage('Sam', 'sam@example.com', bcrypt.generate_password_hash(PASSWORD).decode(),
                                     verified=True)
    db.session.flush()
    make_car('12D1', garage_id=person.garage.id)
    db.session.commit()
    _, key = sign_in(person, 'iPhone')
    client, headers = app.test_client(), {'Authorization': f'Bearer {key}'}
    r = client.delete('/api/v1/account', headers=headers, json={'password': 'wrong'})
    assert r.status_code == 403 and r.json['error']['code'] == 'wrong_password'
    assert client.delete('/api/v1/account', headers=headers, json={'password': PASSWORD}).status_code == 204
    assert User.query.filter_by(email='sam@example.com').count() == 0
    assert Car.query.filter_by(registration='12D1').count() == 0 and Device.query.count() == 0
    assert client.get('/api/v1/me', headers=headers).status_code == 401


def test_the_only_administrator_cannot_delete_themself(phone):
    client, key = phone
    r = client.delete('/api/v1/account', headers=key, json={'password': PASSWORD})
    assert r.status_code == 409 and r.json['error']['code'] == 'cannot_delete'
