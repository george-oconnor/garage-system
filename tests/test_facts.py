"""What the registration lookup said about a car beyond the form: the NCT due
date drives the reminder, and the rest shows on the car page."""
import json
from datetime import date

from garagesystem import db as _db
from garagesystem.cars.facts import car_facts
from garagesystem.cars.utils import compute_car_insights
from garagesystem.models import Car, ServiceEvent

TODAY = date(2026, 12, 23)
RESULT = {
    'manufacturer_desc': 'NISSAN', 'model_desc': 'JUKE', 'fuel_type_desc': 'PETROL/ELECTRIC',
    'first_registration_date': '2019-03-04', 'first_registration_ireland_date': '2021-06-10', 'is_imported': True,
    'nct_due_date': '2027-03-04', 'number_owners': 3, 'power_bhp': 143, 'co2_gkm': 109, 'number_seats': 5,
    'number_doors': 4, 'number_gears': 6, 'drivetrain_desc': 'FWD', 'body_type_desc': 'MPV',
    'vehicle_tax_type': 'PRIVATE vehicle taxed on CO2 (NEDC)', 'engine_capacity_cc': 1598,
}


def make_car(lookup, year=2019, reg='191-D-1'):
    car = Car(garage_id=1, registration=reg, make='Nissan', model='Juke', year=year,
              lookup_data=json.dumps({'success': True, 'result': lookup}) if isinstance(lookup, dict) else lookup)
    _db.session.add(car)
    _db.session.commit()
    return car


def test_facts_are_read_from_a_one_auto_lookup(app):
    facts = car_facts(make_car(RESULT))
    assert facts['nct_due_date'] == date(2027, 3, 4) and facts['first_registered'] == date(2019, 3, 4)
    assert facts['first_registered_ireland'] == date(2021, 6, 10) and facts['imported'] is True
    assert (facts['owners'], facts['power_bhp'], facts['co2_gkm'], facts['seats']) == (3, 143, 109, 5)


def test_missing_and_meaningless_values_are_left_out(app):
    facts = car_facts(make_car({**RESULT, 'co2_gkm': 0, 'number_owners': 0, 'nct_due_date': '', 'is_imported': False,
                                'first_registration_ireland_date': '2019-03-04', 'power_bhp': None}))
    for key in ('co2_gkm', 'owners', 'nct_due_date', 'first_registered_ireland', 'power_bhp'):
        assert key not in facts, key
    assert facts['imported'] is False
    # An electric car really does emit nothing
    assert car_facts(make_car({**RESULT, 'co2_gkm': 0, 'fuel_type_desc': 'ELECTRIC'}, reg='191-D-2'))['co2_gkm'] == 0


def test_other_lookups_have_no_facts(app):
    for i, stored in enumerate((None, '', '<Vehicle><vehicleJson>{}</vehicleJson></Vehicle>', '{not json', '[1]',
                                '{"result": "nope"}')):
        assert car_facts(make_car(stored, reg=f'191-D-9{i}')) == {}


def test_nct_date_comes_from_the_lookup_until_a_test_is_logged(app):
    car = make_car(RESULT)
    nct = compute_car_insights(car, TODAY)['nct']
    assert nct['due_date'] == date(2027, 3, 4) and nct['from_lookup'] and not nct['overdue']

    # A 2019 car with no lookup: nothing is known, so nothing is claimed
    assert compute_car_insights(make_car(None, reg='191-D-3'), TODAY)['nct']['status'] == 'unknown'
    from garagesystem.api import shapes
    from garagesystem.board.utils import sync_auto_tasks, task_urgency
    from garagesystem.cars.status import status_tiles
    from garagesystem.models import Task
    van = make_car({**RESULT, 'nct_due_date': None, 'vehicle_tax_type': 'Vehicle taxed as GOODS'}, reg='151-D-5')
    row = next(d for d in shapes.car(van, TODAY)['due'] if d['kind'] == 'nct')
    assert (row['stage'], row['due_date'], row['title']) == ('later', None, 'Commercial test: none on record')
    assert 'overdue' not in row['notes']
    tile = next(t for t in status_tiles(van, compute_car_insights(van, TODAY), car_facts(van), '/log')
                if t['label'] == 'Commercial test')
    assert (tile['big'], tile['tone']) == ('Not known', 'none') and 'overdue' not in tile['sub'].lower()
    # A card put up as overdue before this is calmed, and no new one goes up
    _db.session.add(Task(garage_id=van.garage_id, car_id=van.id, title='Commercial test: none on record', status='todo',
                         priority='high', source='nct', source_key=f'nct:{van.id}|unknown'))
    _db.session.commit()
    sync_auto_tasks(garage_id=van.garage_id)
    cards = Task.query.filter(Task.source_key.like('nct:%|unknown')).all()
    assert [c.car_id for c in cards] == [van.id] and task_urgency(cards[0], TODAY) is None
    # A lookup date in the past is overdue
    late = make_car({**RESULT, 'nct_due_date': '2026-03-04'}, reg='191-D-4')
    assert compute_car_insights(late, TODAY)['nct']['overdue']

    # Once a test is logged here, that is what counts
    _db.session.add(ServiceEvent(car_id=car.id, title='NCT', event_type='NCT', date=date(2026, 12, 1),
                                 nct_result='Pass'))
    _db.session.commit()
    nct = compute_car_insights(car, TODAY)['nct']
    assert not nct.get('from_lookup') and nct['basis_date'] == date(2026, 12, 1)


def test_lookup_nct_date_raises_a_reminder_and_shows_on_the_car_page(client, app):
    from garagesystem.board.utils import car_due_specs
    car = make_car({**RESULT, 'nct_due_date': '2027-01-10'})
    specs = [s for s in car_due_specs(car, TODAY) if s['source'] == 'nct']
    assert len(specs) == 1 and specs[0]['due_date'] == date(2027, 1, 10) and specs[0]['due_soon']
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'from the register' in page and '10 Jan 2027' in page
    assert 'From the register' in page and 'First registered' in page and '4 Mar 2019' in page and 'registered in Ireland 10 Jun 2021' in page
    assert '143 bhp' in page and '109 g/km' in page and '>Owners<' in page
