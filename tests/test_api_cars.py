"""The app's interface, for what its own screens now do in place of the
site's pages: adding and changing a car, changing and removing an event, and
reading a report the car holds (garagesystem/api)."""
import json
from datetime import date, datetime, timedelta

from garagesystem import db
from garagesystem.api import sign_in
from garagesystem.models import Car, CarReport, MaintenanceSchedule, MileageLog, ServiceEvent
from garagesystem.tenancy import create_user_with_garage
from tests.factories import log_mileage, make_car, make_event
from tests.test_api import phone  # noqa: F401
from tests.test_reports import HISTORY, IDENTITY, SCHEDULE, VALUATION
from tests.test_visitor_lookup import provider  # noqa: F401

NEW = {'registration': '201-D-12345', 'make': 'Skoda', 'model': 'Octavia', 'variant': '1.6 TDI Ambition', 'year': 2020,
       'colour': 'Grey', 'fuel_type': 'Diesel', 'transmission': 'Manual', 'engine_size': '1.6',
       'vin': 'tmbag7ne0l0000001', 'mileage': 56000, 'unit': 'miles', 'bought': '2024-05-01', 'paid': 18500,
       'bought_mileage': 40000, 'notes': 'One owner before me.'}


# ── Cars ────────────────────────────────────────────────────

def test_a_new_car_starts_from_what_the_register_says(phone, provider):
    client, key = phone
    r = client.post('/api/v1/cars/lookup', headers=key, json={'registration': '201-d-12345'})
    assert r.status_code == 200 and provider == ['201D12345']
    assert r.json['found'] is True and r.json['said'] is None
    assert r.json['car'] == {'registration': '201-D-12345', 'make': 'Skoda', 'model': 'Octavia',
                             'variant': '1.6 TDI AMBITION', 'year': 2020, 'colour': 'Grey', 'fuel_type': 'Diesel',
                             'engine_size': '1.6', 'transmission': 'Manual', 'vin': 'TMBAG7NE0L0000001'}
    # One the register doesn't know is filled in by hand: the year is still read from the plate.
    r = client.post('/api/v1/cars/lookup', headers=key, json={'registration': '00-D-1'})
    assert r.status_code == 200 and r.json['found'] is False and r.json['said'] and r.json['car']['make'] is None
    assert r.json['car']['registration'] == '00-D-1' and r.json['car']['year'] == 2000
    assert client.post('/api/v1/cars/lookup', headers=key, json={}).status_code == 400
    assert client.get('/api/v1/garage', headers=key).json['can'] == ['account', 'board', 'cars', 'events', 'lines', 'order-watch', 'orders', 'papers', 'people', 'plan', 'plan-free', 'reports',
                                                                          'watching']
    assert client.post('/api/v1/cars/lookup', json={'registration': '201D12345'}).status_code == 401


def test_adding_a_car(phone, provider):
    client, key = phone
    client.post('/api/v1/cars/lookup', headers=key, json={'registration': '201-D-12345'})
    r = client.post('/api/v1/cars', headers=key, json=NEW)
    assert r.status_code == 201, r.json
    sent = r.json['car']
    assert sent['registration'] == '201-D-12345' and sent['make'] == 'Skoda' and sent['vin'] == 'TMBAG7NE0L0000001'
    assert sent['bought'] == '2024-05-01' and sent['paid'] == 18500 and sent['bought_mileage'] == 64374
    assert sent['mileage'] == 90123 and sent['notes'] == 'One owner before me.'
    assert [s['name'] for s in sent['schedule']] == ['Service'] and sent['schedule'][0]['is_service']
    car = Car.query.one()
    assert car.garage_id == 1 and car.fuel_type == 'Diesel' and car.current_mileage == 90123
    assert json.loads(car.lookup_data)['result']['manufacturer_desc'] == 'SKODA'      # what the register said is kept
    assert MileageLog.query.filter_by(car_id=car.id, is_purchase_mileage=True).one().mileage == 64374
    today = MileageLog.query.filter_by(car_id=car.id, is_purchase_mileage=False).one()     # what it reads today counts too
    assert today.mileage == 90123 and today.date == date.today()
    assert [m['from'] for m in sent['mileage_log']] == ['reading', 'purchase']
    # The same plate twice, and what a car can't do without.
    r = client.post('/api/v1/cars', headers=key, json=NEW)
    assert r.status_code == 409 and r.json['error'] == {'code': 'taken', 'field': 'registration',
                                                        'message': 'You already have a car with this registration.'}
    for bad, field in (({'make': ''}, 'make'), ({'model': None}, 'model'), ({'registration': ' '}, 'registration'),
                       ({'year': 'new'}, 'year'), ({'fuel_type': 'Coal'}, 'fuel_type'), ({'bought': 'last May'}, 'bought')):
        r = client.post('/api/v1/cars', headers=key, json={**NEW, 'registration': '12-D-1', **bad})
        assert r.status_code == 400 and r.json['error']['field'] == field, bad
    assert Car.query.count() == 1
    # Only what's needed: a plate, a make and a model.
    r = client.post('/api/v1/cars', headers=key, json={'registration': '12-d-1', 'make': 'Ford', 'model': 'Focus'})
    assert r.status_code == 201 and r.json['car']['registration'] == '12-D-1' and r.json['car']['mileage'] is None


def test_a_plan_with_no_room_says_so(provider, app):
    mary = create_user_with_garage('mary', 'mary@example.com', 'x', verified=True)     # the test account is an admin's
    db.session.flush()
    make_car('191D1', garage_id=mary.garage.id)
    db.session.commit()
    client, key = app.test_client(), {'Authorization': f"Bearer {sign_in(mary, 'iPhone')[1]}"}
    app.config['TIERS_ENFORCED'] = True
    for path, body in (('/api/v1/cars/lookup', {'registration': '201D12345'}), ('/api/v1/cars', NEW)):
        r = client.post(path, headers=key, json=body)
        assert r.status_code == 403 and r.json['error']['code'] == 'plan', path
        assert r.json['error']['message'] == 'One Car covers one car. A Few is the next step up.'
    assert provider == [] and Car.query.count() == 1
    app.config['TIERS_ENFORCED'] = False
    assert client.post('/api/v1/cars', headers=key, json=NEW).status_code == 201


def test_changing_a_car_and_deleting_it(phone):
    client, key = phone
    car = make_car(current_mileage=91000, fuel_type='Petrol', image_url='https://example.org/a.jpg')
    make_car('191D2')
    make_event(car, date(2026, 3, 1), 'Service', mileage=91000)
    log_mileage(car, date(2026, 3, 1), 91000)
    db.session.commit()
    changed = {'registration': '201-D-12345', 'make': 'Skoda', 'model': 'Octavia', 'colour': 'Blue', 'year': 2020,
               'fuel_type': 'Diesel', 'bought': '2025-01-10', 'bought_mileage': 70000, 'notes': 'Resprayed.'}
    r = client.put(f'/api/v1/cars/{car.id}', headers=key, json=changed)
    assert r.status_code == 200, r.json
    sent = r.json['car']
    assert sent['colour'] == 'Blue' and sent['fuel_type'] == 'Diesel' and sent['notes'] == 'Resprayed.'
    assert sent['mileage'] == 91000 and sent['bought_mileage'] == 70000 and sent['events_in_all'] == 1
    assert car.current_mileage == 91000                         # not sent, so kept
    assert car.registration == '201-D-12345' and car.image_url == 'https://example.org/a.jpg'
    # Another car's plate, and somebody else's car.
    r = client.put(f'/api/v1/cars/{car.id}', headers=key, json=dict(changed, registration='191d2'))
    assert r.status_code == 409 and r.json['error']['field'] == 'registration'
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = make_car('191G1', garage_id=other.garage.id)
    db.session.commit()
    assert client.put(f'/api/v1/cars/{theirs.id}', headers=key, json=changed).status_code == 404
    assert client.delete(f'/api/v1/cars/{theirs.id}', headers=key).status_code == 404

    mine = car.id
    assert client.delete(f'/api/v1/cars/{mine}', headers=key).status_code == 204
    assert Car.query.filter_by(garage_id=1).count() == 1 and ServiceEvent.query.count() == 0
    assert MileageLog.query.count() == 0 and db.session.get(Car, theirs.id) is not None
    assert client.get(f'/api/v1/cars/{mine}', headers=key).status_code == 404


# ── Events ──────────────────────────────────────────────────

def test_changing_an_event(phone):
    client, key = phone
    car = make_car()
    db.session.add(MaintenanceSchedule(car_id=car.id, name='Brake fluid', interval_months=24))
    db.session.commit()
    line = MaintenanceSchedule.query.one()
    made = client.post(f'/api/v1/cars/{car.id}/events', headers=key, json={
        'title': 'Brakes', 'type': 'Repair', 'date': '2026-03-01', 'mileage': 90000, 'cost': 120}).json['event']
    assert made['schedule'] == [] and made['next_due'] is None
    r = client.put(f"/api/v1/events/{made['id']}", headers=key, json={
        'title': 'Brake fluid and pads', 'type': 'Maintenance', 'date': '2026-03-02', 'mileage': 90200, 'cost': 180.5,
        'done_by': 'garage', 'garage_name': 'Main Street Motors', 'notes': 'Fronts only.', 'schedule': [line.id]})
    assert r.status_code == 200, r.json
    sent = r.json['event']
    assert sent == dict(made, title='Brake fluid and pads', type='Maintenance', date='2026-03-02', mileage=90200,
                        cost=180.5, done_by='garage', garage_name='Main Street Motors', notes='Fronts only.',
                        schedule=[line.id], covers=['Brake fluid'])
    assert r.json['car']['mileage'] == 90200
    reading = MileageLog.query.one()                            # the event's reading follows it
    assert reading.mileage == 90200 and reading.date == date(2026, 3, 2) and reading.source_event_id == made['id']

    # It becomes a test that passed, then goes back to a plain job.
    due = (date.today() + timedelta(days=300)).isoformat()
    r = client.put(f"/api/v1/events/{made['id']}", headers=key, json={
        'title': 'NCT', 'type': 'NCT', 'date': '2026-03-02', 'result': 'Pass', 'next_due': due})
    assert r.status_code == 200 and r.json['event']['result'] == 'Pass' and r.json['event']['next_due'] == due
    assert r.json['event']['done_by'] == 'garage' and r.json['event']['schedule'] == []     # none sent, so none kept
    assert MileageLog.query.count() == 0                        # no mileage sent, so no reading
    r = client.put(f"/api/v1/events/{made['id']}", headers=key, json={'title': 'Wipers', 'type': 'Maintenance'})
    assert r.json['event']['result'] is None and r.json['event']['next_due'] is None and r.json['event']['done_by'] == 'me'
    assert r.json['event']['date'] == '2026-03-02'              # a date left out is kept

    for bad in ({'type': 'Repair'}, {'title': 'x', 'type': 'Party'}, {'title': 'x', 'cost': 'dear'},
                {'title': 'x', 'type': 'NCT', 'result': 'Maybe'}, {'title': 'x', 'date': '2999-01-01'}):
        assert client.put(f"/api/v1/events/{made['id']}", headers=key, json=bad).status_code == 400, bad
    assert db.session.get(ServiceEvent, made['id']).title == 'Wipers'


def test_removing_an_event_and_nobody_elses(phone):
    client, key = phone
    car = make_car()
    db.session.commit()
    made = client.post(f'/api/v1/cars/{car.id}/events', headers=key, json={
        'title': 'Service', 'type': 'Service', 'mileage': 90000}).json['event']
    assert MileageLog.query.count() == 1
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = make_event(make_car('191G1', garage_id=other.garage.id), date(2026, 1, 1))
    db.session.commit()
    assert client.put(f'/api/v1/events/{theirs.id}', headers=key, json={'title': 'Mine now'}).status_code == 404
    assert client.delete(f'/api/v1/events/{theirs.id}', headers=key).status_code == 404
    assert client.delete(f"/api/v1/events/{made['id']}", headers=key).status_code == 204
    assert ServiceEvent.query.count() == 1 and MileageLog.query.count() == 0
    assert client.delete(f"/api/v1/events/{made['id']}", headers=key).status_code == 404
    assert client.get(f'/api/v1/cars/{car.id}', headers=key).json['car']['events'] == []


# ── Reports ─────────────────────────────────────────────────

def _report(car, kind, answer=None, status='ready', **more):
    row = CarReport(car_id=car.id, kind=kind, status=status, raw_response=json.dumps(answer or {}), **more)
    db.session.add(row)
    db.session.commit()
    return row


def _read(phone, car, row):
    client, key = phone
    r = client.get(f'/api/v1/cars/{car.id}/reports/{row.id}', headers=key)
    assert r.status_code == 200, r.json
    return r.json['report']


def _blocks(doc, kind=None):
    return [b for b in doc['blocks'] if kind in (None, b['kind'])]


def test_a_valuation_laid_out_for_the_app(phone):
    car = make_car()
    row = _report(car, 'valuation', VALUATION, mileage=80000, date_added=datetime(2026, 12, 1, 9))
    doc = _read(phone, car, row)
    assert {k: doc[k] for k in ('id', 'car_id', 'key', 'name', 'date', 'mileage', 'status', 'notice', 'action')} == {
        'id': row.id, 'car_id': car.id, 'key': 'valuation', 'name': 'Valuation', 'date': '2026-12-01',
        'mileage': 80000, 'status': 'ready', 'notice': None, 'action': None}
    assert doc['lead'] is None and doc['footnote'] == '* A guide based on market data from Brego, not an offer or guaranteed valuation.'
    today, = _blocks(doc, 'tiles')
    assert today['title'] == 'Today' and _blocks(doc, 'compare') == []             # one provider: nothing to compare
    assert today['rows'] == [{'title': 'To buy from a dealer', 'value': '€22,767*'},
                             {'title': 'As a trade-in', 'value': '€17,239*'}]
    brego, = _blocks(doc, 'rows')
    assert brego['title'] == 'Brego' and brego['note'] == '1 Dec 2026 · 80,000 km'
    assert [(r['group'], r['title'], r['value']) for r in brego['rows']] == [
        ('From a dealer', 'Low', '€21,595'), ('From a dealer', 'Typical', '€22,767'), ('From a dealer', 'High', '€23,814'),
        ('Trade-in', 'Low', '€16,351'), ('Trade-in', 'Typical', '€17,239'), ('Trade-in', 'High', '€18,032')]

    # With a History Check to hand, the two providers are set side by side.
    _report(car, 'history_check', {'success': True, 'result': {'report_details': {'report_summary': {}, 'report_details': {
        'cartell_price_guide': {'retail_valuation_good': 21000, 'trade_valuation_good': 16000}}}}},
        mileage=81000, date_added=datetime(2026, 12, 2, 9))
    doc = _read(phone, car, row)
    assert [(b['kind'], b['title']) for b in doc['blocks']] == [
        ('tiles', 'Average of Brego and Cartell'), ('compare', None), ('rows', 'Brego'), ('rows', 'Cartell')]
    assert [r['value'] for r in _blocks(doc, 'tiles')[0]['rows']] == ['€21,900*', '€16,600*'] and 'from Brego and Cartell,' in doc['footnote']
    dealer, trade = _blocks(doc, 'compare')[0]['sets']
    assert dealer['title'] == 'To buy from a dealer' and trade['title'] == 'As a trade-in'
    assert [(p['title'], p['value']) for p in dealer['points']] == [('Brego', '€22,767'), ('Cartell', '€21,000')]
    assert dealer['average']['value'] == '€21,900' and dealer['points'][0]['at'] == 86 and trade['points'][1]['at'] == 14
    assert dealer['points'][1]['at'] < dealer['average']['at'] < 86
    assert _blocks(doc, 'rows')[1]['note'] == '2 Dec 2026 · 81,000 km'

    ahead = _report(car, 'forecast', {'success': True, 'result': {'valuations': [
        VALUATION['result'], {**VALUATION['result'], 'retail_average_valuation': 20000, 'current_mileage': 95000}]}},
        date_added=datetime(2026, 12, 3, 9))
    doc = _read(phone, car, ahead)
    assert [b['title'] for b in _blocks(doc, 'rows')] == ['Brego', 'In a Year', 'Cartell']
    assert _blocks(doc, 'text')[0]['note'] == 'Expected to lose about €2,767 over the year.'

    empty = _read(phone, car, _report(car, 'valuation', {'success': True, 'result': {}}))
    assert empty['notice'] == {'text': 'The provider had no valuation for this car.'} and empty['blocks'] == []


def test_a_schedule_and_a_dealer_history_can_be_added_to_the_car(phone):
    client, key = phone
    car = make_car()
    db.session.add(MaintenanceSchedule(car_id=car.id, name='Service', interval_km=15000, interval_months=12, is_service=True))
    schedule = _report(car, 'schedule', SCHEDULE)
    doc = _read(phone, car, schedule)
    assert doc['action']['label'] == "Add to This Car's Schedule" and doc['action']['about']
    rows = _blocks(doc, 'rows')[0]['rows']
    assert rows[0] == {'title': 'every 30000 km or 12 months', 'pill': 'Service', 'detail': 'Oil and filter',
                       'value': '1 h labour',
                       'lists': [{'title': 'Jobs and checks (1)', 'items': ['Renew: Engine oil']},
                                 {'title': 'Parts', 'items': ["Oil Filter (maker's number 074 115 562)"]}]}
    assert [r['title'] for r in rows] == ['every 30000 km or 12 months', 'every 60000 km or 24 months',
                                          'every 300000 km', 'every 24 months']
    assert 'pill' not in rows[2]
    r = client.post(f'/api/v1/cars/{car.id}/reports/{schedule.id}/use', headers=key)
    assert r.status_code == 200 and r.json['said'].startswith('2 items added to the schedule')
    assert {'Timing Chain', 'Brake fluid'} <= {s['name'] for s in r.json['car']['schedule']}

    visits = _report(car, 'dealer_history', HISTORY)
    doc = _read(phone, car, visits)
    assert doc['action']['label'] == "Add These to the Car's Events"
    rows = _blocks(doc, 'rows')[0]['rows']
    assert rows[0] == {'when': '1 Jun 2023', 'title': 'ABC Motors', 'value': '8,000 km'}
    assert rows[1] == {'when': '11 Jun 2024', 'title': 'ABC Motors',
                       'detail': '1 The Street, Upperville · Oil and filter change', 'value': '16,093 km'}
    r = client.post(f'/api/v1/cars/{car.id}/reports/{visits.id}/use', headers=key)
    assert r.status_code == 200 and r.json['said'] == '2 dealer services added to the events.'
    assert r.json['car']['events_in_all'] == 2
    assert client.post(f'/api/v1/cars/{car.id}/reports/{visits.id}/use', headers=key).json['said'].startswith('Nothing to add')

    # Nothing to add from a valuation, and an empty answer is said plainly.
    value = _report(car, 'valuation', VALUATION)
    assert client.post(f'/api/v1/cars/{car.id}/reports/{value.id}/use', headers=key).status_code == 404
    empty = _read(phone, car, _report(car, 'dealer_history', {'success': True, 'result': {'service_events': []}}))
    assert empty['action'] is None and 'no dealer services on record' in empty['notice']['text']


def test_the_register_and_a_build_sheet(phone):
    car = make_car()
    doc = _read(phone, car, _report(car, 'refresh', IDENTITY, date_added=datetime(2026, 12, 1, 9)))
    assert doc['lead'].startswith('Everything the vehicle register holds for this registration, as of 1 Dec 2026.')
    facts = {b['title']: {r['title']: r['value'] for r in b['rows']} for b in _blocks(doc, 'facts')}
    assert facts['The car'] == {'Make': 'Nissan', 'Model': 'Juke', 'Colour': 'Red'}
    assert facts['Identity numbers'] == {'VIN': 'SJNFAAZE1U0000001'}
    assert facts['Registration and ownership'] == {'Owners': '1'}

    built = _read(phone, car, _report(car, 'build_sheet', {'success': True, 'result': {
        'manufactured_date': '2007-04-17', 'oem_colour_desc': 'ZERMATT SILVER (798) (798)', 'oem_engine_desc': '3.6L V8',
        'options': [{'factory_desc': 'WITH TOOL KIT', 'factory_code': '026A'},
                    {'factory_desc': 'PARK HEATING', 'additional_desc': 'with remote'}]}}))
    assert built['lead'].startswith('How the car left the factory.')
    sheet, = _blocks(built, 'facts')
    assert sheet['title'] == 'As Built at the Factory' and sheet['note'].startswith('Here for another ')
    assert sheet['rows'] == [{'title': 'Built', 'value': '17 Apr 2007'}, {'title': 'Paint', 'value': 'Zermatt Silver (798)'},
                             {'title': 'Engine', 'value': '3.6L V8'}]
    options, = _blocks(built, 'rows')
    assert options['note'] == '2 listed, as the manufacturer wrote them'
    assert options['rows'] == [{'title': 'With tool kit', 'value': '026A'}, {'title': 'Park heating: with remote'}]


def test_a_history_check_laid_out_for_the_app(phone):
    car = make_car(current_mileage=90000)
    long_ago = (date.today() - timedelta(days=400)).isoformat()
    details = {
        'car_history_check_report_id': 'IET-12A34B', 'car_history_check_report_public_url': 'https://www.cartell.ie/x',
        'report_summary': {'is_finance_outstanding': True, 'is_written_off': False, 'is_mileage_discrepancy': False},
        'report_details': {
            'vehicle_identity': {'number_owners': 2, 'first_registration_date': '2020-01-15'},
            'vehicle_status': {'roadworthiness_test_status': 'EXPIRED', 'is_taxed': True},
            'finance_data': {'finance_company': 'Acme Finance'},
            'nct_details': {'nct_due_date': long_ago, 'nct_pass_dates_list': [{'test_date': '2024-02-01'}]},
            'tax_details': {'tax_expiry_date': '2027-01-31', 'annual_tax_euro': 280, 'vehicle_taxation_class': 'PRIVATE'},
            'tax_dates_list': [{'tax_expiry_date': '2027-01-31', 'tax_recorded_date': '2026-01-20'},
                               {'tax_expiry_date': '2025-01-31'}],
            'mileage': {'mileage_data_qty': 1, 'mileage_data_items': [
                {'date_of_mileage_observation': '2024-01-01', 'mileage_observed': 50000, 'mileage_unit': 'km',
                 'source_of_mileage_observation': 'NCT'}]}}}
    row = _report(car, 'history_check', {'success': True, 'result': {'report_details': details}}, mileage=90000)
    doc = _read(phone, car, row)
    assert doc['link'] == {'label': "Open It on Cartell's Site", 'url': 'https://www.cartell.ie/x'}
    assert doc['footnote'] == 'Cartell report IET-12A34B'
    headline = _blocks(doc, 'tiles')[0]['rows']
    assert headline[0] == {'title': 'Finance owed', 'value': 'Yes', 'tone': 'bad'}
    assert headline[1] == {'title': 'Written off', 'value': 'Never', 'tone': 'good'}
    assert headline[2] == {'title': 'Mileage', 'value': 'Consistent', 'tone': 'good', 'detail': '1 readings'}
    assert headline[3] == {'title': 'Tests passed', 'value': '1', 'detail': 'since 2020'}
    titled = {b['title']: b for b in doc['blocks'] if b['title']}
    # The fact cards sit under the headline figures, before the chart and the long lists.
    order = [b['title'] for b in doc['blocks'] if b['kind'] not in ('tiles', 'notes')]
    assert order[:5] == ['Identity and Owners', 'Finance and Write-Off', 'Tests and Tax', 'Its Life in One Picture', 'Who Has Had It']
    assert order.index('Timeline') < order.index('Mileage Readings') and len(order) == len(set(order))
    assert titled['Test History']['rows'] == [{'title': 'NCT', 'detail': 'Passed 1 Feb 2024'}]
    assert [s for s in titled['Test History']['strip'] if s.get('tone')] == [{'label': "'24", 'tone': 'good'}]
    assert titled['Tax History']['rows'][0] == {'title': 'Taxed to 31 Jan 2027', 'detail': 'Recorded 20 Jan 2026',
                                                'value': '24 months after the last', 'pill': 'Gap', 'tone': 'warn'}
    assert titled['Finance and Write-Off']['rows'] == [{'title': 'Finance company', 'value': 'Acme Finance'}]
    tests = {r['title']: r for r in titled['Tests and Tax']['rows']}
    assert tests['Test ran out']['tone'] == 'bad' and tests['Test ran out']['value'].endswith(' · NCT')
    assert tests['Annual tax']['value'] == '€280' and tests['Taxed']['value'] == 'Yes' and tests['Tax class']['value'] == 'Private'
    assert titled['Mileage Readings']['rows'] == [{'title': '50,000 km', 'detail': 'Nct', 'value': '1 Jan 2024'}]
    chart, = _blocks(doc, 'chart')
    assert {'date': '2024-01-01', 'km': 50000} in [{k: p[k] for k in ('date', 'km')} for p in chart['line']]
    assert titled['Timeline']['open'] is False and titled['Timeline']['rows'][0]['group']
    tables = _blocks(doc, 'table')
    assert tables and all(t['open'] is False and t['tables'] for t in tables)
    assert titled['Everything in the Report']['kind'] == 'text'

    # A check with almost nothing in it still reads.
    bare = _read(phone, car, _report(car, 'history_check', {'success': True, 'result': {'report_details': {
        'report_summary': {}, 'report_details': {}}}}))
    assert bare['status'] == 'ready' and bare['link'] is None
    assert [b['title'] for b in bare['blocks'] if b['kind'] == 'tiles' or b['title'] == 'Mileage Readings']


def test_a_report_with_nothing_to_show_and_nobody_elses(phone):
    client, key = phone
    car = make_car()
    waiting = _read(phone, car, _report(car, 'valuation', status='pending'))
    assert waiting['status'] == 'pending' and waiting['blocks'] == [] and 'still preparing' in waiting['notice']['text']
    failed = _read(phone, car, _report(car, 'schedule', status='failed', error='Vehicle not covered'))
    assert failed['notice']['tone'] == 'bad' and failed['notice']['text'].startswith("Sorry, we couldn't get your Manufacturer's")
    assert 'not covered' not in failed['notice']['text']                         # the supplier's wording stays with us
    gone = _read(phone, car, _report(car, 'build_sheet', status='expired'))
    assert gone['notice'] == {'text': 'This report was yours to read for 24 hours and is no longer held.'}
    old = _report(car, 'no_longer_a_kind')
    assert client.get(f'/api/v1/cars/{car.id}/reports/{old.id}', headers=key).status_code == 404
    assert client.get(f'/api/v1/cars/{car.id}/reports/999', headers=key).status_code == 404

    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = make_car('191G1', garage_id=other.garage.id)
    row = _report(theirs, 'valuation', VALUATION)
    assert client.get(f'/api/v1/cars/{theirs.id}/reports/{row.id}', headers=key).status_code == 404
    assert client.get(f'/api/v1/cars/{car.id}/reports/{row.id}', headers=key).status_code == 404    # not under my car either
    assert client.get(f'/api/v1/cars/{theirs.id}/reports/{row.id}').status_code == 401
