"""More cars than the plan covers: the rest are locked, with nothing lost.

Without it a month's membership would buy any number of cars for good."""
from datetime import date, datetime, timedelta

import pytest

from garagesystem import db as _db, tiers
from garagesystem.models import Car, Garage, MaintenanceSchedule, Task, User
from garagesystem.tenancy import _ON_A_LOCKED_CAR, create_user_with_garage
from tests.conftest import login
from tests.factories import make_car
from tests.test_tenancy import _fill_garage

TODAY = date.today()


@pytest.fixture
def ann(app):
    """Ann's plan has ended. Her first car is open and the second, with one of everything, is locked."""
    app.config['TIERS_ENFORCED'] = True
    user = create_user_with_garage('Ann', 'ann@example.com', 'x', verified=True)
    _db.session.commit()
    first = make_car(registration='201D1', garage_id=user.garage.id)
    _db.session.commit()
    ids = _fill_garage(user.garage.id, '191C2')
    return {'user': user.id, 'garage': user.garage.id, 'open': first.id, **ids}


@pytest.fixture
def web(app, ann):
    return login(app.test_client(), _db.session.get(User, ann['user']))


@pytest.fixture
def phone(app, ann):
    from garagesystem.api import sign_in
    _, key = sign_in(_db.session.get(User, ann['user']), 'iPhone')
    client = app.test_client()
    return lambda method, where, **sent: client.open('/api/v1' + where, method=method, json=sent or None,
                                                     headers={'Authorization': f'Bearer {key}'})


def _garage(ann):
    return _db.session.get(Garage, ann['garage'])


def test_the_plan_decides_how_many_stay_open(app, ann):
    garage = _garage(ann)
    assert tiers.locked_ids(garage) == {ann['car']}
    garage.tier = 'few'
    assert not tiers.locked_ids(garage)
    garage.tier = 'free'
    app.config['TIERS_ENFORCED'] = False
    assert not tiers.locked_ids(garage)
    app.config['TIERS_ENFORCED'] = True
    _db.session.get(User, ann['user']).is_admin = True
    assert not tiers.locked_ids(garage)


def test_a_watched_car_is_neither_counted_nor_locked(app, ann):
    make_car(registration='181D3', garage_id=ann['garage'], watching=True)
    _db.session.commit()
    assert tiers.locked_ids(_garage(ann)) == {ann['car']}


# What each part of an address stands for, on the locked car.
PARTS = {'car_id': 'car', 'event_id': 'event', 'task_id': 'task', 'job_id': 'task', 'part_id': 'part', 'item_id': 'line',
         'line_id': 'line', 'log_id': 'mileage', 'fuel_id': 'fuel', 'report_id': 'report', 'kind': None, 'which': None}


def test_every_route_leaves_a_locked_car_alone(app, ann, web, phone):
    """Walks every address with a car, or something of a car's, in it, so a new one is covered too."""
    tried = 0
    for rule in list(app.url_map.iter_rules()):
        about = {a for a in rule.arguments if a in ('car_id', 'event_id', 'task_id', 'job_id', 'part_id')}
        if not about or rule.endpoint in _ON_A_LOCKED_CAR:
            continue
        values = {}
        for a in rule.arguments:
            assert a in PARTS, f'{rule}: say in PARTS what {a} is'
            values[a] = ann[PARTS[a]] if PARTS[a] else 'receipt' if a == 'which' else 'schedule'
        if rule.endpoint.startswith('upkeep.') and 'item_id' in values:
            values['item_id'] = ann['schedule']
        with app.test_request_context():
            where = app.url_map.bind('localhost').build(rule.endpoint, values)
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            tried += 1
            if rule.endpoint.startswith('api.'):
                answer = phone(method, where.removeprefix('/api/v1'), title='x')
                assert (answer.status_code, answer.json['error']['code']) == (403, 'car_locked'), (method, where)
            else:
                answer = web.open(where, method=method)
                assert answer.status_code == 302, (method, where, answer.status_code)
                assert answer.headers['Location'].endswith(f"/cars/{ann['car']}"), (method, where)
    assert tried > 40


def test_the_site_names_what_it_hides(web, ann):
    page = web.get(f"/cars/{ann['car']}").get_data(as_text=True)
    assert 'Locked' in page and 'One Car covers one car, so this one is locked.' in page
    assert '1 event' in page and '1 fill-up' in page and '1 job' in page
    assert 'Secret' not in page and '50,000' not in page and '31,0' not in page
    for where in ('/dashboard', '/cars', '/board', '/attention'):
        page = web.get(where).get_data(as_text=True)
        assert 'Secret job' not in page and 'Secret card' not in page, where


def test_the_app_is_told_what_is_hidden_and_not_what_it_says(phone, ann):
    car = phone('GET', f"/cars/{ann['car']}").json['car']
    assert car['locked'] and car['mileage'] is None and car['due'] == [] and car['events'] == [] and car['vin'] is None
    assert {'name': 'Service History', 'held': '1 event'} in car['hidden']
    assert {'name': 'Details', 'held': None} in car['hidden']
    assert car['instead_of'] == [ann['open']]
    home = phone('GET', '/garage').json
    assert [c['locked'] for c in home['cars']] == [False, True]
    assert not [a for a in home['attention'] if a['car_id'] == ann['car']]
    for where in ('/events', '/board', '/garage'):
        assert 'Secret job' not in phone('GET', where).get_data(as_text=True)
        assert 'Secret card' not in phone('GET', where).get_data(as_text=True)


def test_nothing_is_lost_when_the_plan_comes_back(phone, ann):
    phone('GET', '/board')              # its jobs must not be ticked off for being out of sight
    _garage(ann).tier = 'few'
    _db.session.commit()
    car = phone('GET', f"/cars/{ann['car']}").json['car']
    assert not car['locked'] and car['mileage'] == 50000 and car['events_in_all'] == 1
    assert _db.session.get(Task, ann['task']).status == 'todo'
    assert 'Secret card' in phone('GET', '/board').get_data(as_text=True)


def test_a_reminder_card_waits_while_the_car_is_locked(app, ann):
    from garagesystem.board.utils import sync_auto_tasks
    card = Task(garage_id=ann['garage'], car_id=ann['car'], title='Tax', status='todo', source='tax',
                source_key=f"tax:{ann['car']}|2020-01-01")
    _db.session.add(card)
    _db.session.commit()
    sync_auto_tasks(garage_id=ann['garage'])
    assert card.status == 'todo'


def test_the_download_still_has_every_car(app, ann):
    from garagesystem.account import export_data
    import json
    said = json.dumps(export_data(_db.session.get(User, ann['user'])), default=str)
    assert '191C2' in said and 'Secret job' in said


def test_no_reminders_and_nothing_fetched_for_it(app, ann):
    from garagesystem.reminders import garage_due_items
    from tests.factories import make_event
    for key in ('open', 'car'):
        make_event(_db.session.get(Car, ann[key]), TODAY - timedelta(days=900), 'Service')
        _db.session.add(MaintenanceSchedule(car_id=ann[key], name='Service', interval_months=12, is_service=True))
    _db.session.commit()
    due = {i['car'].id for i in garage_due_items(_garage(ann))}
    assert due == {ann['open']}


def test_choosing_which_is_open_once(app, ann, phone):
    answer = phone('POST', f"/cars/{ann['car']}/open", instead_of=ann['open'])
    assert answer.status_code == 200 and not answer.json['car']['locked'] and answer.json['car']['mileage'] == 50000
    assert tiers.locked_ids(_garage(ann)) == {ann['open']}
    # and never back, however long it is left, or taking turns would get round the plan
    _db.session.get(Car, ann['car']).opened_at = datetime.utcnow() - timedelta(days=400)
    _db.session.commit()
    assert phone('GET', f"/cars/{ann['open']}").json['car']['instead_of'] == []
    back = phone('POST', f"/cars/{ann['open']}/open", instead_of=ann['car'])
    assert (back.status_code, back.json['error']['code']) == (409, 'chosen_already')
    assert tiers.locked_ids(_garage(ann)) == {ann['open']}


@pytest.mark.parametrize('days, again', [(60, True), (3, False)])
def test_a_new_plan_gives_a_new_choice_but_not_straight_away(ann, days, again):
    """Going up a plan and back down in a few days is not a way to swap."""
    garage = _garage(ann)
    assert tiers.swap(_db.session.get(Car, ann['car']), _db.session.get(Car, ann['open']))
    _db.session.get(Car, ann['car']).opened_at = datetime.utcnow() - timedelta(days=days)
    _db.session.commit()
    garage.tier = 'few'
    _db.session.commit()
    garage.tier = 'free'
    _db.session.commit()
    assert bool(tiers.swappable(garage)) == again
    garage.tier = 'free'        # said again, with nothing changed
    assert bool(tiers.swappable(garage)) == again


def test_only_the_owner_is_offered_the_choice(app, ann):
    from garagesystem.models import GarageMember
    friend = create_user_with_garage('Ben', 'ben@example.com', 'x', verified=True)
    _db.session.commit()
    _db.session.add(GarageMember(garage_id=ann['garage'], user_id=friend.id, role='member'))
    friend.current_garage_id = ann['garage']
    _db.session.commit()
    web = login(app.test_client(), friend)
    page = web.get(f"/cars/{ann['car']}").get_data(as_text=True)
    assert 'Lock this one instead' not in page
    web.post(f"/cars/{ann['car']}/open", data={'instead_of': ann['open']})
    assert tiers.locked_ids(_garage(ann)) == {ann['car']}


def test_swapping_leaves_the_other_open_cars_open(app, ann):
    garage = _garage(ann)
    garage.tier = 'few'
    more = [make_car(registration=f'171D{n}', garage_id=garage.id) for n in range(5)]
    _db.session.commit()
    assert tiers.locked_ids(garage) == {more[3].id, more[4].id}
    assert tiers.swap(more[4], _db.session.get(Car, ann['open']))
    assert tiers.locked_ids(garage) == {more[3].id, ann['open']}
    assert not tiers.swap(more[3], _db.session.get(Car, ann['open']))       # that one is locked itself
    assert not tiers.swap(more[3], more[4])                                 # and that one was chosen


def test_swapping_on_the_site(web, ann):
    assert 'Lock this one instead' in web.get(f"/cars/{ann['car']}").get_data(as_text=True)
    web.post(f"/cars/{ann['car']}/open", data={'instead_of': ann['open']})
    assert tiers.locked_ids(_garage(ann)) == {ann['open']}
    assert 'Lock this one instead' not in web.get(f"/cars/{ann['open']}").get_data(as_text=True)


def test_deleting_the_open_car_opens_the_next(phone, ann):
    assert phone('DELETE', f"/cars/{ann['open']}").status_code == 204
    assert not tiers.locked_ids(_garage(ann))


def test_a_locked_car_can_be_deleted(phone, ann):
    assert phone('DELETE', f"/cars/{ann['car']}").status_code == 204
    assert _db.session.get(Car, ann['car']) is None


def test_a_bought_report_stays_open(web, ann):
    assert web.get(f"/cars/{ann['car']}/reports/{ann['report']}").status_code == 200
