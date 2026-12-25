"""What a paid plan fetches for its cars, nightly: the maker's schedule, the
NCT date and a valuation, within a daily limit and a yearly allowance."""
from datetime import date, datetime, timedelta

import pytest

from garagesystem import db as _db, extras, tiers
from garagesystem.models import Car, CarReport, Garage, MaintenanceSchedule, MileageLog, PlanFetch
from tests.test_reports import IDENTITY, SCHEDULE, VALUATION, Answer, api  # noqa: F401

NOW = datetime(2027, 3, 1, 3)


def _car(reg='251-D-561', vin='SJNFAAZE1U0000001', km=80000, added=NOW, **kw):
    car = Car(garage_id=1, registration=reg, make='Nissan', model='Juke', year=2025, vin=vin, date_added=added, **kw)
    _db.session.add(car)
    _db.session.flush()
    _db.session.add(MaintenanceSchedule(car_id=car.id, name='Service', interval_km=15000, interval_months=12, is_service=True))
    if km:
        _db.session.add(MileageLog(car_id=car.id, date=date(2027, 2, 1), mileage=km))
    _db.session.commit()
    return car


@pytest.fixture
def plan(app, api, monkeypatch):
    """Garage 1 on A Few, put there by hand, with fetching switched on, and
    the schedule on sale again: what the job does with one stays tested."""
    from garagesystem.cars import reports
    monkeypatch.setitem(reports.PRICE_CENTS, 'schedule', 499)
    app.config.update(PLAN_EXTRAS_ON=True, PLAN_EXTRAS_DAILY_CAP_EUR=5)
    _db.session.get(Garage, 1).tier = 'few'
    _db.session.commit()
    return api


def _kinds():
    return [(f.kind, f.status, f.cost_cents) for f in PlanFetch.query.order_by(PlanFetch.id)]


def test_no_schedule_is_fetched_while_it_is_off_sale(app, plan, monkeypatch):
    from garagesystem.cars import reports
    monkeypatch.delitem(reports.PRICE_CENTS, 'schedule')
    _car()
    extras.run(NOW)
    assert _kinds() and 'schedule' not in [kind for kind, *_ in _kinds()]


def test_nothing_is_fetched_until_switched_on(app, plan):
    app.config['PLAN_EXTRAS_ON'] = False
    _car()
    assert extras.run(NOW) == {'skipped': 'switched off'}
    assert plan['calls'] == [] and not tiers.built('extras')
    app.config['PLAN_EXTRAS_ON'] = True
    assert tiers.built('extras')


def test_a_free_garage_gets_nothing(plan):
    _db.session.get(Garage, 1).tier = 'free'
    _car()
    assert extras.run(NOW)['fetched'] == 0 and plan['calls'] == []


def test_a_new_car_gets_its_register_record_value_and_schedule(plan):
    car = _car()
    plan['answers'] += [Answer(IDENTITY), Answer(VALUATION), Answer(SCHEDULE)]
    assert extras.run(NOW) == {'fetched': 3, 'failed': 0, 'cents': 18 + 84 + 210, 'stopped': False}
    assert _kinds() == [('refresh', 'ready', 18), ('valuation', 'ready', 84), ('schedule', 'ready', 210)]
    # The schedule was put to work, and the register's NCT date is on the car
    assert {i.name for i in car.schedule_items} >= {'Timing Chain', 'Brake fluid'}
    assert '2029-01-01' in car.lookup_data
    assert all(r.user_id is None for r in CarReport.query.all())
    # The next night there is nothing to do
    assert extras.run(NOW + timedelta(days=1))['fetched'] == 0 and len(plan['calls']) == 3


def test_what_the_car_already_has_counts(plan):
    car = _car(lookup_data='{"result": {"nct_due_date": "2028-01-01"}}', added=NOW - timedelta(days=30))
    _db.session.add_all([
        CarReport(car_id=car.id, kind='valuation', status='ready', raw_response='{}', date_added=NOW - timedelta(days=200)),
        CarReport(car_id=car.id, kind='schedule', status='ready', raw_response='{}', date_added=NOW - timedelta(days=200))])
    _db.session.commit()
    assert extras.due(car, tiers.TIERS['few'], NOW) == []
    # A Few: the register again after six months, the value after a year
    assert extras.due(car, tiers.TIERS['few'], NOW + timedelta(days=160)) == ['refresh']
    assert extras.due(car, tiers.TIERS['few'], NOW + timedelta(days=170)) == ['refresh', 'valuation']
    # Too Many: every three months, and twice a year
    assert extras.due(car, tiers.TIERS['many'], NOW + timedelta(days=65)) == ['refresh', 'valuation']


def test_no_vin_no_schedule_and_no_mileage_no_valuation(plan):
    _car(vin=None, km=None)
    plan['answers'] += [Answer(IDENTITY)]
    assert extras.run(NOW)['fetched'] == 1 and _kinds() == [('refresh', 'ready', 18)]


def test_a_car_only_being_looked_at_gets_nothing(plan):
    _car(watching=True)
    assert extras.run(NOW)['fetched'] == 0 and plan['calls'] == []


def test_stops_at_the_daily_limit(app, plan):
    app.config['PLAN_EXTRAS_DAILY_CAP_EUR'] = 2.50
    _car()
    plan['answers'] += [Answer(IDENTITY), Answer(VALUATION), Answer(SCHEDULE)]
    assert extras.run(NOW) == {'fetched': 2, 'failed': 0, 'cents': 102, 'stopped': True}
    # The schedule comes the next day
    assert extras.run(NOW + timedelta(days=1)) == {'fetched': 1, 'failed': 0, 'cents': 210, 'stopped': False}


def test_a_failure_is_not_tried_again_for_three_months(plan):
    car = _car(km=None, lookup_data='{"result": {}}')
    plan['answers'] += [Answer({'success': False, 'result': {'error': 'No schedule for this VIN'}}, 404)]
    assert extras.run(NOW) == {'fetched': 0, 'failed': 1, 'cents': 0, 'stopped': False}
    assert _kinds() == [('schedule', 'failed', 0)]
    assert extras.run(NOW + timedelta(days=60))['failed'] == 0 and len(plan['calls']) == 1
    assert extras.due(car, tiers.TIERS['few'], NOW + timedelta(days=91)) == ['schedule']


def test_swapping_cars_does_not_earn_more_than_the_plan_covers(plan):
    # A Few covers five schedules a year: five already had, for cars since deleted
    for n in range(5):
        _db.session.add(PlanFetch(garage_id=1, registration=f'OLD{n}', kind='schedule', status='ready', cost_cents=210,
                                  date_added=NOW - timedelta(days=40)))
    _db.session.commit()
    car = _car(km=None, lookup_data='{"result": {}}')
    assert extras.due(car, tiers.TIERS['few'], NOW) == ['schedule']
    assert extras.run(NOW)['fetched'] == 0 and plan['calls'] == []
    # A car deleted and added again isn't fetched twice either
    _db.session.add(PlanFetch(garage_id=1, registration='252-D-1', kind='refresh', status='ready', cost_cents=18,
                              date_added=NOW - timedelta(days=10)))
    again = _car(reg='252-D-1', vin=None, km=None)
    assert extras.due(again, tiers.TIERS['few'], NOW) == []


def test_a_monthly_membership_gets_one_schedule_a_month(app, plan):
    app.config['STRIPE_SECRET_KEY'] = 'sk_live_x'
    garage = _db.session.get(Garage, 1)
    garage.stripe_subscription_id, garage.sub_status, garage.stripe_live, garage.sub_interval = 'sub_1', 'active', True, 'month'
    for n in (1, 2):
        _car(reg=f'25{n}-D-1', vin=f'SJNFAAZE1U000000{n}', km=None, lookup_data='{"result": {}}')
    plan['answers'] += [Answer(SCHEDULE), Answer(SCHEDULE)]
    assert extras.run(NOW, dry=True)['fetched'] == 1
    assert extras.run(NOW)['fetched'] == 1
    assert extras.run(NOW + timedelta(days=20))['fetched'] == 0
    assert extras.run(NOW + timedelta(days=31))['fetched'] == 1
    # Paid by the year, they all come at once
    garage.sub_interval = 'year'
    PlanFetch.query.delete()
    for car in Car.query.all():
        CarReport.query.filter_by(car_id=car.id).delete()
    _db.session.commit()
    assert extras.run(NOW, dry=True)['fetched'] == 2
    assert extras.allowance(tiers.TIERS['many']) == {'schedule': 10, 'refresh': 40, 'valuation': 20}


def test_a_test_membership_gets_nothing_and_a_live_one_does(app, plan):
    garage = _db.session.get(Garage, 1)
    garage.stripe_subscription_id, garage.sub_status, garage.stripe_live = 'sub_1', 'active', False
    _db.session.commit()
    assert extras.covers(garage) is None
    app.config['STRIPE_SECRET_KEY'] = 'sk_live_x'
    garage.stripe_live = True
    assert extras.covers(garage).key == 'few'
    garage.sub_status = 'canceled'
    assert extras.covers(garage) is None


def test_admin_page_has_the_switch_and_pricing_drops_soon(app, plan, client, user):
    user.is_admin = True
    _db.session.commit()
    page = client.get('/settings').get_data(as_text=True)
    assert 'name="plan_extras_on"' in page and 'name="plan_extras_daily_cap"' in page
    _car()
    assert '3 due now, about €3.12. 0 fetched in 30 days' in client.get('/settings').get_data(as_text=True)
    assert plan['calls'] == []
    pricing = client.get('/pricing').get_data(as_text=True)
    assert 'NCT date re-checked twice a year</span>' in pricing.replace('\n', '') or 'NCT date re-checked twice a year<' in pricing
    assert 'tmc-tier-tag">Soon' not in pricing
    app.config['PLAN_EXTRAS_ON'] = False
    assert client.get('/pricing').get_data(as_text=True).count('tmc-tier-tag">Soon') == 4
