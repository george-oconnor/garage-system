"""What the register told us, laid out to read: the facts in groups, and the
slides that greet a car just added (cars.welcome)."""
import json
from datetime import date, datetime, timedelta

import pytest

from conftest import FreshContextClient
from garagesystem import db as _db
from garagesystem.cars import welcome
from garagesystem.models import Car, CarReport, ServiceEvent
from garagesystem.tenancy import create_user_with_garage

VAN = {
    'manufacturer_desc': 'LAND ROVER', 'model_desc': 'DEFENDER', 'body_type_desc': 'VAN', 'fuel_type_desc': 'DIESEL',
    'first_registration_date': '2015-01-29', 'first_registration_ireland_date': '2018-04-12', 'is_imported': True,
    'country_of_origin': 'UNITED KINGDOM', 'engine_capacity_cc': 2198, 'power_bhp': 122, 'power_kw': 91, 'co2_gkm': 266,
    'number_doors': 3, 'number_seats': 2, 'min_kerbweight_kg': 1865, 'gross_vehicleweight_kg': 2505, 'colour': 'BLACK',
    'drivetrain_desc': '2WD', 'vehicle_tax_type': 'Vehicle taxed as GOODS', 'last_sold_date': '2025-02-04', 'number_owners': 3,
}


@pytest.fixture()
def owner(app):
    user = create_user_with_garage('owner', 'owner@example.com', 'x', verified=True)
    _db.session.commit()
    client = FreshContextClient(app)
    with client.session_transaction() as s:
        s['_user_id'], s['_fresh'] = user.get_id(), True
    return user, client


def add(user, said=VAN, **with_):
    fields = dict(garage_id=user.garage.id, registration='151D1', make='LAND ROVER', model='DEFENDER', variant='90 2.2 TD XS HARD TOP',
                  year=2015, color='Black', fuel_type='Diesel', transmission='Manual', engine_size='2198cc',
                  lookup_data=json.dumps({'result': said}) if said is not None else None)
    car = Car(**{**fields, **with_})
    _db.session.add(car)
    _db.session.commit()
    return car


def test_everything_the_register_said_is_there_in_groups(owner):
    groups = dict(welcome.found(add(owner[0])))
    assert list(groups) == ['Its History', 'The Car', 'Engine', 'On The Road']
    history = dict(groups['Its History'])
    assert history['First registered'] == '29 Jan 2015' and history['Registered in Ireland'] == '12 Apr 2018'
    assert (history['Came from'], history['Owners'], history['Last sold']) == ('United Kingdom', '3', '4 Feb 2025')
    assert dict(groups['The Car'])['Fully loaded'] == '2,505 kg' and dict(groups['Engine'])['Power'] == '122 bhp / 91 kW'
    assert dict(groups['On The Road']) == {'Taxed as': 'Goods vehicle'}
    assert '2WD' not in str(groups)                  # the register has this one wrong


def test_nothing_is_said_of_what_is_not_known(owner):
    assert welcome.found(add(owner[0], None)) == [] and welcome.slides(add(owner[0], None, registration='151D2')) == []
    # A record with next to nothing in it makes no line, slide or number up
    bare = add(owner[0], {'model_desc': 'DEFENDER', 'number_owners': 1}, registration='151D3')
    assert 'None' not in str(welcome.found(bare)) and [s['key'] for s in welcome.slides(bare)] == ['hello', 'next']


def test_the_slides(owner):
    car = add(owner[0])
    hello, numbers, life, after = welcome.slides(car)
    assert hello['title'] == 'Meet Your Defender' and hello['text'] == '2015 · Land Rover · 90 2.2 TD XS HARD TOP'
    assert [(n['value'], n['unit']) for n in numbers['numbers']] == [(122, 'bhp'), (2198, 'cc'), (1865, 'kg'), (266, 'g/km')]
    assert numbers['chips'] == ['Van', 'Diesel', 'Manual', '3 doors', '2 seats', 'Black']
    assert [s['what'] for s in life['steps']] == ['First registered in the United Kingdom', 'Came to Ireland', 'Last sold',
                                                  'Joined your garage'] and life['text'] == '3 owners'
    assert [t['key'] for t in after['todo']] == ['mileage', 'nct', 'tax', 'insurance', 'service']
    # What has been told to us since isn't asked for again
    car.current_mileage = 90000
    _db.session.add(ServiceEvent(car_id=car.id, title='Tax', event_type='Tax', date=date.today()))
    _db.session.commit()
    assert [t['key'] for t in welcome.slides(car)[-1]['todo']] == ['nct', 'insurance', 'service']


def test_a_number_for_a_model_has_its_make_and_an_old_test_date_goes(owner):
    car = add(owner[0], {**VAN, 'nct_due_date': '2023-11-26'}, make='SAAB', model='9-3', variant='1.8T')
    assert welcome.slides(car)[0]['title'] == 'Meet Your Saab 9-3' and welcome.slides(car)[0]['text'] == '2015 · 1.8T'
    assert welcome.slides(car)[-1]['rows'][0] == {'label': 'NCT was due', 'value': '26 Nov 2023'}
    _db.session.add(ServiceEvent(car_id=car.id, title='NCT', event_type='NCT', date=date.today()))
    _db.session.commit()
    assert '26 Nov 2023' not in str(welcome.slides(car)) + str(welcome.found(car))


def test_the_page_greets_a_new_car_and_not_an_old_one(owner):
    user, client = owner
    car = add(user)
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'What We Found' in page and 'id="welcomeModal"' in page and 'data-greet="yes"' in page
    assert f'/cars/{car.id}/events/new?type=Tax' in page
    car.date_added = datetime.utcnow() - timedelta(days=30)
    _db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'What We Found' not in page and 'data-greet="no"' in page and '1,865 kg' in page     # still on Specification
    # One only being looked at isn't greeted as theirs
    looking = add(user, registration='151D4', watching=True)
    assert 'welcomeModal' not in client.get(f'/cars/{looking.id}').get_data(as_text=True)


def test_a_button_for_one_kind_of_event_opens_the_form_on_it(owner):
    user, client = owner
    car = add(user)
    assert '<option selected value="Insurance">' in client.get(f'/cars/{car.id}/events/new?type=Insurance').get_data(as_text=True)
    assert client.get(f'/cars/{car.id}/events/new?type=Nonsense').status_code == 200


def test_the_app_is_sent_the_same(owner, app):
    from garagesystem.api import shapes
    car = add(owner[0])
    with app.test_request_context():
        sent = shapes.car_in_full(car)
        assert sent['found'][0]['group'] == 'Its History' and {'label': 'Owners', 'value': '3'} in sent['found'][0]['facts']
        assert [s['key'] for s in sent['welcome']] == ['hello', 'numbers', 'life', 'next']
        json.dumps(sent)
        car.date_added = datetime.utcnow() - timedelta(days=30)
        assert shapes.car_in_full(car)['welcome'] == [] and shapes.car_in_full(car)['found']


def test_a_failed_report_is_nowhere(owner):
    user, client = owner
    car = add(user)
    row = CarReport(car_id=car.id, kind='schedule', status='failed', error='Nothing on record')
    _db.session.add(row)
    _db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Failed' not in page and 'Could not be fetched' not in page and f'/reports/{row.id}' not in page
    assert client.get(f'/cars/{car.id}/reports/{row.id}').status_code == 302
