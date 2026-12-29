"""The app's data interface (garagesystem/api)."""
import io
import os
from datetime import date, timedelta

import pytest

from garagesystem import bcrypt, db
from garagesystem.api import sign_in
from garagesystem.models import Car, Device, EventLineItem, FuelLog, MaintenanceSchedule, MileageLog, ServiceEvent, StockItem, User
from garagesystem.tenancy import create_user_with_garage
from tests.factories import log_mileage, make_car, make_event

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


def test_what_is_due_says_whether_date_or_distance_comes_first(phone):
    client, key = phone
    today = date.today()
    car = make_car(current_mileage=80000)
    log_mileage(car, today - timedelta(days=365), 60000)
    log_mileage(car, today, 80000)
    make_event(car, today - timedelta(days=350), 'Insurance', expiry_date=today + timedelta(days=10))
    for name, km in (('Tyres', 10500), ('Coolant', 90000)):
        db.session.add(MaintenanceSchedule(car_id=car.id, name=name, interval_km=km, interval_months=12,
                                           last_done_date=today - timedelta(days=182), last_done_mileage=70000))
    db.session.commit()
    body = client.get('/api/v1/garage', headers=key).json
    first = {d['title']: d['first'] for d in body['cars'][0]['due']}
    assert first['Tyres'] == 'distance' and first['Coolant'] == 'date' and first['Insurance renewal'] == 'date'
    assert {a['title']: a['first'] for a in body['attention']} == {'Tyres': 'distance', 'Insurance renewal': 'date'}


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
        'notes': None, 'expires': None, 'result': None, 'next_due': None, 'schedule': [], 'files': [],
        'covers': [], 'garage_address': None, 'invoice_number': None, 'commercial': False, 'cards': [], 'lines': [],
        'takes_lines': True}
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


def test_the_parts_on_a_job(phone):
    from garagesystem.models import Task
    client, key = phone
    car = make_car()
    event = make_event(car, date(2026, 12, 6), 'Repair', title='Alternator Replacement')
    event.line_items.append(EventLineItem(description='Alternator', part_number='YLE500400', unit_cost=180, shipping_cost=9.5))
    belt = StockItem(garage_id=car.garage_id, name='Aux belt', category='Belts', part_number='PQS500', quantity=2,
                     unit='pcs', unit_cost=20)
    db.session.add_all([belt, Task(garage_id=car.garage_id, title='Sort the charging', event_id=event.id, status='done')])
    db.session.commit()
    at = f'/api/v1/events/{event.id}/lines'

    def shown():
        return client.get(f'/api/v1/cars/{car.id}', headers=key).json['car']['events'][0]

    sent = shown()
    assert sent['takes_lines'] and sent['cards'] == ['Sort the charging'] and sent['commercial'] is False
    assert [{k: v for k, v in line.items() if k != 'id'} for line in sent['lines']] == [
        {'description': 'Alternator', 'kind': 'Parts', 'part_number': 'YLE500400', 'quantity': 1.0, 'unit_cost': 180.0,
         'shipping': 9.5, 'total': 189.5, 'from_shelf': False}]
    assert client.get('/api/v1/events', headers=key).json['events'][0] == sent

    r = client.post(at, headers=key, json={'description': 'Fitting', 'kind': 'Labour', 'quantity': 1.5, 'unit_cost': 40})
    assert r.status_code == 201 and r.json['event']['cost'] == 249.5
    # Off the shelf, which fills in what isn't sent.
    r = client.post(at, headers=key, json={'shelf_id': belt.id, 'quantity': 1})
    line = r.json['event']['lines'][-1]
    assert (line['description'], line['part_number'], line['unit_cost'], line['from_shelf']) == ('Aux belt', 'PQS500', 20.0, True)
    assert belt.quantity == 1
    r = client.post(at, headers=key, json={'shelf_id': belt.id, 'quantity': 5})
    assert r.status_code == 400 and r.json['error']['code'] == 'not_enough' and belt.quantity == 1
    for bad in ({}, {'description': 'x', 'kind': 'Magic'}, {'description': 'x', 'quantity': 0}, {'description': 'x', 'unit_cost': -1}):
        assert client.post(at, headers=key, json=bad).status_code == 400
    assert client.post(at, headers=key, json={'shelf_id': 9999}).status_code == 404

    r = client.delete(f"{at}/{line['id']}", headers=key)
    assert r.status_code == 200 and len(r.json['event']['lines']) == 2 and belt.quantity == 2      # back on the shelf
    assert client.delete(f"{at}/{line['id']}", headers=key).status_code == 404

    test = make_event(car, date(2026, 12, 22), 'NCT', title='CVRT Test', nct_result='Pass')
    test.nct_cert_filename = 'nct_1_abc.pdf'
    db.session.commit()
    sent = shown()
    assert sent['commercial'] and not sent['takes_lines'] and sent['files'][0]['title'] == 'Pass statement'
    assert client.post(f'/api/v1/events/{test.id}/lines', headers=key, json={'description': 'x'}).status_code == 400


def test_a_garages_address_and_invoice_number(phone):
    client, key = phone
    car = make_car()
    db.session.commit()
    job = {'title': 'Brakes', 'type': 'Repair', 'done_by': 'garage', 'garage_name': 'Main Street Motors'}
    sent = client.post(f'/api/v1/cars/{car.id}/events', headers=key,
                       json=dict(job, garage_address='1 Main Street', invoice_number='INV-204')).json['event']
    assert (sent['garage_address'], sent['invoice_number']) == ('1 Main Street', 'INV-204')
    at = f"/api/v1/events/{sent['id']}"
    sent = client.put(at, headers=key, json=job).json['event']                 # an older app doesn't send them
    assert (sent['garage_address'], sent['invoice_number']) == ('1 Main Street', 'INV-204')
    sent = client.put(at, headers=key, json=dict(job, garage_address='', invoice_number='7')).json['event']
    assert (sent['garage_address'], sent['invoice_number']) == (None, '7')


def test_a_tests_papers_are_replaced_and_removed(phone, monkeypatch):
    from garagesystem import uploads
    from garagesystem.cars import certs
    from tests.test_certs import CRW, _pdf
    client, key = phone
    car = make_car()
    event = make_event(car, date(2026, 12, 22), 'NCT', title='CVRT Test', mileage=320440, nct_result='Pass')
    db.session.commit()
    at = f'/api/v1/events/{event.id}/files/certificate'

    def put(data, name='c.pdf', to=at):
        return client.put(to, headers=key, content_type='multipart/form-data', data={'file': (io.BytesIO(data), name)})

    def kept():
        return uploads.existing_path(car.garage_id, uploads.NCT_CERTS, event.certificate_filename)

    r = put(_pdf('Nothing on it'))
    assert r.status_code == 200 and r.json['said'] == ["Couldn't find any dated odometer readings on that file."]
    first = kept()
    monkeypatch.setattr(certs, 'text_of', lambda path: CRW)
    r = put(_jpeg().getvalue(), 'c.jpg')                        # a photo is kept as a PDF
    assert [(f['kind'], f['pdf']) for f in r.json['event']['files']] == [('certificate', True)]
    assert '311,310 km on 5 Dec 2024' in r.json['said'][0] and r.json['car']['id'] == car.id
    second = kept()
    assert second and second != first and not os.path.exists(first)

    # Something that isn't a document leaves the one there alone.
    r = put(b'not a picture at all')
    assert r.status_code == 400 and r.json['error']['field'] == 'file' and kept() == second
    assert client.put(at, headers=key).status_code == 400

    readings = len(car.mileage_logs)
    r = client.delete(at, headers=key)
    assert r.status_code == 200 and r.json['event']['files'] == [] and not os.path.exists(second)
    assert len(car.mileage_logs) == readings                    # what it said stays logged
    assert client.delete(at, headers=key).status_code == 404

    # The report holds the certificate here; without the report it doesn't.
    report = at.replace('certificate', 'test_report')
    assert put(_pdf('x'), to=report).status_code == 200 and event.certificate_in_report
    assert client.delete(report, headers=key).status_code == 200 and not event.certificate_in_report

    # Only a passed test has a certificate, only a test has papers, and a receipt isn't one.
    failed = make_event(car, date(2026, 5, 19), 'NCT', nct_result='Fail')
    job = make_event(car, date(2026, 5, 20), 'Repair')
    db.session.commit()
    assert put(_pdf('x'), to=f'/api/v1/events/{failed.id}/files/certificate').status_code == 400
    assert put(_pdf('x'), to=f'/api/v1/events/{job.id}/files/test_report').status_code == 400
    assert client.delete(f'/api/v1/events/{job.id}/files/receipt', headers=key).status_code == 404


def test_another_garages_test_papers_are_not_there(phone):
    from garagesystem.models import Garage
    client, key = phone
    other = Garage(name='Next door')
    db.session.add(other)
    db.session.flush()
    event = make_event(make_car(garage_id=other.id), date(2026, 5, 1), 'NCT', nct_result='Pass')
    event.certificate_filename = 'cert_1_abc.pdf'
    db.session.commit()
    at = f'/api/v1/events/{event.id}/files/certificate'
    assert client.delete(at, headers=key).status_code == 404
    assert client.put(at, headers=key, content_type='multipart/form-data',
                      data={'file': (io.BytesIO(b'%PDF-1.4'), 'c.pdf')}).status_code == 404
    assert event.certificate_filename == 'cert_1_abc.pdf'


def test_a_receipt_leaves_a_job_done_yourself_as_it_is(phone, user):
    from tests.conftest import login
    client, key = phone
    car = make_car()
    event = make_event(car, date(2026, 12, 6), 'Repair', title='Alternator Replacement', provider_type='Self')
    event.line_items.append(EventLineItem(description='New alternator', unit_cost=180))
    db.session.commit()
    pdf = lambda: (io.BytesIO(b'%PDF-1.4 a receipt'), 'r.pdf')
    r = client.put(f'/api/v1/events/{event.id}/receipt', headers=key, content_type='multipart/form-data', data={'receipt': pdf()})
    sent = r.json['event']
    assert sent['done_by'] == 'me' and sent['takes_lines'] and sent['files'][0]['kind'] == 'receipt'
    # Changing it in the app, and logging a job with its receipt, say who did it and are believed.
    r = client.put(f'/api/v1/events/{event.id}', headers=key, json={'title': 'Alternator', 'type': 'Repair', 'done_by': 'me'})
    assert r.json['event']['done_by'] == 'me' and r.json['event']['files']
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, content_type='multipart/form-data',
                    data={'title': 'Wipers', 'cost': '30', 'done_by': 'me', 'receipt': pdf()})
    wipers = ServiceEvent.query.get(r.json['event']['id'])
    assert r.json['event']['done_by'] == 'me' and wipers.invoice_filename

    # The site shows the parts and the receipt, and editing there keeps the receipt and a cost typed in the app.
    site = client.application.test_client()
    login(site, user)
    page = site.get(f'/events/{event.id}').get_data(as_text=True)
    assert 'New alternator' in page and 'Add A Line' in page and f'/events/{event.id}/invoice' in page
    form = {'title': 'Wiper blades', 'event_type': 'Repair', 'provider_type': 'Self', 'date': '2026-12-06', 'mileage_at_event_unit': 'km'}
    kept = wipers.invoice_filename
    assert site.post(f'/events/{wipers.id}/edit', data=form).status_code == 302
    assert (wipers.title, wipers.invoice_filename, wipers.total_cost) == ('Wiper blades', kept, 30)
    assert site.get(f'/events/{wipers.id}/invoice').status_code == 200

    # One already marked as a garage's shows its parts, and is put right without losing anything.
    event.provider_type = 'ThirdParty'
    db.session.commit()
    page = site.get(f'/events/{event.id}').get_data(as_text=True)
    assert 'New alternator' in page and 'Add A Line' not in page
    assert site.post(f'/events/{event.id}/edit', data=form).status_code == 302
    assert event.provider_type == 'Self' and event.invoice_filename and len(event.line_items) == 1 and event.total_cost == 180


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

def test_every_cars_events_as_one_list(phone):
    client, key = phone
    one, two = make_car(), make_car('231G4821')
    old = make_event(one, date(2026, 3, 1), title='Full service')
    new = make_event(two, date(2026, 11, 2), 'Repair', title='Front brake pads')
    same_day = make_event(one, date(2026, 11, 2), 'Tax', title='Motor tax')
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    make_event(make_car('191G1', garage_id=other.garage.id), date(2026, 12, 1), title='Not ours')
    db.session.commit()
    r = client.get('/api/v1/events', headers=key)
    assert r.status_code == 200 and r.json['in_all'] == 3
    assert [e['id'] for e in r.json['events']] == [same_day.id, new.id, old.id]       # newest first
    assert r.json['events'][1]['car_id'] == two.id and r.json['events'][1]['type'] == 'Repair'
    r = client.get('/api/v1/events?limit=1&offset=1', headers=key)
    assert [e['id'] for e in r.json['events']] == [new.id] and r.json['in_all'] == 3
    assert len(client.get('/api/v1/events?limit=lots&offset=-4', headers=key).json['events']) == 3


# ── The shelf ───────────────────────────────────────────────

def test_the_shelf_and_adding_to_it(phone):
    client, key = phone
    r = client.get('/api/v1/shelf', headers=key)
    assert r.json['items'] == [] and r.json['worth'] == 0
    assert r.json['categories'][0] == 'Oil' and 'L' in r.json['units']
    r = client.post('/api/v1/shelf', headers=key, json={
        'name': ' Wiper blades ', 'category': 'Wipers', 'quantity': 2, 'unit': 'pair', 'cost_each': 18.5,
        'restock_at': 2, 'part_number': 'A950S', 'location': 'Top shelf', 'fits': 'Octavia', 'notes': 'Aero'})
    assert r.status_code == 201
    blades = r.json['item']
    assert blades['name'] == 'Wiper blades' and blades['low'] is True and blades['restocked'].endswith('Z')
    assert blades['cost_each'] == 18.5 and blades['restock_at'] == 2 and blades['location'] == 'Top shelf'
    # Only a name and how many are needed; the rest falls back as the page's form does.
    oil = client.post('/api/v1/shelf', headers=key, json={'name': '5W-30', 'category': 'Oil', 'quantity': 4.5,
                                                          'unit': 'L', 'cost_each': 10}).json['item']
    plain = client.post('/api/v1/shelf', headers=key, json={'name': 'Cable ties', 'quantity': 0}).json['item']
    assert plain['category'] == 'Other' and plain['unit'] == 'pcs' and plain['low'] is False
    assert plain['restocked'] and plain['cost_each'] is None          # new on the shelf counts as restocked, as on the page
    r = client.get('/api/v1/shelf', headers=key)
    assert [i['id'] for i in r.json['items']] == [oil['id'], blades['id'], plain['id']]     # by category, as the page
    assert r.json['worth'] == 82.0
    for bad in ({}, {'name': 'x'}, {'name': '', 'quantity': 1}, {'name': 'x', 'quantity': -1},
                {'name': 'x', 'quantity': 'some'}, {'name': 'x', 'quantity': 1, 'unit': 'gallons'},
                {'name': 'x', 'quantity': 1, 'category': 'Snacks'}, {'name': 'x', 'quantity': 1, 'cost_each': -2}):
        r = client.post('/api/v1/shelf', headers=key, json=bad)
        assert r.status_code == 400 and r.json['error']['field'], bad
    assert StockItem.query.count() == 3


def test_changing_counting_and_removing_a_shelf_item(phone):
    client, key = phone
    item = client.post('/api/v1/shelf', headers=key, json={'name': 'Oil filter', 'category': 'Filters',
                                                           'quantity': 1, 'restock_at': 0}).json['item']
    path = f"/api/v1/shelf/{item['id']}"
    stock = StockItem.query.one()
    stock.last_restocked = None
    db.session.commit()
    r = client.post(path + '/adjust', headers=key, json={'by': -1})
    assert r.json['item']['quantity'] == 0 and r.json['item']['low'] is True and r.json['item']['restocked'] is None
    assert client.post(path + '/adjust', headers=key, json={'by': -1}).json['item']['quantity'] == 0   # never below
    r = client.post(path + '/adjust', headers=key, json={'by': 2})
    assert r.json['item']['quantity'] == 2 and r.json['item']['restocked']
    assert client.post(path + '/adjust', headers=key, json={}).json['error']['field'] == 'by'
    r = client.put(path, headers=key, json={'name': 'Oil filter (Mann)', 'category': 'Filters', 'quantity': 3,
                                            'location': 'Drawer 2'})
    assert r.status_code == 200 and r.json['item']['name'] == 'Oil filter (Mann)'
    assert r.json['item']['restock_at'] is None and r.json['item']['location'] == 'Drawer 2'    # all of it is replaced
    assert client.put(path, headers=key, json={'quantity': 3}).json['error']['field'] == 'name'
    # A job that used one: the item says so, and the job keeps its line when the item goes.
    event = make_event(make_car(), date.today(), title='Oil change')
    db.session.add(EventLineItem(event_id=event.id, description='Oil filter', quantity=1, stock_item_id=stock.id))
    db.session.commit()
    r = client.get(path, headers=key)
    assert r.json['item']['quantity'] == 3
    assert r.json['used'] == [{'event_id': event.id, 'car_id': event.car_id, 'title': 'Oil change',
                               'date': date.today().isoformat(), 'car': 'Skoda Octavia', 'quantity': 1}]
    assert client.delete(path, headers=key).status_code == 204
    assert StockItem.query.count() == 0 and EventLineItem.query.one().stock_item_id is None
    assert client.get(path, headers=key).status_code == 404


def test_another_garages_shelf_is_not_there(phone):
    client, key = phone
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = StockItem(garage_id=other.garage.id, name='Secret oil', quantity=1)
    db.session.add(theirs)
    db.session.commit()
    assert client.get('/api/v1/shelf', headers=key).json['items'] == []
    for method, path, body in (('get', '', None), ('put', '', {'name': 'Mine now', 'quantity': 1}),
                               ('post', '/adjust', {'by': 5}), ('delete', '', None)):
        r = getattr(client, method)(f'/api/v1/shelf/{theirs.id}{path}', headers=key, json=body)
        assert r.status_code == 404 and r.json['error']['code'] == 'not_found', (method, path)
    assert StockItem.query.one().name == 'Secret oil' and StockItem.query.one().quantity == 1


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
