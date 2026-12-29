"""One garage can never see or change another garage's data.

The route sweep walks every URL the app has, so a new route is covered (or
fails here, if it takes an id this file doesn't know about) without anyone
remembering to add a test for it.
"""
from datetime import date, timedelta

import pytest

from garagesystem import db as _db
from garagesystem.models import (
    Car, CarReport, EventLineItem, FuelLog, MaintenanceSchedule, MileageLog, ServiceEvent,
    Purchase, StockItem, Task, TaskPart, User,
)
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.factories import make_car, make_event

TODAY = date.today()


def _fill_garage(garage_id, registration):
    """One of everything, and the ids of it all."""
    car = make_car(registration=registration, garage_id=garage_id)
    event = make_event(car, TODAY - timedelta(days=30), 'Maintenance', title=f'Secret job {garage_id}')
    stock = StockItem(garage_id=garage_id, name=f'Secret oil {garage_id}', quantity=5, unit='L')
    _db.session.add(stock)
    _db.session.flush()
    line = EventLineItem(event_id=event.id, description='Oil', quantity=1, unit_cost=10, stock_item_id=stock.id)
    schedule = MaintenanceSchedule(car_id=car.id, name='Timing belt', interval_km=100000)
    mileage = MileageLog(car_id=car.id, date=TODAY, mileage=50000)
    fuel = FuelLog(car_id=car.id, date=TODAY, mileage=50000, litres=40, total_cost=70)
    task = Task(garage_id=garage_id, title=f'Secret card {garage_id}', car_id=car.id, status='todo')
    report = CarReport(car_id=car.id, kind='schedule', status='ready', raw_response='{"result": {}}')
    purchase = Purchase(garage_id=garage_id, car_id=car.id, kind='schedule', amount_cents=499, status='created',
                        stripe_session_id=f'cs_test_{garage_id}')
    _db.session.add_all([line, schedule, mileage, fuel, task, report, purchase])
    _db.session.flush()
    part = TaskPart(task_id=task.id, description='Belt', quantity=1)
    _db.session.add(part)
    _db.session.commit()
    return {'car': car.id, 'event': event.id, 'stock': stock.id, 'line': line.id, 'schedule': schedule.id,
            'mileage': mileage.id, 'fuel': fuel.id, 'task': task.id, 'part': part.id, 'report': report.id,
            'purchase': purchase.id}


@pytest.fixture
def other(app):
    """A second garage, with its own user and data."""
    user = create_user_with_garage('other', 'other@example.com', 'x')
    _db.session.commit()
    ids = _fill_garage(user.garage.id, '191C999')
    ids['user'] = user.id
    ids['garage'] = user.garage.id
    from garagesystem.models import GarageInvite
    invite = GarageInvite(garage_id=ids['garage'], email='friend@example.com', token='their-invitation')
    _db.session.add(invite)
    _db.session.commit()
    ids['invite'] = invite.id
    from garagesystem.api import sign_in
    ids['device'] = sign_in(user, 'Their phone')[0].id
    return ids


@pytest.fixture
def mine(app):
    return _fill_garage(1, '201D12345')


def _snapshot():
    """Everything in the database, to prove a request changed nothing."""
    snap = {}
    for table in _db.metadata.sorted_tables:
        snap[table.name] = [tuple(r) for r in _db.session.execute(table.select().order_by(*table.primary_key.columns))]
    _db.session.rollback()
    return snap


# Which row a URL argument names, per route, when "item_id" is ambiguous.
ITEM_ID_KIND = {'shelf.': 'stock', 'upkeep.': 'schedule', 'events.': 'line'}
ARG_KIND = {'car_id': 'car', 'event_id': 'event', 'task_id': 'task', 'part_id': 'part',
            'log_id': 'mileage', 'fuel_id': 'fuel', 'report_id': 'report', 'purchase_id': 'purchase',
            # Sharing: another garage's invitation, a person who isn't in ours, a garage we aren't in
            'invite_id': 'invite', 'user_id': 'user', 'garage_id': 'garage',
            # The app: somebody else's signed-in phone, their shelf, and their whiteboard's jobs
            'device_id': 'device', 'stock_id': 'stock', 'line_id': 'line',
            'job_id': 'task'}


def _kind(rule, arg):
    if arg == 'item_id':
        return next(kind for prefix, kind in ITEM_ID_KIND.items() if rule.endpoint.startswith(prefix))
    return ARG_KIND[arg]   # a KeyError means: teach this test about the new argument


def _rules_with_ids(app):
    for rule in app.url_map.iter_rules():
        args = rule.arguments - {'filename', 'token', 'kind', 'which', 'nowhere', 'tier', 'interval'}
        if rule.endpoint == 'static' or not args:
            continue
        if rule.endpoint in ('main.set_tier', 'main.free_check', 'main.wrong_stock_photo', 'main.right_stock_photo',
                             'main.take_back_gift'):
            continue    # an administrator's, across garages by design: see test_tiers.py, test_photos.py and test_report_gifts.py
        yield rule, sorted(args)


def test_every_route_refuses_another_garages_rows(app, client, mine, other):
    """Each route taking ids is tried with the other garage's ids, and (where
    it takes two) with our own parent and their child. All must 404 and leave
    the database exactly as it was."""
    # The app's routes (/api/v1) go by a phone's key, not the cookie: send both.
    from garagesystem.api import sign_in
    from garagesystem.models import User
    key = sign_in(User.query.filter_by(email='tester@example.com').one(), 'Our phone')[1]
    before = _snapshot()
    tried = 0
    for rule, args in _rules_with_ids(app):
        kinds = {arg: _kind(rule, arg) for arg in args}
        combos = [{arg: other[kind] for arg, kind in kinds.items()}]
        if len(args) > 1:
            # Our own car/event in the URL, their row underneath it.
            parent = 'car_id' if 'car_id' in args else 'event_id'
            combos.append({arg: (mine if arg == parent else other)[kind] for arg, kind in kinds.items()})
        for values in combos:
            url = rule.rule.replace('<kind>', 'schedule')   # which report to order: not an id
            url = url.replace('<which>', 'receipt')         # which of an event's files
            for arg, value in values.items():
                url = url.replace(f'<int:{arg}>', str(value))
            assert '<' not in url, url
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                data = {'status': 'done', 'delta': '1', 'title': 'x', 'description': 'x', 'quantity': '1',
                        'name': 'x', 'date': TODAY.isoformat(), 'mileage': '1', 'litres': '1'}
                r = client.open(url, method=method, data=data if method == 'POST' else None,
                                headers={'Authorization': f'Bearer {key}'})
                assert r.status_code == 404, f'{method} {url} -> {r.status_code}'
                tried += 1
    assert tried > 40          # the sweep really did find the routes
    assert _snapshot() == before


def test_lists_only_show_own_garage(client, mine, other):
    for url in ('/', '/cars', '/board', '/shelf', f'/cars/{mine["car"]}', f'/events/{mine["event"]}',
                f'/board/tasks/{mine["task"]}', f'/cars/{mine["car"]}/events/new'):
        page = client.get(url)
        assert page.status_code == 200, url
        html = page.get_data(as_text=True)
        for secret in ('191C999', '191-C-999', 'Secret job 2', 'Secret oil 2', 'Secret card 2'):
            assert secret not in html, f'{secret} leaked on {url}'
    # ...and our own are there, so the check above isn't passing on empty pages.
    assert 'Secret card 1' in client.get('/board').get_data(as_text=True)
    assert 'Secret oil 1' in client.get('/shelf').get_data(as_text=True)


def test_the_reports_page_only_shows_own_garage(client, mine, other):
    from garagesystem.models import CarReport
    rows = [CarReport(car_id=place['car'], kind='build_sheet', status='expired') for place in (mine, other)]
    _db.session.add_all(rows)
    _db.session.commit()
    page = client.get('/reports').get_data(as_text=True)
    assert '201-D-12345' in page and '191-C-999' not in page
    assert client.application.test_client().get('/reports').status_code == 302          # and nothing to a visitor


def test_forms_cannot_point_at_another_garages_rows(client, mine, other):
    # A card for their car
    client.post('/board/tasks/new', data={'title': 'Sneaky', 'car_id': other['car'], 'status': 'todo',
                                          'priority': 'normal', 'due_mileage_unit': 'km'})
    assert Task.query.filter_by(title='Sneaky', car_id=other['car']).count() == 0
    # Moving our card onto their car
    client.post(f'/board/tasks/{mine["task"]}', data={
        'title': 'Moved', 'car_id': other['car'], 'status': 'todo', 'priority': 'normal',
        'due_mileage_unit': 'km', 'submit': 'Save'})
    assert _db.session.get(Task, mine['task']).car_id == mine['car']
    # A part, and a line item, taken from their shelf
    client.post(f'/board/tasks/{mine["task"]}/parts', data={
        'part-description': 'Oil', 'part-quantity': '1', 'part-stock_item_id': other['stock'], 'part-status': 'needed'})
    assert TaskPart.query.filter_by(stock_item_id=other['stock']).count() == 0
    client.post(f'/events/{mine["event"]}/items/add', data={
        'description': 'Oil', 'item_type': 'Parts', 'quantity': '2', 'unit_cost': '1', 'stock_item_id': other['stock']})
    assert _db.session.get(StockItem, other['stock']).quantity == 5
    assert EventLineItem.query.filter_by(event_id=mine['event'], stock_item_id=other['stock']).count() == 0
    # Logging their card against our car
    client.get(f'/cars/{mine["car"]}/events/new?task={other["task"]}')
    client.post(f'/cars/{mine["car"]}/events/new?task={other["task"]}', data={
        'title': 'Job', 'event_type': 'Maintenance', 'provider_type': 'Self', 'date': TODAY.isoformat(),
        'mileage_at_event_unit': 'km'})
    their_card = _db.session.get(Task, other['task'])
    assert their_card.status == 'todo' and their_card.event_id is None


def test_new_rows_land_in_own_garage(client, other):
    client.post('/shelf/new', data={'name': 'Coolant', 'category': 'Fluids', 'quantity': '1', 'unit': 'L'})
    client.post('/board/tasks/new', data={'title': 'Sweep floor', 'car_id': 0, 'status': 'todo',
                                          'priority': 'normal', 'due_mileage_unit': 'km'})
    assert StockItem.query.filter_by(name='Coolant').one().garage_id == 1
    assert Task.query.filter_by(title='Sweep floor').one().garage_id == 1


def test_same_registration_in_two_garages(app, client, other):
    """A car that was sold on can be tracked by both its owners."""
    with client.session_transaction() as sess:
        sess['new_car_prefill'] = {'registration': '191C999'}
    r = client.post('/cars/new/details', data={
        'registration': '191C999', 'make': 'Ford', 'model': 'Focus',
        'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km'})
    assert r.status_code == 302, r.get_data(as_text=True)[:2000]
    assert sorted(c.garage_id for c in Car.query.filter_by(registration='191C999')) == [1, other['garage']]
    # ...but not twice in the same garage
    with client.session_transaction() as sess:
        sess['new_car_prefill'] = {'registration': '191C999'}
    client.post('/cars/new/details', data={
        'registration': '191C999', 'make': 'Ford', 'model': 'Focus',
        'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km'})
    assert Car.query.filter_by(registration='191C999').count() == 2


def test_reminder_cards_stay_in_their_garage(app, client, other):
    """Viewing our board raises no cards from their cars or shelf."""
    theirs = _db.session.get(Car, other['car'])
    make_event(theirs, TODAY - timedelta(days=350), 'Insurance', expiry_date=TODAY + timedelta(days=5))
    _db.session.get(StockItem, other['stock']).min_quantity = 10
    _db.session.commit()
    html = client.get('/board').get_data(as_text=True)
    assert 'Insurance renewal' not in html and 'Restock' not in html
    assert Task.query.filter(Task.source != 'manual').count() == 0
    # Their own visit raises them, in their garage.
    them = login(app.test_client(), _db.session.get(User, other['user']))
    assert 'Insurance renewal' in them.get('/board').get_data(as_text=True)
    assert {t.garage_id for t in Task.query.filter(Task.source != 'manual')} == {other['garage']}


def test_settings_is_admin_only(app, client, other):
    assert client.get('/settings').status_code == 200          # the test user is the admin
    them = login(app.test_client(), _db.session.get(User, other['user']))
    assert them.get('/settings').status_code == 403
    assert them.post('/settings', data={'vehicle_lookup_provider': 'regcheck'}).status_code == 403
    assert '/settings' not in them.get('/dashboard').get_data(as_text=True)


def test_account_without_a_garage_is_refused(app):
    user = User(first_name='orphan', email='orphan@example.com', password='x')
    _db.session.add(user)
    _db.session.commit()
    c = login(app.test_client(), user)
    for url in ('/dashboard', '/cars', '/board', '/shelf'):
        assert c.get(url).status_code == 403, url
    assert c.get('/').status_code == 200          # the public front page is open to anyone


def test_anonymous_is_sent_to_login(app, mine):
    c = app.test_client()
    for url in ('/dashboard', '/cars', f'/cars/{mine["car"]}', '/board', '/shelf', '/settings'):
        r = c.get(url)
        assert r.status_code == 302 and '/login' in r.headers['Location'], url
