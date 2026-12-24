"""Privacy: the policy pages, exporting your data, deleting your account, housekeeping."""
import json
import os
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO

import pytest

from garagesystem import bcrypt, db as _db, mail, uploads
from garagesystem.account import purge_stale_data
from garagesystem.models import (
    Car, EventLineItem, FuelLog, Garage, GarageMember, MaintenanceSchedule, MileageLog,
    ServiceEvent, StockItem, Task, TaskPart, User, VehicleLookup,
)
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.factories import make_car, make_event

TODAY = date.today()
PDF = b'%PDF-1.4\n%%EOF\n'
PASSWORD = 'correct horse'


def _fill(garage_id, registration):
    car = make_car(registration=registration, garage_id=garage_id, vin='VIN' + registration)
    event = make_event(car, TODAY, 'Service', title='Big service', invoice_filename='invoice_1_abc.pdf')
    stock = StockItem(garage_id=garage_id, name='Oil', quantity=5, unit='L')
    _db.session.add(stock)
    _db.session.flush()
    schedule = MaintenanceSchedule(car_id=car.id, name='Timing belt', interval_km=100000)
    task = Task(garage_id=garage_id, title='Fix rattle', car_id=car.id, event_id=event.id, stock_item_id=stock.id)
    _db.session.add_all([
        EventLineItem(event_id=event.id, description='Oil', quantity=1, unit_cost=10, stock_item_id=stock.id),
        schedule, MileageLog(car_id=car.id, date=TODAY, mileage=50000, source_event_id=event.id),
        FuelLog(car_id=car.id, date=TODAY, litres=40), task,
    ])
    _db.session.flush()
    event.schedule_items.append(schedule)
    _db.session.add(TaskPart(task_id=task.id, description='Clip', stock_item_id=stock.id))
    path = uploads.upload_path(garage_id, uploads.INVOICES, 'invoice_1_abc.pdf')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(PDF)
    _db.session.commit()
    return car


@pytest.fixture
def mary(app):
    """An ordinary account with a full garage, logged in. Returns (client, user id, garage id)."""
    user = create_user_with_garage('mary', 'mary@example.com',
                                   bcrypt.generate_password_hash(PASSWORD).decode(), verified=True)
    _db.session.commit()
    _fill(user.garage.id, '191C999')
    _db.session.add(VehicleLookup(user_id=user.id, garage_id=user.garage.id, registration='191C999',
                                  provider='regcheck', success=True, charged=True, data_json='{}', raw_response='<x/>'))
    _db.session.commit()
    return login(app.test_client(), user), user.id, user.garage.id


def _counts():
    return {m.__tablename__: m.query.count() for m in (
        User, Garage, GarageMember, Car, ServiceEvent, EventLineItem, MileageLog, FuelLog,
        MaintenanceSchedule, StockItem, Task, TaskPart)}


def test_policy_and_terms_are_public_and_reflect_config(app):
    app.config.update(LEGAL_OPERATOR='Jo Bloggs', LEGAL_CONTACT_EMAIL='privacy@example.com',
                      VEHICLE_LOOKUP_PROVIDER='vehicledataglobal', VEHICLE_LOOKUP_CACHE_DAYS=90, SENTRY_DSN='')
    anon = app.test_client()
    privacy = anon.get('/privacy')
    assert privacy.status_code == 200
    text = privacy.get_data(as_text=True)
    for expected in ('Jo Bloggs', 'privacy@example.com', 'Vehicle Data Global', '90 days', 'Cloudflare',
                     'Data Protection Commission', 'about 7 days'):
        assert expected in text, expected
    assert 'Sentry' not in text                                # not configured, so not claimed
    terms = anon.get('/terms').get_data(as_text=True)
    assert 'Jo Bloggs' in terms and 'laws of Ireland' in terms
    # Linked from every page, including the login page
    assert '/privacy' in anon.get('/login').get_data(as_text=True)


def test_signup_needs_agreement_and_records_it(app):
    app.config['REGISTRATION_OPEN'] = True
    anon = app.test_client()
    form = {'first_name': 'Pat', 'last_name': 'Murphy', 'email': 'pat@example.com', 'password': PASSWORD, 'confirm_password': PASSWORD}
    r = anon.post('/register', data=form)
    assert 'Please agree to the terms' in r.get_data(as_text=True) and User.query.count() == 1
    anon.post('/register', data={**form, 'accept_terms': 'y'})
    assert User.query.filter_by(email='pat@example.com').one().terms_accepted_at is not None


def test_export_has_everything_of_mine_and_nothing_of_theirs(client, mary):
    mine = _fill(1, '201D12345')
    mary_client, _uid, _gid = mary
    r = mary_client.post('/account/export')
    assert r.status_code == 200 and r.mimetype == 'application/zip' and 'no-store' in r.headers['Cache-Control']
    z = zipfile.ZipFile(BytesIO(r.data))
    assert 'uploads/invoices/invoice_1_abc.pdf' in z.namelist() and z.read('uploads/invoices/invoice_1_abc.pdf') == PDF
    raw = z.read('data.json').decode()
    data = json.loads(raw)

    assert data['account']['email'] == 'mary@example.com' and 'password' not in data['account']
    car = data['cars'][0]
    assert car['registration'] == '191C999' and car['vin'] == 'VIN191C999'
    assert car['events'][0]['title'] == 'Big service' and car['events'][0]['line_items'][0]['description'] == 'Oil'
    assert car['mileage_logs'] and car['fuel_logs'] and car['schedule_items']
    assert data['shelf'][0]['name'] == 'Oil' and data['whiteboard'][0]['parts'][0]['description'] == 'Clip'
    assert data['registration_lookups'][0]['registration'] == '191C999'
    # Nothing from the other garage, and no password hash anywhere
    assert '201D12345' not in raw and 'tester' not in raw and '$2b$' not in raw
    assert len(data['cars']) == 1 and mine.registration == '201D12345'
    assert client.get('/account').status_code == 200


def test_delete_account_removes_everything_of_theirs_only(app, client, mary):
    _fill(1, '201D12345')
    before = _counts()
    mary_client, user_id, garage_id = mary
    folder = os.path.join(app.config['UPLOAD_DIR'], str(garage_id))
    assert os.path.isdir(folder)

    # Wrong password, or no typed confirmation: nothing happens
    assert mary_client.post('/account/delete', data={'del-password': 'wrong', 'del-confirm': 'DELETE'}).status_code == 400
    assert mary_client.post('/account/delete', data={'del-password': PASSWORD, 'del-confirm': 'delete'}).status_code == 400
    assert _counts() == before

    r = mary_client.post('/account/delete', data={'del-password': PASSWORD, 'del-confirm': 'DELETE'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    # Exactly one of everything went: theirs
    after = _counts()
    assert after == {k: v - (1 if k != 'user' else 1) for k, v in before.items()}
    assert _db.session.get(User, user_id) is None and _db.session.get(Garage, garage_id) is None
    assert Car.query.one().registration == '201D12345' and Car.query.one().garage_id == 1
    assert not os.path.exists(folder)
    assert os.path.isfile(uploads.upload_path(1, uploads.INVOICES, 'invoice_1_abc.pdf'))   # ours untouched
    # The lookup record survives, unlinked
    lookup = VehicleLookup.query.one()
    assert lookup.user_id is None and lookup.garage_id is None
    # They are logged out, and can't log back in
    assert mary_client.get('/cars').status_code == 302
    r = mary_client.post('/login', data={'email': 'mary@example.com', 'password': PASSWORD})
    assert 'Invalid email or password' in r.get_data(as_text=True)


def test_only_admin_cannot_delete_themselves(client):
    page = client.get('/account').get_data(as_text=True)
    assert 'only administrator' in page
    r = client.post('/account/delete', data={'del-password': 'x', 'del-confirm': 'DELETE'})
    assert r.status_code == 302 and User.query.count() == 1


def test_shared_garage_survives_and_changes_hands(app, mary):
    mary_client, user_id, garage_id = mary
    other = User(first_name='sam', email='sam@example.com', password='x', email_verified_at=datetime.utcnow())
    _db.session.add(other)
    _db.session.flush()
    _db.session.add(GarageMember(garage_id=garage_id, user_id=other.id, role='member'))
    _db.session.commit()
    assert 'garage is shared' in mary_client.get('/account').get_data(as_text=True)

    mary_client.post('/account/delete', data={'del-password': PASSWORD, 'del-confirm': 'DELETE'})
    assert _db.session.get(User, user_id) is None
    assert Car.query.filter_by(garage_id=garage_id).count() == 1
    member = GarageMember.query.filter_by(garage_id=garage_id).one()
    assert member.user_id == other.id and member.role == 'owner'


def test_change_password(mary):
    mary_client, user_id, _gid = mary
    bad = mary_client.post('/account/password', data={'pw-current_password': 'wrong', 'pw-password': 'another pass',
                                                      'pw-confirm_password': 'another pass'})
    assert bad.status_code == 400 and 'your current password' in bad.get_data(as_text=True)
    # The page is in the car page's style; deleting is shut away until asked for, and opens when its form comes back wrong
    page = mary_client.get('/account').get_data(as_text=True)
    assert 'class="cp ac"' in page and '<details class="ac-delete">' in page and 'you log in with this' not in page
    wrong = mary_client.post('/account/delete', data={'del-password': 'wrong', 'del-confirm': 'DELETE'})
    assert wrong.status_code == 400 and '<details class="ac-delete" open>' in wrong.get_data(as_text=True)
    ok = mary_client.post('/account/password', data={'pw-current_password': PASSWORD, 'pw-password': 'another pass',
                                                     'pw-confirm_password': 'another pass'})
    assert ok.status_code == 302
    assert bcrypt.check_password_hash(_db.session.get(User, user_id).password, 'another pass')
    # The owner is told, once: the failed attempt sent nothing
    notices = [m for m in mail.outbox if 'your password was changed' in m['subject']]
    assert len(notices) == 1 and notices[0]['to'] == _db.session.get(User, user_id).email


def test_account_pages_need_login(app):
    anon = app.test_client()
    assert anon.get('/account').status_code == 302
    for url in ('/account/export', '/account/delete', '/account/password'):
        assert anon.post(url).status_code == 302 and '/login' in anon.post(url).headers['Location']


def test_housekeeping_removes_unconfirmed_accounts_and_old_lookups(app, mary):
    app.config['VEHICLE_LOOKUP_CACHE_DAYS'] = 180
    now = datetime.utcnow()
    old = create_user_with_garage('ghost', 'ghost@example.com', 'x')
    new = create_user_with_garage('fresh', 'fresh@example.com', 'x')
    _db.session.flush()
    old.date_added = now - timedelta(days=8)
    new.date_added = now - timedelta(days=2)
    _db.session.add(VehicleLookup(registration='OLD1', provider='regcheck', success=True, charged=True,
                                  date_added=now - timedelta(days=200)))
    _db.session.commit()

    assert purge_stale_data() == (1, 1)
    names = {u.first_name for u in User.query}
    assert names == {'tester', 'mary', 'fresh'}                 # verified and recent accounts stay
    assert Garage.query.count() == 3
    assert [l.registration for l in VehicleLookup.query] == ['191C999']
    assert purge_stale_data() == (0, 0)


def test_change_name(client, app):
    page = client.get('/account').get_data(as_text=True)
    assert 'name="nm-first_name"' in page and 'Username' not in page
    r = client.post('/account/name', data={'nm-first_name': ' Georgina ', 'nm-last_name': 'Byrne'}, follow_redirects=True)
    assert 'Name saved' in r.get_data(as_text=True)
    user = User.query.filter_by(email='tester@example.com').one()
    assert user.full_name == 'Georgina Byrne'
    assert '>Georgina<' in client.get('/dashboard').get_data(as_text=True)

    assert client.post('/account/name', data={'nm-first_name': '', 'nm-last_name': 'Byrne'}).status_code == 400
    assert User.query.filter_by(email='tester@example.com').one().first_name == 'Georgina'


def test_account_without_a_name_falls_back_to_the_email(app):
    user = User(email='noname@example.com', password='x')
    assert user.display_name == 'noname' and user.full_name == ''
