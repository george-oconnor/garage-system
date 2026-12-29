"""Paid reports on a car: who may order, what is spent, and what each report
does once it's in."""
import json
from datetime import date, datetime, timedelta

import pytest

from garagesystem import db as _db
from garagesystem.cars import reports
from garagesystem.models import Car, CarReport, MaintenanceSchedule, MileageLog, ServiceEvent

SCHEDULE = {'success': True, 'result': {
    'normal_services': [
        {'service_description': 'Oil and filter', 'service_interval_desc': 'every 30000 km or 12 months',
         'service_months': 12, 'service_kms': 30000, 'service_time_hours': 1,
         'service_tasks': [{'task_description': 'Engine oil', 'task_action': 'Renew'}],
         'service_parts': [{'part_desc': 'Oil Filter', 'oe_part_number': '074 115 562'}]},
        {'service_description': 'Major', 'service_interval_desc': 'every 60000 km or 24 months',
         'service_months': 24, 'service_kms': 60000}],
    'extra_services': [
        {'service_description': 'Timing Chain', 'service_interval_desc': 'every 300000 km', 'service_months': None,
         'service_kms': 300000, 'service_parts': []},
        {'service_description': 'Brake fluid', 'service_interval_desc': 'every 24 months', 'service_months': 24,
         'service_kms': None}]}}
HISTORY = {'success': True, 'result': {'service_events': [
    {'date_of_service_event': '2024-06-11', 'mileage_unit': 'mi', 'mileage_observed': 10000,
     'service_provider': 'ABC Motors, 1 The Street, Upperville',
     'service_items': [{'item_type': 'Service', 'item_description': 'Oil and filter change'}]},
    {'date_of_service_event': '2023-06-01', 'mileage_unit': 'km', 'mileage_observed': 8000,
     'service_provider': 'ABC Motors', 'service_items': []}]}}
VALUATION = {'success': True, 'result': {
    'retail_low_valuation': 21595, 'retail_average_valuation': 22767, 'retail_high_valuation': 23814,
    'trade_low_valuation': 16351, 'trade_average_valuation': 17239, 'trade_high_valuation': 18032,
    'current_mileage': 80000, 'vehicle_desc': 'Mini Cooper S'}}
IDENTITY = {'success': True, 'result': {
    'manufacturer_desc': 'NISSAN', 'model_desc': 'JUKE', 'colour': 'RED', 'transmission_desc': 'AUTOMATIC',
    'vehicle_identification_number': 'sjnfaaze1u0000001', 'nct_due_date': '2029-01-01', 'number_owners': 1}}


class Answer:
    def __init__(self, body, status=200):
        self.status_code, self.text, self._body = status, json.dumps(body), body

    def json(self):
        return self._body


@pytest.fixture
def api(app, monkeypatch):
    """Stands in for One Auto: answers come from a queue, calls are recorded."""
    app.config.update(ONEAUTOAPI_API_KEY='k', ONEAUTOAPI_BASE_URL='https://sandbox.example', CAR_REPORTS_ENABLED=True)
    state = {'answers': [], 'calls': []}

    def get(url, params=None, headers=None, timeout=None):
        state['calls'].append((url, params))
        return state['answers'].pop(0)
    monkeypatch.setattr(reports.requests, 'get', get)
    monkeypatch.setattr(reports.time, 'sleep', lambda s: None)
    return state


@pytest.fixture
def admin(client, user):
    user.is_admin = True
    _db.session.commit()
    return client


@pytest.fixture
def car(app):
    car = Car(garage_id=1, registration='251-D-561', make='Nissan', model='Juke', year=2025, vin='SJNFAAZE1U0000001')
    _db.session.add(car)
    _db.session.flush()
    _db.session.add_all([MileageLog(car_id=car.id, date=date(2026, 12, 1), mileage=80000),
                         MaintenanceSchedule(car_id=car.id, name='Service', interval_km=15000, interval_months=12,
                                             is_service=True)])
    _db.session.commit()
    return car


def test_only_administrators_see_or_order_reports(client, user, car, api):
    user.is_admin = False
    _db.session.commit()
    assert 'reports-tab' not in client.get(f'/cars/{car.id}').get_data(as_text=True)
    page = client.get('/reports').get_data(as_text=True)                # its own page has nothing to sell them
    assert 'Reports you get for your cars show here.' in page and 'Check any car' not in page and 'Available' not in page
    assert client.get(f'/cars/{car.id}/reports/order/valuation').status_code == 404
    assert client.post(f'/cars/{car.id}/reports/order/valuation').status_code == 404
    assert api['calls'] == [] and CarReport.query.count() == 0


def test_the_reports_page(admin, car, api, monkeypatch):
    """Everything the cars hold in one place, and the way to more. Reading it spends nothing."""
    from datetime import datetime
    from garagesystem import checks
    for kind, status, day in (('history_check', 'ready', 2), ('valuation', 'pending', 3), ('build_sheet', 'expired', 1), ('schedule', 'failed', 4)):
        _db.session.add(CarReport(car_id=car.id, kind=kind, status=status, date_added=datetime(2026, 11, day, 9), mileage=80000,
                                  raw_response=json.dumps({'result': {'report_details': {'report_summary': {'is_written_off': False}}}})))
    _db.session.commit()
    ids = {r.kind: r.id for r in CarReport.query}
    monkeypatch.setattr(checks, 'open_to', lambda user: True)
    page = admin.get('/reports').get_data(as_text=True)
    kept = page.split('Your reports')[1].split('Available')[0]
    assert kept.index('Valuation') < kept.index('History Check') < kept.index('Build Sheet') and 'never written off' in kept
    assert '2 Nov 2026 · at 80,000 km' in kept
    assert f"/cars/{car.id}/reports/{ids['history_check']}" in kept and f"/cars/{car.id}/reports/{ids['valuation']}" in kept
    assert f"/cars/{car.id}/reports/{ids['build_sheet']}" not in kept and str(ids['schedule']) + '"' not in kept
    assert f'/cars/{car.id}#reports' in page.split('Available')[1] and 'action="/check"' in page
    assert 'aria-current="page"' in page and 'href="/reports"' in admin.get('/cars').get_data(as_text=True)
    assert api['calls'] == []


def test_nothing_is_spent_until_the_button_is_pressed(admin, car, api):
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Valuation' in page and '€0.84' in page and '€14.40' in page
    page = admin.get(f'/cars/{car.id}/reports/order/valuation').get_data(as_text=True)
    assert 'Get it for €0.84' in page and '80,000 km' in page
    assert api['calls'] == [] and CarReport.query.count() == 0
    assert admin.get(f'/cars/{car.id}/reports/order/nonsense').status_code == 404


def test_valuation(admin, car, api):
    api['answers'] = [Answer(VALUATION)]
    r = admin.post(f'/cars/{car.id}/reports/order/valuation', follow_redirects=True)
    page = r.get_data(as_text=True)
    assert '€22,767' in page and '€17,239' in page and '€21,595' in page
    # the provider's own card has all six, and with only one provider there is nothing to compare
    assert '<h2>Brego</h2>' in page and '<th>Low</th><td>€21,595</td><td>€16,351</td>' in page
    assert 'Valued as' not in page and page.index('€22,767<span class="vl-star">*') < page.index('* A guide based on market data from Brego, not an offer')
    assert 'class="cp-figure">€22,767<' in page and 'vc-row' not in page and 'Cartell</h2>' not in page
    url, params = api['calls'][0]
    assert url.endswith('/brego/ireland/valuationfromvrm/v2')
    assert params == {'vehicle_registration_mark': '251D561', 'current_kms': 80000}
    report = CarReport.query.one()
    assert (report.kind, report.status, report.cost_cents, report.mileage) == ('valuation', 'ready', 84, 80000)
    # ...and the car page now says what it's worth, with no further call
    car_page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Worth about' in car_page and ' retail · €' in car_page          # and the Reports tab says what it found
    assert len(api['calls']) == 1


def test_forecast_shows_today_and_next_year(admin, car, api):
    now = dict(VALUATION['result'])
    later = {**now, 'retail_average_valuation': 20000, 'current_mileage': 95000}
    api['answers'] = [Answer({'success': True, 'result': {'valuations': [now, later], 'vehicle_desc': 'Mini'}})]
    page = admin.post(f'/cars/{car.id}/reports/order/forecast', follow_redirects=True).get_data(as_text=True)
    assert 'In a year' in page and '€20,000' in page and '€2,767' in page
    params = api['calls'][0][1]
    assert params['kms_per_annum'] > 0 and len(params['forecast_date']) == 10


def test_reports_need_what_they_are_asked_by(admin, car, api):
    car.vin = None
    MileageLog.query.delete()
    _db.session.commit()
    assert 'needs the car&#39;s VIN' in admin.get(f'/cars/{car.id}/reports/order/schedule').get_data(as_text=True)
    # A missing mileage is asked for there and then, and brings them back to the order page
    page = admin.get(f'/cars/{car.id}/reports/order/valuation').get_data(as_text=True)
    assert 'mileage today' in page and f'action="/cars/{car.id}/mileage/add"' in page and 'Get it for' not in page
    assert f'name="next" value="/cars/{car.id}/reports/order/valuation"' in page
    admin.post(f'/cars/{car.id}/reports/order/schedule')
    assert api['calls'] == [] and CarReport.query.count() == 0


def test_daily_cap_stops_spending(admin, car, api, app):
    app.config['CAR_REPORTS_DAILY_CAP_EUR'] = 1
    api['answers'] = [Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    page = admin.post(f'/cars/{car.id}/reports/order/valuation', follow_redirects=True).get_data(as_text=True)
    assert 'spending limit' in page and len(api['calls']) == 1 and CarReport.query.count() == 1


def test_failure_costs_nothing_and_says_why(admin, car, api):
    # (One the provider has nothing for isn't offered again: tests/test_norecord.py.)
    api['answers'] = [Answer({'success': False, 'error': 'Could not be processed'}, 400)]
    page = admin.post(f'/cars/{car.id}/reports/order/valuation', follow_redirects=True).get_data(as_text=True)
    assert 'Could not be processed' in page
    report = CarReport.query.one()
    assert (report.status, report.cost_cents) == ('failed', 0)
    assert 'Get a valuation · €0.84' in page and 'cp-num cp-blank' in page     # still no figure, so the way to get one
    # It isn't among the car's reports afterwards, and its own address leads back to the car
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Failed' not in page and 'Could not be fetched' not in page and f'/cars/{car.id}/reports/{report.id}"' not in page
    assert admin.get(f'/cars/{car.id}/reports/{report.id}').headers['Location'].endswith(f'/cars/{car.id}')
    # ...while one that worked keeps its link and its Open button
    api['answers'] = [Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    good = CarReport.query.filter_by(status='ready').one()
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert page.count(f'/cars/{car.id}/reports/{good.id}"') >= 2 and f'/cars/{car.id}/reports/{report.id}"' not in page


def test_slow_report_is_collected_later(admin, car, api):
    api['answers'] = [Answer({}, 202)] * 6    # four tries on ordering, two more when the page opens
    page = admin.post(f'/cars/{car.id}/reports/order/build_sheet', follow_redirects=True).get_data(as_text=True)
    report = CarReport.query.one()
    assert report.status == 'pending' and report.cost_cents == 195
    assert 'still preparing' in page and api['answers'] == []
    api['answers'] = [Answer({'success': True, 'result': {'oem_colour_desc': 'Mythical black', 'options': [
        {'factory_code': '1A', 'factory_desc': 'WIFI', 'additional_desc': 'Without Wifi'}]}})]
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'Mythical black' in page and 'Without Wifi' in page
    assert CarReport.query.one().status == 'ready' and CarReport.query.one().cost_cents == 195


def test_schedule_is_shown_and_added_to_the_car(admin, car, api):
    api['answers'] = [Answer(SCHEDULE)]
    page = admin.post(f'/cars/{car.id}/reports/order/schedule', follow_redirects=True).get_data(as_text=True)
    assert 'Timing Chain' in page and 'every 30000 km or 12 months' in page and '074 115 562' in page
    assert api['calls'][0][1] == {'vehicle_identification_number': 'SJNFAAZE1U0000001'}
    report = CarReport.query.one()
    for _ in range(2):   # the second time adds nothing
        admin.post(f'/cars/{car.id}/reports/{report.id}/use')
    items = {i.name: (i.interval_km, i.interval_months) for i in MaintenanceSchedule.query.filter_by(car_id=car.id)}
    assert items == {'Service': (30000, 12), 'Timing Chain': (300000, None), 'Brake fluid': (None, 24)}


def test_dealer_history_becomes_events(admin, car, api):
    _db.session.add(ServiceEvent(car_id=car.id, title='Service', event_type='Service', date=date(2023, 6, 1)))
    _db.session.commit()
    api['answers'] = [Answer(HISTORY)]
    page = admin.post(f'/cars/{car.id}/reports/order/dealer_history', follow_redirects=True).get_data(as_text=True)
    assert 'ABC Motors' in page and '16,093 km' in page and 'Oil and filter change' in page
    report = CarReport.query.one()
    for _ in range(2):
        admin.post(f'/cars/{car.id}/reports/{report.id}/use')
    events = ServiceEvent.query.filter_by(car_id=car.id).order_by(ServiceEvent.date).all()
    assert [e.date for e in events] == [date(2023, 6, 1), date(2024, 6, 11)]      # 2023 was already there
    new = events[1]
    assert (new.mileage_at_event, new.garage_name, new.provider_type) == (16093, 'ABC Motors', 'ThirdParty')
    assert 'Oil and filter change' in new.notes


def test_refresh_updates_facts_but_not_what_the_owner_typed(admin, car, api):
    car.color = 'Burgundy'
    car.vin = None
    _db.session.commit()
    # A car with nothing from the register yet is offered its record
    assert f'/cars/{car.id}/reports/order/refresh' in admin.get(f'/cars/{car.id}').get_data(as_text=True)
    api['answers'] = [Answer(IDENTITY)]
    page = admin.post(f'/cars/{car.id}/reports/order/refresh', follow_redirects=True).get_data(as_text=True)
    # Straight to a page with everything the register said
    assert 'refreshed' in page and 'Everything the vehicle register holds' in page
    for shown in ('Nissan', 'Juke', 'Red', 'Automatic', 'SJNFAAZE1U0000001', '1 Jan 2029', 'Owners'):
        assert shown in page, shown
    assert 'Exported' not in page                      # the register left it empty
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'from the register' in page and '1 Jan 2029' in page and '>See everything</a>' in page
    # ...and once the car holds it, it is no longer among the reports on offer (the others still are)
    assert 'Register Details</h3>' not in page and f'/cars/{car.id}/reports/order/valuation' in page
    # The way to ask the register again is on its own card
    assert f'href="/cars/{car.id}/reports/order/refresh">Check again · €0.18</a>' in page
    car = _db.session.get(Car, car.id)
    assert (car.color, car.vin, car.transmission) == ('Burgundy', 'SJNFAAZE1U0000001', 'Automatic')
    # A registration the register doesn't know changes nothing and costs nothing
    api['answers'] = [Answer({'success': True, 'result': {}})]
    admin.post(f'/cars/{car.id}/reports/order/refresh')
    assert 'NISSAN' in _db.session.get(Car, car.id).lookup_data
    assert [r.cost_cents for r in CarReport.query.order_by(CarReport.id)] == [18, 0]


def test_history_check_page(admin, car, api):
    details = {'car_history_check_report_id': 'IET-12A34B', 'car_history_check_report_public_url': 'https://www.cartell.ie/x',
               'report_summary': {'is_finance_outstanding': True, 'is_written_off': False, 'is_mileage_discrepancy': False},
               'report_details': {'vehicle_identity': {'number_owners': 2}, 'finance_data': {'finance_company': 'Acme Finance'},
                                  'mileage': {'mileage_data_items': [{'date_of_mileage_observation': '2024-01-01',
                                                                      'mileage_observed': 50000, 'mileage_unit': 'km'}]}}}
    # First "accepted" with nothing in it, then the real thing
    api['answers'] = [Answer({'success': True, 'result': {'status': 'Accepted'}}),
                      Answer({'success': True, 'result': {'report_details': details}})]
    page = admin.post(f'/cars/{car.id}/reports/order/history_check', follow_redirects=True).get_data(as_text=True)
    assert 'still preparing' in page or 'Acme Finance' in page
    page = admin.get(f'/cars/{car.id}/reports/{CarReport.query.one().id}').get_data(as_text=True)
    assert 'Acme Finance' in page and 'IET-12A34B' in page and '50,000' in page and 'https://www.cartell.ie/x' in page
    # Cartell wants the reading in miles
    assert api['calls'][0][1] == {'vehicle_registration_mark': '251D561', 'current_mileage': 49710}


def test_members_can_read_reports_their_garage_already_has(client, user, car, api):
    _db.session.add(CarReport(car_id=car.id, kind='valuation', status='ready', raw_response=json.dumps(VALUATION)))
    _db.session.commit()
    user.is_admin = False
    _db.session.commit()
    report = CarReport.query.one()
    assert '€22,767' in client.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'Worth about' in client.get(f'/cars/{car.id}').get_data(as_text=True)


def test_deleting_a_car_deletes_its_reports(admin, car, api):
    _db.session.add(CarReport(car_id=car.id, kind='valuation', status='ready', raw_response='{}'))
    _db.session.commit()
    admin.post(f'/cars/{car.id}/delete')
    assert CarReport.query.count() == 0


def test_real_shaped_schedule_is_trimmed_and_understood(admin, car, api):
    """As the live service answers: a timeline of services, each listing
    every brand of every part."""
    def parts(*names):
        return [{'part_desc': n, 'supplier_desc': f'Brand{i}', 'part_number': f'P{i}', 'oe_part_number': None,
                 'part_attributes': [{'name': 'Height [mm]', 'value': '104'}] * 20}
                for n in names for i in range(12)]
    checks = [{'task_id': 'T1', 'task_description': 'Seatbelts', 'task_action': 'Check', 'vehicle_position': 'Floor'}]
    normal = [{'service_description': 'Engine Oil, Oil Filter' + (', Air Filter' if n % 2 == 0 else ''),
               'service_interval_desc': f'every {n * 30000} km or {n * 12} months', 'service_kms': n * 30000,
               'service_months': n * 12, 'service_tasks': checks,
               'service_parts': parts('Engine Oil', 'Oil Filter', *(['Air Filter'] if n % 2 == 0 else []))}
              for n in range(1, 7)]
    extra = [{'service_description': '', 'service_interval_desc': 'every 60000 km or 48 months', 'service_kms': 60000,
              'service_months': 48, 'service_parts': [],
              'service_tasks': [{'task_description': 'Drive belt', 'task_action': 'Check'}]},
             {'service_description': 'Brake Fluid, Filter, interior air', 'service_interval_desc': 'every 30000 km or 24 months',
              'service_kms': 30000, 'service_months': 24, 'service_tasks': [],
              'service_parts': parts('Brake Fluid', 'Filter, interior air')}]
    big = {'success': True, 'result': {'normal_services': normal, 'extra_services': extra}}
    api['answers'] = [Answer(big)]
    page = admin.post(f'/cars/{car.id}/reports/order/schedule', follow_redirects=True).get_data(as_text=True)
    report = CarReport.query.one()
    assert len(report.raw_response) < len(json.dumps(big)) / 10
    assert 'Height [mm]' not in report.raw_response and 'Brand0 P0' in page and 'Brand7' not in page
    assert page.count('1 job(s) and checks') == 2 and 'Same 1 checks as above' in page
    admin.post(f'/cars/{car.id}/reports/{report.id}/use')
    items = {i.name: (i.interval_km, i.interval_months) for i in MaintenanceSchedule.query.filter_by(car_id=car.id)}
    assert items == {'Service': (30000, 12), 'Air Filter': (60000, 24), 'Brake Fluid': (30000, 24),
                     'Filter, interior air': (30000, 24), 'Check Drive belt': (60000, 48)}


def test_nothing_on_record_is_said_plainly(admin, car, api):
    api['answers'] = [Answer({}, 204)]
    page = admin.post(f'/cars/{car.id}/reports/order/dealer_history', follow_redirects=True).get_data(as_text=True)
    assert 'nothing on record for this car' in page and CarReport.query.one().cost_cents == 0


def test_history_check_timeline(admin, car, api):
    rd = {'vehicle_identity': {'first_registration_date': '2007-06-29', 'first_registration_ireland_date': '2007-06-29',
                               'last_sold_date': '2026-02-19', 'number_owners': 8},
          'tax_class_changes': {'tax_class_timeline': [{'tax_class_change_date': '2013-01-07',
                                                        'vehicle_taxation_class': 'HACKNEY'}]},
          'nct_details': {'nct_pass_dates_list': [{'test_date': '2023-07-15'}]},
          'cvrt_details': {'cvrt_expiry_date': '2026-11-15', 'cvrt_timeline': [{'cvrt_recorded_date': '2025-11-15'}]},
          'previous_listings_list': [{'first_seen_date': '2012-03-03', 'advertised_price': 36900, 'source': 'Carzone'}],
          'previous_searches_list': [{'date_of_search': '2018-05-02', 'customer_type': 'Trade'}],
          'owner_history_items': [],
          'mileage': {'mileage_data_items': [
              {'source_of_mileage_observation': 'INITIAL READING', 'date_of_mileage_observation': '2007-06-29', 'mileage_observed': 0},
              {'source_of_mileage_observation': 'TRADE', 'date_of_mileage_observation': '2023-06-28',
               'mileage_observed': 305000, 'mileage_unit': 'kms'},
              {'source_of_mileage_observation': 'TRADE', 'date_of_mileage_observation': '2023-06-28',
               'mileage_observed': 305000, 'mileage_unit': 'kms'},
              {'source_of_mileage_observation': 'THIS CHECK', 'date_of_mileage_observation': '2026-12-23', 'mileage_observed': 1}]}}
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': rd}}})))
    _db.session.commit()
    report = CarReport.query.one()
    events = reports.history_timeline(report)
    assert [(e['date'].year, e['what']) for e in events] == [
        (2026, 'Changed owner'), (2025, 'Passed the commercial test (CVRT)'), (2023, 'Passed the NCT'),
        (2023, 'Mileage recorded'), (2018, 'History checked'), (2013, 'Tax class changed'),
        (2012, 'Advertised for sale'), (2007, 'First registered')]
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'Timeline' in page and '€36,900, Carzone' in page and 'to Hackney' in page and '305,000 km (trade)' in page
    assert 'The date each one bought the car is on Cartell' in page


def test_register_details_sit_apart_from_your_own(admin, car, api):
    car.color = 'Burgundy'
    _db.session.commit()
    api['answers'] = [Answer(IDENTITY)]
    admin.post(f'/cars/{car.id}/reports/order/refresh')
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    yours, register = page.index('Your details'), page.index('From the register')
    assert yours < page.index('Mileage now') < register < page.index('>Owners<', register)
    assert 'Last check ' in page and '(you have Burgundy)' in page


def test_car_page_puts_the_check_and_the_past_in_their_own_places(admin, car, api):
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    for tab in ('Now', 'Events', 'Schedule', 'Fuel', 'Specification', 'Past life', 'Reports'):
        assert f'>{tab}' in page, tab
    # With no check yet the cards stand empty and say how to fill them.
    assert page.count('Not checked') == 3 and page.count('Get the history check · €14.40') == 3
    assert 'Get a valuation · €0.84' in page and 'Technical data' in page
    rd = {'vehicle_identity': {'first_registration_date': '2007-06-29', 'last_sold_date': '2026-02-19', 'number_owners': 8},
          'tax_details': {'tax_expiry_date': '2031-02-28', 'annual_tax_euro': 333},
          'cartell_price_guide': {'retail_valuation_good': 6400, 'trade_valuation_good': 4600},
          'mileage': {'mileage_data_qty': 8},
          'previous_listings_list': [{'first_seen_date': '2012-03-03', 'advertised_price': 36900, 'source': 'Carzone'}]}
    summary = {'is_finance_outstanding': False, 'is_written_off': False, 'is_mileage_discrepancy': True}
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': summary, 'report_details': rd}}})))
    _db.session.commit()
    found = reports.check_summary(car)
    assert (found['finance'], found['mileage_wrong'], found['owners'], found['retail']) == (False, True, 8, 6400)
    assert reports.worth(car)['source'] == 'history check'
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    now = page[page.index('id="now"'):page.index('id="history"')]
    assert '<h2>Checks</h2>' in now and 'Worth about' in now and '€6,400' in now and 'Advertised for sale' not in now
    assert 'Runs out 28 Feb 2031 · from the history check' in page
    assert 'class="cp-price">€333 a year<' in page and 'Tax a year</p><p class="cp-num">€333<' in now   # on the tile and the Money card
    assert 'Insurance</p><p class="cp-num cp-blank">Not set<' in page     # no premium logged yet
    assert 'Not checked' not in page
    past = page[page.index('id="past"'):page.index('id="reports"')]
    assert 'Advertised for sale' in past and '>2012<' in past and "Doesn&#39;t add up" in past and '<small>8 readings</small>' in past
    # A valuation bought since says something very different, so both are shown
    api['answers'] = [Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    assert reports.worth(car)['says'] == '€6,400 to €22,767'


def test_build_sheet_and_repeated_readings_are_tidied(admin, car, api):
    build = CarReport(car_id=car.id, kind='build_sheet', status='ready', raw_response=json.dumps({'success': True, 'result': {
        'manufactured_date': '2007-04-17', 'oem_colour_desc': 'ZERMATT SILVER (798) (798)', 'oem_engine_desc': '3.6L V8',
        'options': [{'factory_desc': 'WITH TOOL KIT'}, {'factory_desc': ''}]}}))
    reading = {'source_of_mileage_observation': 'MOTORING WEBSITE', 'date_of_mileage_observation': '2012-03-03'}
    check = CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps({'success': True, 'result': {
        'report_details': {'report_summary': {}, 'report_details': {'mileage': {'mileage_data_items': [
            {**reading, 'mileage_observed': 83000, 'mileage_unit': 'kms'},
            {**reading, 'mileage_observed': 51575, 'mileage_unit': 'miles'},
            {**reading, 'date_of_mileage_observation': '2012-03-10', 'mileage_observed': 83000, 'mileage_unit': 'kms'}]}}}}}))
    _db.session.add_all([build, check])
    _db.session.commit()
    built = reports.build_facts(build)
    assert built['rows'] == [('Built', '17 Apr 2007'), ('Paint', 'Zermatt Silver (798)'), ('Engine', '3.6L V8')]
    assert built['options'] == ['With tool kit'] and built['paint'] == 'Zermatt Silver'
    years = reports.timeline_by_year(check)
    assert [(year, len(entries)) for year, entries in years] == [(2012, 1)]
    car.color = 'Black'
    _db.session.commit()
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'As it left the factory' in page and 'Zermatt Silver</strong> when it left the factory' in page


def test_worth_says_where_it_comes_from_and_the_chart_can_reach_back(admin, car, api):
    from datetime import date
    reading = {'source_of_mileage_observation': 'MOTORING WEBSITE', 'date_of_mileage_observation': '2012-03-03'}
    rd = {'cartell_price_guide': {'retail_valuation_excellent': 7300, 'retail_valuation_good': 6400, 'retail_valuation_fair': 5550,
                                  'trade_valuation_excellent': 5500, 'trade_valuation_good': 4600, 'trade_valuation_fair': 3700},
          'mileage': {'mileage_data_items': [
              {'source_of_mileage_observation': 'INITIAL READING', 'date_of_mileage_observation': '2007-06-29', 'mileage_observed': 0},
              {**reading, 'mileage_observed': 51575, 'mileage_unit': 'miles'},
              {**reading, 'mileage_observed': 83000, 'mileage_unit': 'kms'},
              {**reading, 'date_of_mileage_observation': '2012-03-05', 'mileage_observed': 51575, 'mileage_unit': 'miles'},
              {'source_of_mileage_observation': 'TRADE', 'date_of_mileage_observation': '2030-01-01', 'mileage_observed': 9},
              {'source_of_mileage_observation': 'THIS CHECK', 'date_of_mileage_observation': '2012-06-01', 'mileage_observed': 1}]}}
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': rd}}})))
    _db.session.commit()
    points = reports.worth(car)['points']
    assert [(p['value'], p['pct']) for p in points] == [(3700, 0.0), (4600, 25.0), (5500, 50.0), (5550, 51.4), (6400, 75.0), (7300, 100.0)]
    assert [p['label'] for p in points if p['shown']] == ['From a dealer, good']
    assert (points[0]['colour'], points[-1]['colour']) == ('#d92d20', '#facc15')
    # Readings before the owner's own: one a day, km preferred to miles, nothing from this check or later
    assert reports.earlier_readings(car, date(2026, 2, 17)) == [
        {'x': '2007-06-29', 'y': 0, 'source': 'First registered'},
        {'x': '2012-03-03', 'y': 83000, 'source': 'Motoring website'},
        {'x': '2012-03-05', 'y': 83002, 'source': 'Motoring website'}]
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Where this comes from' in page and 'Trade-in, fair condition' in page and 'id="mileagePast"' in page
    assert page.index('<h2>Mileage</h2>') < page.index('<h2>Recent events</h2>')



def test_a_valuation_is_offered_as_a_second_opinion_once_there_is_a_history_check(admin, car, api):
    # No history check: the valuations are described as themselves.
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Second opinion' not in page and 'What the car is worth today at its current mileage' in page
    assert reports.checks_value(car) is None

    guide = {'retail_valuation_good': 6400, 'trade_valuation_good': 4600}
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': {'cartell_price_guide': guide}}}})))
    _db.session.commit()
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert page.count('rp-tag">Second opinion<') == 2                      # the valuation and the forecast, nothing else
    assert "Your history check put it at €6,400 from a dealer. A second valuer&#39;s figure for today, at the car&#39;s current mileage." in page
    assert 'for a year from now at the rate you drive' in page
    assert 'What the car is worth today at its current mileage' not in page
    order = admin.get(f'/cars/{car.id}/reports/order/valuation').get_data(as_text=True)
    assert 'Second opinion' in order and 'Your history check put it at €6,400 from a dealer.' in order
    assert 'Second opinion' not in admin.get(f'/cars/{car.id}/reports/order/schedule').get_data(as_text=True)

    # The valuation shows both providers by name, and with the two far apart no average.
    api['answers'] = [Answer(VALUATION)]
    bought = admin.post(f'/cars/{car.id}/reports/order/valuation', follow_redirects=True).get_data(as_text=True)
    assert 'Beside Your History Check' not in bought and '<h2>Brego</h2>' in bought and '<h2>Cartell</h2>' in bought
    assert 'class="cp-figure">€6,400 to €22,767<' in bought and '€4,600 to €17,239' in bought and 'Average' not in bought
    assert bought.count('class="vc-name">Brego<') == bought.count('class="vc-name">Cartell<') == 2
    assert '<th>Good condition</th><td>€6,400</td><td>€4,600</td>' in bought and 'Fair condition' not in bought


def test_a_check_with_no_valuation_leaves_the_valuations_as_they_were(admin, car, api):
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': {}}}})))
    _db.session.add(CarReport(car_id=car.id, kind='valuation', status='ready', raw_response=json.dumps(VALUATION)))
    _db.session.commit()
    assert 'Second opinion' not in admin.get(f'/cars/{car.id}').get_data(as_text=True)
    valuation = CarReport.query.filter_by(kind='valuation').one()
    page = admin.get(f'/cars/{car.id}/reports/{valuation.id}').get_data(as_text=True)
    assert '<h2>Brego</h2>' in page and 'Cartell</h2>' not in page and 'vc-row' not in page


def _two_valuations(car, check_retail, check_trade, days_between=0):
    from datetime import datetime, timedelta
    guide = {'retail_valuation_good': check_retail, 'trade_valuation_good': check_trade}
    bought = datetime(2026, 12, 23, 12)
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', date_added=bought, raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': {'cartell_price_guide': guide}}}})))
    _db.session.add(CarReport(car_id=car.id, kind='valuation', status='ready', date_added=bought + timedelta(days=days_between),
                              raw_response=json.dumps(VALUATION)))
    _db.session.commit()


def test_two_valuations_that_broadly_agree_are_averaged(admin, car, api):
    _two_valuations(car, 21000, 16000, days_between=1)          # the valuation says €22,767 and €17,239
    worth = reports.worth(car)
    assert (worth['source'], worth['retail'], worth['trade']) == ('average', 21900, 16600)
    assert worth['credit'] == 'From the history check of 23 Dec 2026 and the valuation of 24 Dec 2026'
    assert [p['label'] for p in worth['points'] if p['shown']] == ['From a dealer, average']
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert '<p class="cp-num">€21,900</p>' in page and 'The average of Brego and Cartell, who broadly agree' in page
    assert 'From the history check of 23 Dec 2026 and the valuation of 24 Dec 2026' in page
    valuation = CarReport.query.filter_by(kind='valuation').one()
    beside = admin.get(f'/cars/{car.id}/reports/{valuation.id}').get_data(as_text=True)
    assert 'Average of Brego and Cartell' in beside and 'class="cp-figure">€21,900<' in beside         # as the car's page says
    assert 'Average €21,900' in beside and 'Average €16,600' in beside
    assert 'History check of 23 Dec 2026' in beside


def test_two_valuations_far_apart_are_both_shown(admin, car, api):
    _two_valuations(car, 6400, 4600, days_between=1)
    worth = reports.worth(car)
    assert (worth['source'], worth['says']) == ('range', '€6,400 to €22,767')
    assert worth['what'].startswith('Brego and Cartell are too far apart to average, so both are shown.')
    assert '<p class="cp-num">€6,400 to €22,767</p>' in admin.get(f'/cars/{car.id}').get_data(as_text=True)
    valuation = CarReport.query.filter_by(kind='valuation').one()
    assert '€6,400 to €22,767' in admin.get(f'/cars/{car.id}/reports/{valuation.id}').get_data(as_text=True)


def test_valuations_bought_months_apart_are_both_shown(admin, car, api):
    _two_valuations(car, 21000, 16000, days_between=200)        # they agree, but one is old news
    worth = reports.worth(car)
    assert (worth['source'], worth['retail'], worth['says']) == ('range', 22767, '€21,000 to €22,767')     # the newer one's number
    assert 'more than three months apart' in worth['what']


def test_a_newer_history_check_and_an_old_valuation_are_both_shown(admin, car, api):
    _two_valuations(car, 21000, 16000, days_between=-200)
    worth = reports.worth(car)
    assert (worth['source'], worth['retail'], worth['says']) == ('range', 21000, '€21,000 to €22,767')


def test_history_pdf_can_carry_the_past_life_and_the_reports(admin, car, api):
    from io import BytesIO
    from pypdf import PdfReader

    def pdf_text(query=''):
        r = admin.get(f'/cars/{car.id}/history.pdf{query}')
        assert r.status_code == 200 and r.mimetype == 'application/pdf'
        return ' '.join(' '.join(p.extract_text() for p in PdfReader(BytesIO(r.data)).pages).split())

    # Nothing to offer yet, so the dialog doesn't.
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'id="pdf-past"' not in page and 'id="pdf-reports"' not in page

    rd = {'vehicle_identity': {'first_registration_date': '2007-06-29', 'number_owners': 8},
          'cartell_price_guide': {'retail_valuation_good': 6400, 'trade_valuation_good': 4600},
          'nct_details': {'nct_pass_dates_list': [{'test_date': '2012-06-03', 'interval_months': 12}]},
          'previous_listings_list': [{'first_seen_date': '2012-03-03', 'advertised_price': 36900, 'advert_heading': 'Range Rover Vogue'}]}
    summary = {'is_finance_outstanding': False, 'is_written_off': False, 'is_mileage_discrepancy': True}
    _db.session.add(CarReport(car_id=car.id, kind='history_check', status='ready', raw_response=json.dumps(
        {'success': True, 'result': {'report_details': {'report_summary': summary, 'report_details': rd}}})))
    _db.session.add(CarReport(car_id=car.id, kind='valuation', status='ready', raw_response=json.dumps(VALUATION)))
    _db.session.add(CarReport(car_id=car.id, kind='schedule', status='failed', raw_response='{}'))
    _db.session.commit()
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Include its past life' in page and 'Include the 2 reports you have for it' in page     # the failed one isn't counted

    plain = pdf_text()                                  # neither is in unless asked for
    assert 'PAST LIFE' not in plain and 'Finance owed' not in plain and '22,767' not in plain

    with_past = pdf_text('?past=1')
    assert 'PAST LIFE' in with_past and 'Finance owed No' in with_past and "Doesn't add up" in with_past
    assert '03/06/2012 NCT' in with_past and 'Range Rover Vogue' in with_past and '36,900' in with_past
    assert 'From the Cartell history check of' in with_past and '22,767' not in with_past

    with_reports = pdf_text('?reports=1')
    assert 'PAST LIFE' not in with_reports and 'HISTORY CHECK' in with_reports and 'VALUATION' in with_reports
    assert '22,767' in with_reports and '17,239' in with_reports and 'A guide from Brego market data' in with_reports

    both = pdf_text('?past=0&past=1&reports=0&reports=1')             # as the dialog sends them when ticked
    assert 'PAST LIFE' in both and 'VALUATION' in both


def test_history_pdf_past_life_without_a_history_check_uses_the_certificates(admin, car):
    from io import BytesIO
    from pypdf import PdfReader
    from garagesystem.upkeep import history
    assert not history.has_past(car) and history.ready_reports(car) == []
    car.purchase_date = date(2023, 4, 26)
    test = ServiceEvent(car_id=car.id, date=date(2023, 8, 25), event_type='NCT', title='NCT Test', nct_result='Pass')
    _db.session.add(test)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=car.id, date=date(2022, 9, 5), mileage=90448, certificate_event_id=test.id))
    _db.session.commit()
    assert history.has_past(car)
    assert 'Include its past life' in admin.get(f'/cars/{car.id}').get_data(as_text=True)
    r = admin.get(f'/cars/{car.id}/history.pdf?past=1')
    text = ' '.join(' '.join(p.extract_text() for p in PdfReader(BytesIO(r.data)).pages).split())
    assert 'PAST LIFE' in text and '05/09/2022 90,448 km Test certificate' in text and 'From the test certificates on file' in text


def test_build_sheet_is_held_for_a_day_and_then_wiped(admin, car, api):
    answer = json.dumps({'success': True, 'result': {'oem_colour_desc': 'MYTHICAL BLACK', 'options': [{'factory_desc': 'TOW BAR'}]}})
    fresh = CarReport(car_id=car.id, kind='build_sheet', status='ready', raw_response=answer,
                      date_added=datetime.utcnow() - timedelta(hours=2, minutes=30))
    _db.session.add(fresh)
    _db.session.commit()
    assert reports.time_left(fresh) == '21 hours'
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Mythical Black' in page and 'Here for another 21 hours' in page
    assert 'Here for another 21 hours' in admin.get(f'/cars/{car.id}/reports/{fresh.id}').get_data(as_text=True)
    assert 'Yours to read for 24 hours' in admin.get(f'/cars/{car.id}/reports/order/build_sheet').get_data(as_text=True)

    # A day on, the answer is gone before any page is drawn; the order stays on record and it can be bought again.
    fresh.date_added = datetime.utcnow() - timedelta(hours=24, minutes=1)
    valuation = CarReport(car_id=car.id, kind='valuation', status='ready', raw_response=json.dumps(VALUATION),
                          date_added=datetime.utcnow() - timedelta(days=400))
    _db.session.add(valuation)
    _db.session.commit()
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    _db.session.refresh(fresh)
    assert fresh.status == 'expired' and fresh.raw_response is None and fresh.cost_cents == 0
    assert valuation.status == 'ready' and valuation.raw_response                  # other reports are kept
    assert 'Mythical Black' not in page and 'Shown for 24 hours, no longer held' in page
    assert f'/cars/{car.id}/reports/{fresh.id}"' not in page and reports.latest(car, 'build_sheet') is None
    page = admin.get(f'/cars/{car.id}/reports/{fresh.id}').get_data(as_text=True)
    assert 'no longer held' in page and f'/cars/{car.id}/reports/order/build_sheet' in page
    assert reports.time_left(fresh) is None and reports.drop_expired() == 0


def test_terms_bind_users_to_the_suppliers_limits(client):
    page = client.get('/terms').get_data(as_text=True)
    assert 'What you can do with a report' in page and 'yours to read for 24 hours' in page


def test_terms_say_what_is_free_and_what_is_paid_for(client):
    page = client.get('/terms').get_data(as_text=True)
    assert 'free of charge' not in page
    assert 'Keeping your records is free' in page and 'paid for, as set out below' in page


GLOBAL_SHEET = {'success': True, 'result': {'manufacturer_desc': 'NISSAN', 'model_desc': 'JUKE', 'manufactured_date': '2025-01-20',
                                            'options': [{'factory_code': 'K01', 'factory_desc': 'HEATED SEATS'}]}}


def test_a_build_sheet_europe_lacks_is_asked_of_the_wider_service(admin, car, api):
    api['answers'] = [Answer({}, 204), Answer(GLOBAL_SHEET)]
    page = admin.post(f'/cars/{car.id}/reports/order/build_sheet', follow_redirects=True).get_data(as_text=True)
    assert [url.rsplit('/', 2)[-2] for url, _ in api['calls']] == ['oebuildsheeteuropefromvin', 'oebuildsheetfromvin']
    assert api['calls'][1][1] == {'vehicle_identification_number': 'SJNFAAZE1U0000001'}
    report = CarReport.query.one()
    assert (report.status, report.cost_cents) == ('ready', 230) and 'Heated seats' in page     # the dearer one is what was spent
    assert reports.time_left(report) is not None                                              # and it stays a day, like the other
    # Europe has it: the second service is never asked
    api['calls'].clear()
    api['answers'] = [Answer({'success': True, 'result': {'oem_colour_desc': 'Red', 'options': []}})]
    admin.post(f'/cars/{car.id}/reports/order/build_sheet')
    assert len(api['calls']) == 1 and CarReport.query.order_by(CarReport.id.desc()).first().cost_cents == 195


def test_a_build_sheet_neither_service_has_costs_nothing(admin, car, api):
    api['answers'] = [Answer({}, 204), Answer({'success': False, 'error': 'Unsupported manufacturer'}, 400)]
    page = admin.post(f'/cars/{car.id}/reports/order/build_sheet', follow_redirects=True).get_data(as_text=True)
    report = CarReport.query.one()
    assert (report.status, report.cost_cents) == ('failed', 0) and 'nothing on record for this car' in page
    assert len(api['calls']) == 2


def test_a_slow_build_sheet_that_comes_to_nothing_tries_the_wider_service(admin, car, api):
    api['answers'] = [Answer({}, 202)] * 4
    admin.post(f'/cars/{car.id}/reports/order/build_sheet')
    report = CarReport.query.one()
    assert report.status == 'pending'
    api['answers'] = [Answer({}, 204), Answer(GLOBAL_SHEET)]
    admin.get(f'/cars/{car.id}/reports/{report.id}')
    report = CarReport.query.one()
    assert (report.status, report.cost_cents) == ('ready', 230)


def test_a_car_on_a_foreign_plate_is_valued_by_its_vin(admin, car, api):
    api['answers'] = [Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    assert api['calls'][0][0].endswith('/brego/ireland/valuationfromvrm/v2')                  # an Irish plate: asked by plate
    assert api['calls'][0][1] == {'vehicle_registration_mark': '251D561', 'current_kms': 80000}
    car.registration = 'AB12 CDE'
    _db.session.commit()
    api['answers'] = [Answer(VALUATION), Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    assert api['calls'][1][0].endswith('/brego/ireland/valuationfromvin/v2')
    assert api['calls'][1][1] == {'vehicle_identification_number': 'SJNFAAZE1U0000001', 'current_kms': 80000}
    admin.post(f'/cars/{car.id}/reports/order/forecast')
    assert api['calls'][2][0].endswith('/brego/ireland/currentandfuturevaluationsfromvin/v2')
    assert api['calls'][2][1]['vehicle_identification_number'] == 'SJNFAAZE1U0000001' and 'vehicle_registration_mark' not in api['calls'][2][1]
    # With no VIN there is only the plate to ask by
    car.vin = None
    _db.session.commit()
    api['answers'] = [Answer(VALUATION)]
    admin.post(f'/cars/{car.id}/reports/order/valuation')
    assert api['calls'][3][0].endswith('/brego/ireland/valuationfromvrm/v2')
