from datetime import date

from garagesystem.cars.utils import (
    project_due, schedule_item_status, schedule_item_events, renewal_status, compute_fuel_stats,
    compute_car_insights,
)
from garagesystem.models import MaintenanceSchedule, FuelLog
from tests.factories import make_car, log_mileage, make_event

TODAY = date(2026, 11, 15)


def test_project_due_takes_whichever_comes_first():
    # 10,000 km/yr, done 6 months ago at 50,000 km. Every 12 months or 5,000 km:
    # the distance limit comes first, about now.
    due = project_due(date(2026, 5, 15), 50000, 12, 5000,
                      TODAY, 55000, 10000, TODAY)
    assert due['due_mileage'] == 55000
    assert due['km_left'] == 0
    assert due['overdue'] is True
    assert due['due_date'] == TODAY


def test_project_due_says_which_limit_comes_first():
    def first(months, km, annual):
        return project_due(TODAY, 50000, months, km, TODAY, 50000, annual, TODAY)['first']
    assert first(12, 5000, 10000) == 'distance'      # six months of driving
    assert first(12, 5000, 4000) == 'date'           # fifteen months of driving
    assert first(12, 5000, None) == 'date'           # no telling how much it is driven
    assert first(None, 5000, None) == 'distance'
    assert first(12, None, 10000) == 'date'
    assert first(None, None, 10000) is None


def test_project_due_soon_window():
    due = project_due(date(2025, 12, 1), None, 12, None, None, None, None, TODAY)
    assert due['due_date'] == date(2026, 12, 1)
    assert due['days_left'] == 16
    assert due['due_soon'] and not due['overdue']


def test_schedule_item_uses_latest_linked_event(db):
    car = make_car()
    log_mileage(car, date(2024, 1, 1), 40000)
    log_mileage(car, TODAY, 60000)
    item = MaintenanceSchedule(car_id=car.id, name='Brake fluid', interval_months=24,
                               last_done_date=date(2022, 1, 1))
    db.session.add(item)
    old = make_event(car, date(2023, 6, 1), 'Maintenance')
    new = make_event(car, date(2025, 6, 1), 'Maintenance')
    future = make_event(car, date(2027, 1, 1), 'Maintenance')  # booked, not done yet
    item.events.extend([old, new, future])
    db.session.flush()

    st = schedule_item_status(item, car, annual_mileage=10000, today=TODAY)
    assert st['basis_event'] is new
    assert st['due_date'] == date(2027, 6, 1)
    assert st['status'] == 'ok'


def test_schedule_item_without_history_is_unknown(db):
    car = make_car()
    item = MaintenanceSchedule(car_id=car.id, name='Coolant', interval_km=100000)
    db.session.add(item)
    db.session.flush()
    assert schedule_item_status(item, car, today=TODAY)['status'] == 'unknown'


def test_renewal_status_uses_latest_expiry(db):
    car = make_car()
    make_event(car, date(2025, 11, 1), 'Tax', expiry_date=date(2026, 10, 31))
    make_event(car, date(2026, 11, 1), 'Tax', expiry_date=date(2026, 12, 1))
    r = renewal_status(car, 'Tax', TODAY)
    assert r['expiry_date'] == date(2026, 12, 1)
    assert r['due_soon'] and not r['expired']
    assert renewal_status(car, 'Insurance', TODAY) is None


def _fill(car, when, km, litres, cost, full=True):
    return FuelLog(car_id=car.id, date=when, mileage=km, litres=litres, total_cost=cost, full_tank=full)


def test_fuel_economy_full_to_full_with_partial(db):
    car = make_car()
    logs = [
        _fill(car, date(2026, 1, 1), 10000, 40, 70),            # baseline full tank
        _fill(car, date(2026, 1, 10), 10300, 10, 18, full=False),  # partial
        _fill(car, date(2026, 1, 20), 10800, 30, 54),           # full: 40 L over 800 km
        _fill(car, date(2026, 2, 1), 11300, 35, 63),            # full: 35 L over 500 km
    ]
    for i, f in enumerate(logs, start=1):
        f.id = i
    stats = compute_fuel_stats(logs)
    assert stats['per_log'] == {3: 5.0, 4: 7.0}
    assert stats['avg_l_per_100km'] == round(75 / 1300 * 100, 2)
    assert stats['cost_per_km'] == round((18 + 54 + 63) / 1300, 3)
    assert stats['last_l_per_100km'] == 7.0
    assert stats['total_spend'] == 205


def test_fuel_fill_without_odometer_breaks_chain(db):
    car = make_car()
    logs = [
        _fill(car, date(2026, 1, 1), 10000, 40, 70),
        _fill(car, date(2026, 1, 10), None, 20, 36),
        _fill(car, date(2026, 1, 20), 10800, 30, 54),
    ]
    for i, f in enumerate(logs, start=1):
        f.id = i
    stats = compute_fuel_stats(logs)
    assert stats['avg_l_per_100km'] is None
    assert stats['per_log'] == {}


def test_insights_running_cost_adds_fuel(db):
    car = make_car(purchase_mileage=10000)
    log_mileage(car, date(2026, 1, 1), 10000)
    log_mileage(car, date(2026, 2, 1), 11000)
    make_event(car, date(2026, 1, 15), 'Repair', total_cost_override=100, provider_type='ThirdParty')
    for f in (_fill(car, date(2026, 1, 1), 10000, 40, 70), _fill(car, date(2026, 2, 1), 11000, 50, 90)):
        db.session.add(f)
    db.session.flush()
    ins = compute_car_insights(car, TODAY)
    assert ins['cost_per_km'] == 0.1
    assert ins['fuel_cost_per_km'] == 0.09
    assert ins['total_cost_per_km'] == 0.19


# ── Service item: the service interval lives on the schedule ─────────────

def _service_item(db, car, km=15000, months=12, **kw):
    item = MaintenanceSchedule(car_id=car.id, name='Service', interval_km=km, interval_months=months,
                               is_service=True, **kw)
    db.session.add(item)
    db.session.flush()
    return item


def test_next_service_comes_from_service_item(db):
    car = make_car()
    log_mileage(car, date(2025, 11, 15), 50000)
    log_mileage(car, TODAY, 60000)
    _service_item(db, car, km=15000, months=12)
    make_event(car, date(2026, 3, 1), 'Service', mileage=54000)

    ns = compute_car_insights(car, TODAY)['next_service']
    assert ns['basis_date'] == date(2026, 3, 1)
    assert ns['due_mileage'] == 69000           # 54,000 + 15,000
    assert ns['due_date'] == date(2027, 3, 1)   # 12 months, before the mileage limit

    # Changing the item's interval changes Next Service Due
    car.service_item.interval_km = 8000
    assert compute_car_insights(car, TODAY)['next_service']['due_mileage'] == 62000


def test_service_item_counts_ticked_and_last_done(db):
    car = make_car()
    item = _service_item(db, car, last_done_date=date(2025, 6, 1))
    # No events yet: the item's own "last done" date is the basis
    assert compute_car_insights(car, TODAY)['next_service']['basis_date'] == date(2025, 6, 1)

    # A Repair event ticked as covering the service counts too
    repair = make_event(car, date(2026, 2, 1), 'Repair')
    repair.schedule_items.append(item)
    db.session.flush()
    assert compute_car_insights(car, TODAY)['next_service']['basis_date'] == date(2026, 2, 1)
    assert [e.id for e in schedule_item_events(item, car)] == [repair.id]


def test_no_service_item_means_no_estimate(db):
    car = make_car()
    make_event(car, date(2026, 3, 1), 'Service')
    assert compute_car_insights(car, TODAY)['next_service'] is None


def test_a_test_with_no_result_is_not_a_pass(db):
    # The May pass has its due date typed in. A test logged for today with no
    # result must not replace it with a guess: it asks for the result instead.
    car = make_car(year=2007)
    make_event(car, date(2026, 5, 19), 'NCT', nct_result='Pass', nct_next_due=date(2026, 11, 20))
    waiting = make_event(car, TODAY, 'NCT')
    db.session.flush()
    nct = compute_car_insights(car, TODAY)['nct']
    assert (nct['due_date'], nct['basis_date'], nct.get('manual')) == (date(2026, 11, 20), date(2026, 5, 19), True)
    assert nct['awaiting_result'] == {'date': TODAY, 'event_id': waiting.id}
    # Once the result is in, it is the latest test and nothing is asked for
    waiting.nct_result, waiting.nct_next_due = 'Pass', date(2027, 11, 20)
    nct = compute_car_insights(car, TODAY)['nct']
    assert nct['due_date'] == date(2027, 11, 20) and 'awaiting_result' not in nct


def test_a_test_with_no_result_before_the_latest_one_is_not_asked_about(db):
    # As when an earlier test was logged from the readings on a certificate
    car = make_car(year=2007)
    make_event(car, date(2025, 5, 2), 'NCT')
    make_event(car, date(2026, 5, 19), 'NCT', nct_result='Pass')
    db.session.flush()
    nct = compute_car_insights(car, TODAY)['nct']
    assert nct['basis_date'] == date(2026, 5, 19) and 'awaiting_result' not in nct
    # ...and on its own, with nothing else known, it is still asked about
    lone = make_car(registration='07D2', year=None)
    make_event(lone, date(2026, 5, 19), 'NCT')
    db.session.flush()
    nct = compute_car_insights(lone, TODAY)['nct']
    assert nct['status'] == 'awaiting_result' and nct['due_date'] is None and nct['awaiting_result']['date'] == date(2026, 5, 19)


def test_a_commercial_test_is_yearly_whatever_the_age(db):
    van = make_car(year=2020, lookup_data='{"success": true, "result": {"vehicle_tax_type": "Vehicle taxed as GOODS"}}')
    car = make_car(registration='201D2', year=2020)
    for each in (van, car):
        make_event(each, date(2026, 5, 19), 'NCT', nct_result='Pass')
    db.session.flush()
    theirs, ours = compute_car_insights(van, TODAY)['nct'], compute_car_insights(car, TODAY)['nct']
    assert (theirs['due_date'], theirs['commercial']) == (date(2027, 5, 19), True)
    assert (ours['due_date'], ours['commercial']) == (date(2028, 5, 19), False)       # a private car under ten: two years
    # A test called a CVRT is a commercial one even where the register says nothing
    named = make_car(registration='201D3', year=2020)
    make_event(named, date(2026, 5, 19), 'NCT', title='CVRT Test', nct_result='Pass')
    db.session.flush()
    assert compute_car_insights(named, TODAY)['nct']['due_date'] == date(2027, 5, 19)
    # With no test on record, a van is first tested at a year old, a car at four
    new_van = make_car(registration='261D1', year=2026, lookup_data=van.lookup_data)
    new_car = make_car(registration='261D2', year=2026)
    assert compute_car_insights(new_van, TODAY)['nct']['due_date'] == date(2027, 7, 1)
    assert compute_car_insights(new_car, TODAY)['nct']['due_date'] == date(2030, 7, 1)
