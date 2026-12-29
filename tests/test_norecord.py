"""A report the provider has nothing for isn't offered for that car again; one
that failed for another reason is (garagesystem/cars/norecord.py)."""
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import requests
import sqlalchemy as sa

from garagesystem import db as _db
from garagesystem.account import delete_account
from garagesystem.cars import norecord, reports
from garagesystem.models import Car, CarReport, NoRecord, Purchase, ReportVoucher, User
from tests.conftest import login
from tests.test_app_orders import PLATE, _signed_in, phone         # noqa: F401  (fixtures)
from tests.test_checks import member, world                         # noqa: F401  (fixtures)
from tests.test_payments import FAILED
from tests.test_reports import Answer

VIN = 'TMBAG7NE0L0000001'
HISTORY = reports.KINDS['dealer_history']
READY = Answer({'success': True, 'result': {'service_events': []}})
EMPTY = Answer({}, 204)
DOWN = Answer({'success': False, 'error': 'Down'}, 503)


@pytest.fixture
def mine(phone, member):
    car = Car(make='Skoda', model='Octavia', registration=PLATE, vin=VIN, garage_id=member.garage.id)
    _db.session.add(car)
    _db.session.commit()
    return car


def _offered(phone, car):
    return [r['key'] for r in phone.get('/shop').json['reports'] if r['car_id'] == car.id]


def _buy(phone, world, car, *answers):
    price = next(r['price'] for r in phone.get('/shop').json['reports'] if r['key'] == 'dealer_history')
    order = phone.post('/orders', report='dealer_history', price=price, agree=True, car_id=car.id).json['order']
    world['stripe'].pay(_db.session.get(Purchase, order).stripe_session_id)
    world['answers'] = list(answers)
    return order, phone.get(f'/orders/{order}').json


@pytest.mark.parametrize('answer, nothing', [
    (EMPTY, True), (Answer(FAILED, 404), True), (Answer(FAILED, 200), True), (Answer({'success': True, 'result': None}, 206), True),
    (Answer({'success': False, 'error': 'Manufacturer not supported'}, 400), True),
    (DOWN, False), (Answer({'success': False, 'error': 'Vehicle not found'}, 503), False), (Answer({}, 429), False), (Answer({}, 403), False),
    # Refused without saying it has nothing: that may be the request, not the car
    (Answer({'success': False, 'error': 'Bad request'}, 400), False),
    (Answer({'success': False, 'error': 'Required parameter not found'}, 400), False),
    (Answer({'message': 'Not Found'}, 404), False),                         # the address has gone, not the car
    (Answer({'success': True, 'result': ['something new']}), False)])
def test_which_failures_are_for_good(phone, world, mine, answer, nothing):
    order, body = _buy(phone, world, mine, answer)
    assert body['status'] == 'refunded' and body['again'] is not nothing and body['path'] is None
    assert body['title'] == "Sorry, we couldn't get your Dealer Service History"
    assert body['money'].startswith('You have been refunded €')
    assert ('main dealer records' in body['why']) is nothing and ('try again' in body['why']) is not nothing
    assert ('dealer_history' in _offered(phone, mine)) is not nothing and 'build_sheet' in _offered(phone, mine)
    page = _signed_in(phone, order)
    assert 'Sorry, we couldn&#39;t get your Dealer Service History' in page and 'You have been refunded €' in page


def test_out_of_reach_is_not_for_good(phone, world, mine, monkeypatch):
    def down(*a, **k):
        raise requests.exceptions.ConnectionError
    monkeypatch.setattr(reports.requests, 'get', down)
    assert _buy(phone, world, mine)[1]['again'] is True and NoRecord.query.count() == 0


def test_it_cannot_be_ordered_by_another_way(phone, world, mine, member):
    _buy(phone, world, mine, EMPTY)
    refused = phone.post('/orders', report='dealer_history', price=5.99, agree=True, car_id=mine.id)
    assert refused.status_code == 404 and Purchase.query.count() == 1
    _db.session.add(ReportVoucher(user_id=member.id, kind='dealer_history'))
    _db.session.commit()
    gift, = phone.get('/garage').json['gifts']
    assert 'no main dealer records' in next(c for c in gift['cars'] if c['car_id'] == mine.id)['needs']


def test_the_site_does_not_offer_it_either(app, phone, world, mine, member):
    _buy(phone, world, mine, EMPTY)
    site = login(app.test_client(), member)
    assert '/reports/order/dealer_history' not in site.get(f'/cars/{mine.id}').get_data(as_text=True)
    page = site.get(f'/cars/{mine.id}/reports/order/dealer_history').get_data(as_text=True)
    assert 'no main dealer records for this car' in page and 'name="agree"' not in page
    site.post(f'/cars/{mine.id}/reports/order/dealer_history', data={'agree': '1'})
    assert Purchase.query.count() == 1 and len(world['calls']) == 1
    # A check on a plate that has no history isn't sold twice either
    _db.session.add(NoRecord(garage_id=member.garage.id, kind='history_check', asked_by='12D999'))
    _db.session.commit()
    asked = site.get('/check?registration=12-D-999', follow_redirects=True).get_data(as_text=True)
    assert 'no history under this registration' in asked and 'name="agree"' not in asked


def test_a_corrected_vin_puts_it_back(phone, world, mine):
    _buy(phone, world, mine, EMPTY)
    assert 'dealer_history' not in _offered(phone, mine)
    mine.vin = 'TMBAG7NE0L0000002'
    _db.session.commit()
    assert 'dealer_history' in _offered(phone, mine)


def test_it_comes_back_if_the_provider_ever_has_it(phone, world, mine):
    _buy(phone, world, mine, EMPTY)
    world['answers'] = [EMPTY, DOWN, READY]
    for left in (1, 1, 0):          # asked for without being offered, as the plans' own fetches are
        reports.order(mine, HISTORY, None, paid=True)
        assert NoRecord.query.count() == left


def test_both_suppliers_have_to_say_so(phone, world, mine):
    sheet = reports.KINDS['build_sheet']
    for answers, nothing in (([EMPTY, DOWN], False), ([DOWN, EMPTY], False), ([EMPTY, EMPTY], True)):
        world['answers'] = answers
        report, _ = reports.order(mine, sheet, None, paid=True)
        assert report.status == 'failed' and ('build_sheet' in norecord.kinds_for(mine)) is nothing


def test_a_car_that_is_only_looked_up(phone, world):
    """It is taken out of the garage again when nothing comes of it, and is still remembered."""
    phone.post('/shop/plate', registration=PLATE)
    order = phone.order('dealer_history', 5.99, mileage=None).json['order']
    world['stripe'].pay(Purchase.query.one().stripe_session_id)
    world['answers'] = [EMPTY]
    assert phone.get(f'/orders/{order}').json['again'] is False and Car.query.count() == 0
    body = phone.post('/shop/plate', registration=PLATE).json
    assert [r['key'] for r in body['reports']] == ['history_check', 'valuation', 'forecast', 'build_sheet'] and body['later'] == []
    assert phone.order('dealer_history', 5.99, mileage=None).status_code == 404


def test_watching_an_order_does_not_ask_stripe(phone, world, mine):
    order = phone.post('/orders', report='dealer_history', price=5.99, agree=True, car_id=mine.id).json['order']
    world['stripe'].pay(_db.session.get(Purchase, order).stripe_session_id)
    asked = len(world['stripe'].calls)
    body = phone.get(f'/orders/{order}?watch=1').json
    assert body['status'] == 'created' and body['title'] is None and body['again'] is None
    assert len(world['stripe'].calls) == asked and world['calls'] == []
    assert 'order-watch' in phone.get('/garage').json['can']


def test_one_that_failed_while_being_prepared(phone, world, mine, member):
    report = CarReport(car_id=mine.id, user_id=member.id, kind='history_check', status='pending', mileage=1000)
    _db.session.add(report)
    _db.session.commit()
    world['answers'] = [Answer(FAILED, 404)]
    reports.check_again(report, waits=())
    assert report.status == 'failed' and norecord.kinds_for(mine) == {'history_check'}


def test_it_goes_with_the_garage(phone, world, mine, member):
    _buy(phone, world, mine, EMPTY)
    assert NoRecord.query.count() == 1
    delete_account(_db.session.get(User, member.id))
    assert NoRecord.query.count() == 0


def test_the_migration_counts_recent_plain_answers(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = next((Path(__file__).parent.parent / 'migrations' / 'versions').glob('b6e1f4a8d275_*.py'))
    spec = importlib.util.spec_from_file_location('no_record_migration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(f'sqlite:///{tmp_path}/old.db')
    now, old = datetime.utcnow(), datetime.utcnow() - timedelta(days=60)
    said = 'The provider has nothing on record for this car'
    with engine.begin() as conn:
        for made in ('CREATE TABLE garage (id INTEGER PRIMARY KEY)', 'CREATE TABLE purchase (id INTEGER PRIMARY KEY)',
                     'CREATE TABLE car (id INTEGER PRIMARY KEY, garage_id INTEGER, vin VARCHAR(20))',
                     'CREATE TABLE car_report (id INTEGER PRIMARY KEY, car_id INTEGER, kind VARCHAR(30), status VARCHAR(10), '
                     'error VARCHAR(300), date_added DATETIME)', 'INSERT INTO purchase (id) VALUES (1)'):
            conn.execute(sa.text(made))
        for n in range(1, 7):
            conn.execute(sa.text('INSERT INTO car VALUES (:n, 1, :vin)'), {'n': n, 'vin': f'vin-{n}'})
        for car, kind, status, error, when in (
                (1, 'dealer_history', 'failed', said, now), (1, 'dealer_history', 'failed', said, now),
                (2, 'dealer_history', 'failed', 'One Auto API could not be reached. Try again in a moment.', now),
                (3, 'dealer_history', 'failed', said, old), (4, 'build_sheet', 'failed', said, now),
                (5, 'dealer_history', 'failed', said, now), (5, 'dealer_history', 'ready', None, now),
                (6, 'dealer_history', 'failed', 'Vehicle Not Found', now)):
            conn.execute(sa.text('INSERT INTO car_report (car_id, kind, status, error, date_added) VALUES (:c, :k, :s, :e, :w)'),
                         {'c': car, 'k': kind, 's': status, 'e': error, 'w': when})
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        assert conn.execute(sa.text('SELECT garage_id, kind, asked_by FROM no_record ORDER BY id')).fetchall() == [
            (1, 'dealer_history', 'VIN1'), (1, 'dealer_history', 'VIN6')]
        assert conn.execute(sa.text('SELECT none_held FROM purchase')).scalar() == 0
        module.downgrade()
        assert not sa.inspect(conn).has_table('no_record')
