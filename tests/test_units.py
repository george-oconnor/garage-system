"""Kilometres or miles, L/100 km or mpg (garagesystem/units.py)."""
import json
from datetime import date

import pytest

from garagesystem import db, units
from garagesystem.cars import plan
from garagesystem.models import CarReport, FuelLog, MaintenanceSchedule, MileageLog, ServiceEvent, Task
from tests.factories import GARAGE_ID, log_mileage, make_car, make_event
from tests.test_api import phone  # noqa: F401


@pytest.fixture
def person(user):
    return user


@pytest.fixture
def miles(person):
    person.distance_unit, person.economy_unit = 'mi', 'mpg'
    db.session.commit()
    return person


def words(client, path):
    return ' '.join(client.get(path).get_data(as_text=True).split())


def test_the_wording(app, person):
    with units.using(person):
        assert (units.dist(80000), units.dist(0), units.dist(None)) == ('80,000 km', '0 km', '')
        assert units.economy(6.2) == '6.2 L/100km' and units.economy(17.5, electric=True) == '17.5 kWh/100km'
        assert units.per_distance(0.1) == 0.1 and units.neat(15000) == 15000 and units.factor() == 1
        person.distance_unit, person.economy_unit = 'mi', 'mpg'
        assert (units.dist(80000), units.dist(0), units.dist(None)) == ('49,710 mi', '0 mi', '')
        assert units.economy(6.2) == '45.6 mpg' and units.economy(17.5, electric=True) == '3.6 mi/kWh'
        assert units.per_distance(0.1) == pytest.approx(0.1609, abs=1e-4)
        assert units.dist(units.neat(15000)) == '9,500 mi'
        assert units.economy(None) == '' and units.per_distance(None) is None
        person.distance_unit = 'km'                       # the two are apart: km and mpg is a choice
        assert units.dist(80000) == '80,000 km' and units.economy(6.2) == '45.6 mpg'
    assert units.dist(80000) == '80,000 km'               # nobody signed in


def test_a_reading_sent_back_untouched_is_kept():
    for km in range(100000, 100200):
        shown = round(km / units.KM_PER_MILE)
        assert units.to_km(shown, 'mi', held=km) == km
        assert round(units.to_km(shown, 'mi') / units.KM_PER_MILE) == shown      # and typed miles come back as typed
    assert units.to_km(1000, 'mi', held=5000) == units.to_km(1000, 'miles') == 1609
    assert units.to_km(1000, 'km', held=5000) == 1000 and units.to_km(None, 'mi', held=5) is None


def test_the_account_page_keeps_the_choice(client, person):
    page = words(client, '/account')
    assert 'Fuel economy' in page and '<option value="km" selected>' in page and '<option value="l100" selected>' in page
    assert 'Units saved.' in client.post('/account/units', data={'distance': 'mi', 'economy': 'mpg'},
                                         follow_redirects=True).get_data(as_text=True)
    db.session.refresh(person)
    assert (person.distance_unit, person.economy_unit) == ('mi', 'mpg')
    page = words(client, '/account')
    assert '<option value="mi" selected>' in page and '<option value="mpg" selected>' in page
    client.post('/account/units', data={'distance': 'furlongs', 'economy': 'l100'})
    db.session.refresh(person)
    assert (person.distance_unit, person.economy_unit) == ('mi', 'mpg')           # all or nothing


def full_car():
    car = make_car(current_mileage=80000, purchase_mileage=50000, purchase_date=date(2023, 1, 5), fuel_type='Diesel')
    log_mileage(car, date(2024, 1, 5), 60000)
    log_mileage(car, date(2025, 1, 5), 80000)
    make_event(car, date(2025, 1, 5), mileage=79000, title='Big service')
    db.session.add(MaintenanceSchedule(car_id=car.id, name='Timing belt', interval_km=100000, last_done_mileage=20000))
    for day, km in ((date(2025, 2, 1), 80100), (date(2025, 2, 20), 80800)):
        db.session.add(FuelLog(car_id=car.id, date=day, mileage=km, litres=43.4, total_cost=70, full_tank=True))
    log_mileage(car, date(2025, 2, 20), 80800)
    db.session.commit()
    return car


def test_the_car_page_in_each(client, person):
    car = full_car()
    page = words(client, f'/cars/{car.id}')
    assert '80,800 km' in page and '6.2 <small>L/100km</small>' in page and '€0.100 <small>a km</small>' in page
    assert 'At 120,000 km' in page and 'every 15,000 km' in page and 'perKm = 1;' in page and ' mi ' not in page.split('<option')[0]
    person.distance_unit, person.economy_unit = 'mi', 'mpg'
    db.session.commit()
    page = words(client, f'/cars/{car.id}')
    assert '50,207 mi' in page and '45.6 <small>mpg</small>' in page and '€0.161 <small>a mile</small>' in page
    assert 'At 74,565 mi' in page and 'every 9,500 mi' in page and 'var unit = "mi", perKm = 0.62' in page
    assert '80,800' not in page and '80,000 km' not in page and 'L/100km' not in page


@pytest.mark.parametrize('path', ['/dashboard', '/cars', '/cars/{0}/edit', '/cars/{0}/events/new', '/board',
                                  '/cars/{0}/schedule/1/edit', '/events/1', '/events/1/edit'])
def test_no_km_is_left_on_the_other_pages(client, miles, path):
    import re
    car = full_car()
    db.session.add(Task(garage_id=GARAGE_ID, car_id=car.id, title='Tyres', due_mileage=90000))
    db.session.commit()
    answer = client.get(path.format(car.id), follow_redirects=True)
    assert answer.status_code == 200
    page = re.sub(r'<option[^>]*>.*?</option>', '', answer.get_data(as_text=True))
    assert not re.search(r'\d\s*km\b', page), re.search(r'.{80}\d\s*km\b', page, re.S).group()


def test_the_printed_history(client, miles, monkeypatch):
    from garagesystem.upkeep import history
    pages = []
    real = history.render_template
    monkeypatch.setattr(history, 'render_template', lambda *a, **kw: pages.append(real(*a, **kw)) or pages[-1])
    assert client.get(f'/cars/{full_car().id}/history.pdf').status_code == 200
    assert '50,207 mi' in pages[0] and '45.6 mpg' in pages[0] and '80,800' not in pages[0] and 'L/100km' not in pages[0]


def test_saving_forms_untouched_changes_nothing(client, miles):
    car = full_car()
    car.current_mileage, car.purchase_mileage = 80801, 50001
    event, item = ServiceEvent.query.one(), MaintenanceSchedule.query.filter_by(name='Timing belt').one()
    task = Task(garage_id=GARAGE_ID, car_id=car.id, title='Tyres', due_mileage=90001)
    db.session.add(task)
    db.session.commit()
    logs = MileageLog.query.count()
    page = words(client, f'/cars/{car.id}/edit')
    assert 'value="50207"' in page and 'value="31069"' in page and '<option selected value="mi">' in page
    client.post(f'/cars/{car.id}/edit', data={
        'registration': car.registration, 'make': car.make, 'model': car.model, 'year': car.year, 'fuel_type': 'Diesel',
        'current_mileage': 50207, 'current_mileage_unit': 'mi', 'purchase_mileage': 31069, 'purchase_mileage_unit': 'mi',
        'purchase_date': '2023-01-05'})
    assert 'value="62137"' in words(client, f'/cars/{car.id}/schedule/{item.id}/edit')
    client.post(f'/cars/{car.id}/schedule/{item.id}/edit', data={
        'name': 'Timing belt', 'interval_km': 62137, 'interval_unit': 'mi', 'last_done_mileage': 12427, 'last_done_mileage_unit': 'mi'})
    client.post(f'/board/tasks/{task.id}', data={'title': 'Tyres', 'car_id': car.id, 'status': 'todo', 'priority': 'high',
                                                 'due_mileage': 55924, 'due_mileage_unit': 'mi', 'submit': 'Save'})
    db.session.expire_all()
    assert (car.current_mileage, car.purchase_mileage) == (80801, 50001)
    assert (item.interval_km, item.last_done_mileage) == (100000, 20000)
    assert (task.due_mileage, task.priority) == (90001, 'high')
    # Only the mileage it was bought at is added to the log: no reading a km out from one it has.
    assert MileageLog.query.count() == logs + 1 and MileageLog.query.filter_by(is_purchase_mileage=True).one().mileage == 50001


def test_typed_miles_are_kept_as_km(client, miles):
    car = full_car()
    client.post(f'/cars/{car.id}/schedule/add', data={'sched-name': 'Brake fluid', 'sched-interval_km': 10000, 'sched-interval_unit': 'mi'})
    client.post(f'/cars/{car.id}/schedule/presets', data={'preset': 'Air filter'})
    assert MaintenanceSchedule.query.filter_by(name='Brake fluid').one().interval_km == 16093
    assert units.dist(MaintenanceSchedule.query.filter_by(name='Air filter').one().interval_km) == '29,773 km'     # 18,500 miles
    said = client.post(f'/cars/{car.id}/mileage/add', data={'mileage': 51000, 'mileage_unit': 'mi', 'date': '2025-06-01'},
                       follow_redirects=True).get_data(as_text=True)
    assert 'Mileage of 51,000 mi logged.' in said
    assert MileageLog.query.order_by(MileageLog.id.desc()).first().mileage == 82077


def test_the_schedule_takes_the_last_service_to_the_km(client, miles):
    car = full_car()
    item = MaintenanceSchedule.query.filter_by(name='Timing belt').one()
    client.post(f'/cars/{car.id}/schedule/last-done', data={'item': item.id, 'mileage': '49088', 'unit': 'mi', 'held': '79000'})
    assert item.last_done_mileage == 79000
    client.post(f'/cars/{car.id}/schedule/last-done', data={'item': item.id, 'mileage': '40000', 'unit': 'mi', 'held': ''})
    assert item.last_done_mileage == 64374


def test_the_reminder_is_in_the_readers_units(app, person):
    from garagesystem import reminders
    car = full_car()
    item = {'key': 'k', 'stage': 'soon', 'car': car, 'title': 'Timing belt', 'due_date': None, 'due_mileage': 81800, 'notes': None}
    today = date(2025, 3, 1)
    for build in (reminders.build_email, reminders.build_html):
        person.distance_unit = 'km'
        assert 'at 81,800 km (1,000 km to go)' in ''.join(build(person, car.garage, [item], today, 'https://x.test'))
        person.distance_unit = 'mi'
        assert 'at 50,828 mi (621 mi to go)' in ''.join(build(person, car.garage, [item], today, 'https://x.test'))


def test_the_plan_words_both(app, miles):
    with units.using(miles):
        assert plan.every(16093, 12) == '10,000 mi or 12 months' and plan.distance(-1609) == '1,000 mi over'


def test_the_app_reads_and_sets_them(phone, person):
    client, key = phone
    assert client.get('/api/v1/me', headers=key).json['user']['units'] == {'distance': 'km', 'economy': 'l_per_100km'}
    r = client.put('/api/v1/account/units', headers=key, json={'distance': 'miles'})
    assert r.status_code == 200 and r.json['user']['units'] == {'distance': 'miles', 'economy': 'l_per_100km'}
    r = client.put('/api/v1/account/units', headers=key, json={'economy': 'mpg'})
    assert r.json['user']['units'] == {'distance': 'miles', 'economy': 'mpg'}
    r = client.put('/api/v1/account/units', headers=key, json={'distance': 'km', 'economy': 'knots'})
    assert r.status_code == 400 and r.json['error']['field'] == 'economy'
    assert client.get('/api/v1/me', headers=key).json['user']['units'] == {'distance': 'miles', 'economy': 'mpg'}
    assert client.put('/api/v1/account/units', json={'distance': 'km'}).status_code == 401


def test_the_app_is_still_sent_km(phone, miles):
    """Its numbers stay in km whatever the setting, and one sent back in miles as it was shown is kept."""
    client, key = phone
    car = full_car()
    sent = client.get(f'/api/v1/cars/{car.id}', headers=key).json['car']
    assert sent['mileage'] == 80800 and sent['fuel']['average_l_per_100km'] == 6.2
    event = sent['events'][0]
    r = client.put(f"/api/v1/events/{event['id']}", headers=key,
                   json={'title': 'Big service', 'type': 'Service', 'date': '2025-01-05', 'mileage': 49088, 'unit': 'miles'})
    assert r.status_code == 200 and r.json['event']['mileage'] == 79000


def test_a_fixed_distance_follows_whoever_is_reading(app, client, person):
    """A filter on a number written in a template is worked out once and kept, unless it is told not to be."""
    app.jinja_env.cache.clear()
    assert 'within 30 days or 1,000 km' in words(client, '/board')
    person.distance_unit = 'mi'
    db.session.commit()
    assert 'within 30 days or 621 mi' in words(client, '/board')
    person.distance_unit = 'km'
    db.session.commit()
    assert 'within 30 days or 1,000 km' in words(client, '/board')


def test_a_history_checks_readings(phone, person, client):
    """Its readings follow the reader too. One listed in both units shows once, as recorded in theirs."""
    def reading(day, value, unit, source='MOTORING WEBSITE'):
        return {'date_of_mileage_observation': day, 'mileage_observed': value, 'mileage_unit': unit,
                'source_of_mileage_observation': source}
    car = make_car(current_mileage=120000)
    report = CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps({'success': True, 'result': {
        'report_details': {'report_summary': {}, 'report_details': {'mileage': {'mileage_data_items': [
            reading('2012-03-03', 83000, 'kms'), reading('2012-03-03', 51575, 'miles'),
            reading('2012-03-10', 83000, 'kms'),                       # the same advert a week on
            reading('2015-05-05', 62000, 'miles', 'TRADE'), reading('2018-08-08', 110000, 'kms', 'NCT'),
            reading('2018-08-08', 110000, 'kms', 'TRADE')]}}}}}))
    db.session.add(report)
    db.session.commit()

    def shown():
        page = words(client, f'/cars/{car.id}/reports/{report.id}')
        app, key = phone
        doc = app.get(f'/api/v1/cars/{car.id}/reports/{report.id}', headers=key).json['report']
        blocks = {b['title']: b['rows'] for b in doc['blocks'] if b['title'] in ('Mileage Readings', 'Timeline')}
        card = [r['title'] for r in blocks['Mileage Readings']]
        line = [r['detail'] for r in blocks['Timeline'] if r['title'] == 'Mileage recorded']
        assert all(f'<p class="cp-title">{text}</p>' in page for text in card) and all(text in page for text in line)
        return card, line
    assert shown() == (['83,000 km', '83,000 km', '99,779 km', '110,000 km', '110,000 km'],
                       ['110,000 km (nct)', '110,000 km (trade)', '99,779 km (trade)', '83,000 km (motoring website)'])
    person.distance_unit = 'mi'
    db.session.commit()
    card, line = shown()
    assert card == ['51,575 mi', '51,574 mi', '62,000 mi', '68,351 mi', '68,351 mi']
    assert line[:3] == ['68,351 mi (nct)', '68,351 mi (trade)', '62,000 mi (trade)'] and len(line) == 4
