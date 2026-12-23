"""The Schedule tab: grouped items with how far along they are, the year
ahead, and the two quick ways to record work."""
from datetime import date, timedelta

from garagesystem.cars import plan
from garagesystem.cars.utils import add_months, schedule_item_status
from garagesystem.models import MaintenanceSchedule
from tests.factories import make_car, log_mileage

TODAY = date(2026, 12, 23)


def _car(db, today=TODAY):
    """A car halfway to its next service, with one item overdue, one that
    only goes by distance and one from the maker that was never recorded."""
    car = make_car()
    log_mileage(car, today - timedelta(days=365), 90000)
    log_mileage(car, today, 100000)
    db.session.add_all([
        MaintenanceSchedule(car_id=car.id, name='Service', interval_km=10000, interval_months=12, is_service=True,
                            last_done_date=add_months(today, -6), last_done_mileage=95000),
        MaintenanceSchedule(car_id=car.id, name='Brake fluid', interval_months=24, last_done_date=add_months(today, -26)),
        MaintenanceSchedule(car_id=car.id, name='Timing belt', interval_km=100000,
                            last_done_date=add_months(today, -80), last_done_mileage=20000),
        MaintenanceSchedule(car_id=car.id, name='Air Filter', interval_km=60000, interval_months=24,
                            notes="From the manufacturer's schedule: every 60000 km or 24 months"),
    ])
    db.session.commit()
    return car


def _view(car, **more):
    rows = [(i, schedule_item_status(i, car, 10000, TODAY)) for i in car.schedule_items]
    return plan.schedule_view(car, {'nct': {'due_date': date(2027, 3, 1), 'overdue': False}, **more}, rows, today=TODAY)


def test_words_for_intervals_and_time():
    assert plan.every(10000, 12) == '10,000 km or 12 months'
    assert plan.every(None, 60) == '5 years' and plan.every(100000, None) == '100,000 km'
    assert plan.when(150) == 'in 5 months' and plan.when(-21) == '3 weeks overdue' and plan.when(0) == 'today'
    assert plan.distance(9900) == '9,900 km to go' and plan.distance(-1200) == '1,200 km over'


def test_items_are_grouped_with_how_far_along(db):
    view = _view(_car(db))
    groups = {g['key']: [r['item'].name for r in g['rows']] for g in view['groups']}
    assert groups == {'attention': ['Brake fluid'], 'ok': ['Service', 'Timing belt'], 'unknown': ['Air Filter']}
    assert view['counts'] == {'overdue': 1, 'soon': 0, 'ok': 2, 'unknown': 1}
    rows = {r['item'].name: r for r in view['rows']}
    # Halfway through both the year and the 10,000 km.
    assert rows['Service']['pct'] == 50 and rows['Service']['tone'] == 'ok'
    assert rows['Service']['due'] == '23 Jun 2027 or 105,000 km'
    assert rows['Service']['sub'] == 'in 6 months · 5,000 km to go'
    assert rows['Service']['last'] == '23 Jun 2026 at 95,000 km'
    assert rows['Brake fluid']['pct'] == 100 and rows['Brake fluid']['sub'] == '2 months overdue'
    # A distance-only item gets its date from how much the car is driven.
    assert rows['Timing belt']['about'] and rows['Timing belt']['due'] == 'At 120,000 km'
    assert rows['Timing belt']['sub'].startswith('20,000 km to go · about ')
    # The maker's note only repeats the interval, so it becomes a tag.
    assert rows['Air Filter']['maker'] and rows['Air Filter']['note'] == '' and rows['Air Filter']['pct'] is None
    assert view['maker_items'] == 1
    assert view['last_service'] == {'date': date(2026, 6, 23), 'mileage': 95000}


def test_the_year_ahead_includes_the_test_and_renewals(db):
    car = _car(db)
    view = _view(car, insurance={'expiry_date': TODAY + timedelta(days=10), 'expired': False})
    assert [t['name'] for t in view['late']] == ['Brake fluid']
    assert [(t['name'], t['tone']) for t in view['ahead']] == [
        ('Insurance renewal', 'soon'), ('NCT', 'ok'), ('Service', 'ok')]
    assert [t['name'] for t in view['later']] == ['Timing belt']
    assert len(view['months']) == 12 and view['months'][0]['label'] == 'Dec'
    assert [t['name'] for t in view['months'][3]['things']] == ['NCT']
    # Each month carries what its hover card lists: a dot, the name, the day and how far off.
    assert view['months'][3]['name'] == 'March 2027'
    assert view['months'][3]['tips'] == [{'colour': '#1f8a55', 'name': 'NCT', 'detail': '1 Mar · in 2 months'}]
    assert view['months'][1]['tips'] == [{'colour': '#d97706', 'name': 'Insurance renewal', 'detail': '2 Jan · in 10 days'}]
    # A history check's tax date stands in only while no tax event is on file.
    rows = [(i, schedule_item_status(i, car, 10000, TODAY)) for i in car.schedule_items]
    filled = plan.schedule_view(car, {}, rows, check_tax=date(2027, 2, 28), today=TODAY)
    assert [t['name'] for t in filled['ahead']] == ['Motor tax runs out', 'Service']


def test_schedule_tab_and_its_quick_actions(client, db):
    car = _car(db, date.today())
    items = {i.name: i for i in car.schedule_items}
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    for text in ('Needs attention', 'On track', 'Not tracked yet', 'The year ahead', 'Regular service',
                 "Maker's interval", 'Same as the last service', f'schedule={items["Service"].id}'):
        assert text in page, text
    assert 'From the manufacturer&#39;s schedule' not in page
    # The months ahead open a hover card, not the browser's own tooltip; the car has no check, and the box is still there.
    assert page.count('data-tip-rows=') == 12 and 'data-tip-title="' in page and "className = 'pl-tip'" in page
    assert 'Third-party</em>' not in client.get(f'/cars/{car.id}/events/new').get_data(as_text=True)

    # Several untracked items get their "last done" in one go.
    said = client.post(f'/cars/{car.id}/schedule/last-done', data={'item': [items['Air Filter'].id]},
                       follow_redirects=True).get_data(as_text=True)
    assert 'Give the date it was last done' in said and items['Air Filter'].last_done_date is None
    client.post(f'/cars/{car.id}/schedule/last-done',
                data={'item': [items['Air Filter'].id, 999999], 'date': '2026-06-23', 'mileage': '59000', 'unit': 'mi'})
    assert items['Air Filter'].last_done_date == date(2026, 6, 23)
    assert items['Air Filter'].last_done_mileage == 94951
    future = (date.today() + timedelta(days=3)).isoformat()
    client.post(f'/cars/{car.id}/schedule/last-done', data={'item': [items['Brake fluid'].id], 'date': future})
    assert items['Brake fluid'].last_done_date == add_months(date.today(), -26)

    # "Log it" opens the event form with the item ticked and named.
    form = client.get(f'/cars/{car.id}/events/new?schedule={items["Brake fluid"].id}').get_data(as_text=True)
    assert 'value="Brake fluid"' in form
    assert f'id="sched-{items["Brake fluid"].id}"\n' in form or form.count(' checked') == 1
    edit = client.get(f'/cars/{car.id}/schedule/{items["Service"].id}/edit').get_data(as_text=True)
    assert 'Where it stands' in edit and 'Done on' in edit
