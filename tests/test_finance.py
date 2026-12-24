"""The Finance page: income against what the data cost, and what a new
account and a new customer cost to bring in."""
import json
from datetime import datetime

from garagesystem import db as _db, finance
from garagesystem.models import Car, CarReport, PlanFetch, Purchase, StockPhoto, VehicleLookup
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login


def _fill(user):
    now = datetime(2026, 12, 24, 12)
    nov = datetime(2026, 11, 10)
    car = Car(garage_id=user.garage.id, registration='251D561', make='Nissan', model='Juke', year=2025)
    _db.session.add(car)
    _db.session.flush()
    sold = CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84, date_added=now)
    free = CarReport(car_id=car.id, user_id=user.id, kind='history', status='ready', cost_cents=1440, date_added=now)   # an admin's own
    nightly = CarReport(car_id=car.id, kind='valuation', status='ready', cost_cents=84, date_added=now)
    old = CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84, date_added=nov)
    _db.session.add_all([sold, free, nightly, old])
    _db.session.flush()
    _db.session.add_all([
        PlanFetch(garage_id=user.garage.id, registration='251D561', kind='valuation', cost_cents=84, date_added=now),
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=True, report_id=sold.id, date_added=now),
        Purchase(email='a@example.com', kind='vin_decode', amount_cents=199, status='delivered', live=True, token='t1', date_added=now,
                 details=json.dumps({'cost_cents': 54})),
        Purchase(email='b@example.com', kind='history', amount_cents=1999, status='held', live=True, token='t2', date_added=now),
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=True, report_id=old.id, date_added=nov),
        Purchase(email='c@example.com', kind='valuation', amount_cents=299, status='refunded', live=True, date_added=now),    # money went back
        Purchase(user_id=user.id, kind='valuation', amount_cents=299, status='delivered', live=False, date_added=now),        # a test card
        VehicleLookup(registration='A1', provider='oneauto', success=True, charged=True, date_added=now),
        VehicleLookup(registration='A2', provider='oneauto', success=True, charged=True, date_added=now),
        StockPhoto(key='a', url='https://img.example/a', issued_at=now),
    ])
    user.date_added = nov
    _db.session.commit()
    return now


def test_the_figures_set_income_against_what_the_data_cost(app, user):
    now = _fill(user)
    create_user_with_garage('New', 'new@example.com', 'x', verified=True).date_added = now
    _db.session.commit()
    found = finance.summary(now)
    this, last, ever = found['months'][0], found['months'][1], found['ever']
    assert [m['start'].month for m in found['months']] == [12, 11]          # the empty months before are left out
    # December: three sales, one of them not collected yet; the refund and the test card are not income
    assert (this['sales'], this['income']) == (3, 299 + 199 + 1999)
    assert this['fees'] == (4 + 25) + (3 + 25) + (30 + 25)
    assert this['spend'] == 84 + 1440 + 84 + 54 + 18 + 18 + 18
    assert this['left'] == this['income'] - this['spend'] - this['fees']
    assert dict(this['where']) == {'Sold to customers': 84 + 54, 'Free lookups and photos': 54, 'Nightly plan fetches': 84,
                                   'Admin and test orders': 1440}
    # One account made in December and two people who paid for the first time: the free spend is shared out
    assert (this['accounts'], this['customers'], this['per_account'], this['per_customer']) == (1, 2, 54, 27)
    assert (last['income'], last['spend'], last['accounts'], last['customers'], last['per_account']) == (299, 84, 1, 1, 0)
    assert (ever['income'], ever['customers'], ever['accounts']) == (299 * 2 + 199 + 1999, 3, 2)
    by_name = {p['name']: p for p in found['products']}
    assert (by_name['Valuation']['sold'], by_name['Valuation']['income'], by_name['Valuation']['cost']) == (2, 598, 168)
    assert by_name['VIN Decoder']['left'] == 199 - 54 - 28 and by_name['VIN Decoder']['each'] == 117
    assert found['each'] == {'income': round(ever['income'] / 3), 'spend': round(ever['spend'] / 2), 'customers': 3, 'accounts': 2}
    assert found['members'] == {'paying': 0, 'monthly': 0}


def test_the_page_is_for_administrators(app, client, user):
    _fill(user)
    page = client.get('/settings/finance').get_data(as_text=True)
    for words in ('<h1>Finance</h1>', 'Month By Month', 'What Each Makes', 'Where One Auto Went', 'Per Person', 'VIN Decoder', 'In all'):
        assert words in page, words
    assert 'href="/settings/finance"' in client.get('/settings').get_data(as_text=True)
    other = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True)
    _db.session.commit()
    assert login(app.test_client(), other).get('/settings/finance').status_code == 403
    assert app.test_client().get('/settings/finance').status_code == 302


def test_an_empty_site_has_a_page_too(app, client):
    page = client.get('/settings/finance').get_data(as_text=True)
    assert 'Nothing sold yet' in page and '€0.00' in page
