"""The whiteboard in the app's data interface (garagesystem/api)."""
from datetime import date, timedelta

import pytest

from garagesystem import db
from garagesystem.api import sign_in
from garagesystem.models import EventLineItem, MaintenanceSchedule, ServiceEvent, StockItem, Task, TaskPart
from garagesystem.tenancy import create_user_with_garage
from tests.factories import make_car, make_event

TODAY = date.today()


@pytest.fixture
def phone(app, user):
    _, key = sign_in(user, 'iPhone')
    return app.test_client(), {'Authorization': f'Bearer {key}'}


def _add(client, key, **job):
    r = client.post('/api/v1/board/jobs', headers=key, json=job)
    assert r.status_code == 201, r.json
    return r.json['job']


def test_the_board_adds_its_reminders_and_puts_the_most_pressing_first(phone):
    client, key = phone
    car = make_car(year=TODAY.year)
    make_event(car, TODAY - timedelta(days=340), 'Tax', expiry_date=TODAY + timedelta(days=10))
    db.session.commit()
    later = _add(client, key, title=' Buy axle stands ')
    late = _add(client, key, title='Fix the wiper', car_id=car.id, priority='high', notes='Rear one',
                due_date=(TODAY - timedelta(days=1)).isoformat(), due_mileage=100, unit='miles')
    assert later['title'] == 'Buy axle stands' and later['car_id'] is None and later['urgency'] is None
    assert late['due_mileage'] == 161 and late['urgency'] == 'overdue' and late['reminder'] is None

    board = client.get('/api/v1/board', headers=key).json
    assert [j['title'] for j in board['jobs']] == ['Fix the wiper', 'Motor tax renewal', 'Buy axle stands']
    tax = board['jobs'][1]
    assert (tax['reminder'], tax['urgency'], tax['log_as']) == ('tax', 'soon', 'Tax') and board['done'] == []


def test_ticking_reopening_rubbing_off_and_wiping(phone):
    client, key = phone
    job = _add(client, key, title='Sweep the floor')
    at = f"/api/v1/board/jobs/{job['id']}"
    done = client.post(at + '/done', headers=key).json['job']
    assert done['status'] == 'done' and done['done']
    board = client.get('/api/v1/board', headers=key).json
    assert board['jobs'] == [] and [j['id'] for j in board['done']] == [job['id']]
    again = client.post(at + '/reopen', headers=key).json['job']
    assert again['status'] == 'todo' and again['done'] is None
    client.put(at, headers=key, json={'title': 'Sweep', 'status': 'doing'})
    assert client.post(at + '/reopen', headers=key).json['job']['status'] == 'doing'       # it was never ticked off
    client.post(at + '/done', headers=key)
    assert client.post('/api/v1/board/wipe', headers=key).json == {'wiped': 1}
    assert client.get('/api/v1/board', headers=key).json == {'jobs': [], 'done': []}

    # A reminder rubbed off keeps its row, so it doesn't come straight back.
    db.session.add(StockItem(garage_id=1, name='Oil', quantity=0, min_quantity=1, unit='L'))
    db.session.commit()
    [reminder] = client.get('/api/v1/board', headers=key).json['jobs']
    assert client.delete(f"/api/v1/board/jobs/{reminder['id']}", headers=key).status_code == 204
    assert client.get('/api/v1/board', headers=key).json['jobs'] == []
    assert client.delete(at, headers=key).status_code == 204 and Task.query.count() == 1


def test_changing_a_job_replaces_it_and_checks_what_is_sent(phone):
    client, key = phone
    job = _add(client, key, title='Wash', notes='Twice', priority='low', due_date=TODAY.isoformat())
    at = f"/api/v1/board/jobs/{job['id']}"
    for bad in ({}, {'title': 'x', 'status': 'archived'}, {'title': 'x', 'priority': 'urgent'},
                {'title': 'x', 'due_date': 'soon'}, {'title': 'x', 'due_mileage': -1}):
        r = client.put(at, headers=key, json=bad)
        assert r.status_code == 400 and r.json['error']['field'], bad
    assert client.put(at, headers=key, json={'title': 'x', 'car_id': 999}).status_code == 404
    assert Task.query.one().title == 'Wash'
    changed = client.put(at, headers=key, json={'title': 'Wash it'}).json['job']
    assert (changed['notes'], changed['due_date'], changed['priority'], changed['status']) == (None, None, 'normal', 'todo')


def test_a_jobs_parts_move_it(phone):
    client, key = phone
    db.session.add(StockItem(garage_id=1, name='Oil filter', part_number='HU7', quantity=1, unit_cost=9.8, unit='pcs'))
    db.session.commit()
    job = _add(client, key, title='Service')
    at = f"/api/v1/board/jobs/{job['id']}/parts"
    r = client.post(at, headers=key, json={'description': 'Belt', 'unit_cost': 20, 'shipping': 5, 'quantity': 2,
                                           'status': 'ordered'})
    assert r.status_code == 201 and r.json['job']['status'] == 'parts' and r.json['said']
    [belt] = r.json['job']['parts']
    assert belt['total'] == 45 and belt['shelf'] is None
    r = client.post(at, headers=key, json={'shelf_id': StockItem.query.one().id, 'quantity': 3})
    shelf = r.json['job']['parts'][1]
    assert (shelf['description'], shelf['part_number'], shelf['unit_cost'], shelf['status']) == ('Oil filter', 'HU7', 9.8, 'arrived')
    assert 'Only 1 pcs' in r.json['said'][0] and StockItem.query.one().quantity == 1
    r = client.put(f"/api/v1/board/parts/{belt['id']}", headers=key,
                   json={'description': 'Aux belt', 'quantity': 1, 'status': 'arrived'})
    assert r.json['job']['status'] == 'todo' and r.json['job']['parts'][0]['unit_cost'] is None and r.json['said']
    assert client.post(at, headers=key, json={}).json['error']['field'] == 'description'
    assert client.post(at, headers=key, json={'description': 'x', 'status': 'lost'}).status_code == 400
    r = client.delete(f"/api/v1/board/parts/{belt['id']}", headers=key)
    assert len(r.json['job']['parts']) == 1 and TaskPart.query.count() == 1


def test_logging_a_job_finishes_it_and_takes_its_parts(phone):
    client, key = phone
    car, other = make_car(), make_car('12D1')
    line = MaintenanceSchedule(car_id=car.id, name='Brake fluid', interval_months=24)
    stock = StockItem(garage_id=1, name='Oil filter', quantity=2, unit_cost=9.8, unit='pcs')
    db.session.add_all([line, stock])
    db.session.commit()
    job = _add(client, key, title='Service', car_id=car.id)
    at = f"/api/v1/board/jobs/{job['id']}"
    client.post(at + '/parts', headers=key, json={'shelf_id': stock.id})
    client.post(at + '/parts', headers=key, json={'description': 'Belt', 'unit_cost': 20})
    event = {'title': 'Service', 'type': 'Service', 'job': job['id']}
    assert client.post(f'/api/v1/cars/{other.id}/events', headers=key, json=event).json['error']['field'] == 'job'
    assert client.post(f'/api/v1/cars/{car.id}/events', headers=key, json=dict(event, job='x')).status_code == 400
    assert ServiceEvent.query.count() == 0
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, json=event)
    assert r.status_code == 201 and r.json['said'] == [] and r.json['event']['cards'] == ['Service']
    assert [i['description'] for i in r.json['event']['lines']] == ['Oil filter', 'Belt'] and r.json['event']['cost'] == 29.8
    assert stock.quantity == 1 and EventLineItem.query.count() == 2
    [done] = client.get('/api/v1/board', headers=key).json['done']
    assert done['event_id'] == r.json['event']['id']
    assert client.post(f'/api/v1/cars/{car.id}/events', headers=key, json=event).status_code == 400     # not twice

    # More than the shelf has: logged all the same, and it says so.
    short = _add(client, key, title='Again', car_id=car.id)
    client.post(f"/api/v1/board/jobs/{short['id']}/parts", headers=key, json={'shelf_id': stock.id, 'quantity': 5})
    r = client.post(f'/api/v1/cars/{car.id}/events', headers=key, json={'title': 'Again', 'job': short['id']})
    assert 'Oil filter' in r.json['said'][0] and stock.quantity == 1


def test_another_garages_board_is_not_there(phone):
    client, key = phone
    other = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.flush()
    theirs = Task(garage_id=other.garage.id, title='Secret', parts=[TaskPart(description='Bolt')])
    db.session.add(theirs)
    db.session.commit()
    job, part = f'/api/v1/board/jobs/{theirs.id}', f'/api/v1/board/parts/{theirs.parts[0].id}'
    assert client.get('/api/v1/board', headers=key).json == {'jobs': [], 'done': []}
    for method, path in (('put', job), ('delete', job), ('post', job + '/done'), ('post', job + '/reopen'),
                         ('post', job + '/parts'), ('put', part), ('delete', part)):
        r = getattr(client, method)(path, headers=key, json={'title': 'Mine', 'description': 'Mine', 'quantity': 1})
        assert r.status_code == 404, (method, path)
    client.post('/api/v1/board/wipe', headers=key)
    assert Task.query.one().title == 'Secret' and Task.query.one().status == 'todo'
