"""Selling Analytics and Car Analytics, and the tabs the four administrator
pages share."""
from datetime import datetime, timedelta

from garagesystem import db as _db, figures, finance
from garagesystem.models import Car, CarReport, Purchase, ServiceEvent, VehicleLookup
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.factories import make_car

NOW = datetime(2026, 12, 24, 12)
NOV = datetime(2026, 11, 10)
PAGES = {'/settings': 'Admin Settings', '/settings/finance': 'Finance Overview',
         '/settings/selling': 'Selling Analytics', '/settings/cars': 'Car Analytics'}


def _page(client, path):
    return client.get(path).get_data(as_text=True)


def test_each_page_is_a_tab_on_the_others_and_only_for_administrators(app, client):
    other = create_user_with_garage('Bea', 'bea@example.com', 'x', verified=True)
    _db.session.commit()
    them = login(app.test_client(), other)
    for path, title in PAGES.items():
        page = _page(client, path)
        assert f'<h1>{title}</h1>' in page and f'<title>{title}' in page
        tabs = page.split('aria-label="Admin pages"')[1].split('</nav>')[0]
        for there in PAGES:
            assert f'href="{there}"' in tabs, (path, there)
        assert tabs.count('aria-current="page"') == 1 and f'aria-current="page" href="{path}"' in tabs
        assert 'cp-count-alert' not in tabs                                # nothing is waiting
        assert 'class="dropdown-item active" href="/settings"' in page     # the menu's Admin is lit on all four
        assert them.get(path).status_code == 403 and app.test_client().get(path).status_code == 302


def _sale(**about):
    about = {'kind': 'valuation', 'amount_cents': 299, 'status': 'delivered', 'live': True, 'date_added': NOW, **about}
    _db.session.add(Purchase(**about))


def test_selling_counts_what_sold_and_agrees_with_finance(app, user):
    _sale(user_id=user.id)
    _sale(email='a@example.com', kind='history', amount_cents=1999, status='held', token='t1')
    _sale(email='b@example.com', date_added=NOV)
    _sale(email='c@example.com', status='refunded', date_added=NOV)
    _sale(email='d@example.com', status='refund_due')
    _sale(email='e@example.com', live=False)                    # a test card
    _sale(email='f@example.com', status='expired')              # never paid
    _db.session.commit()
    found = figures.selling(NOW)
    this, last = found['months']
    assert (this['sales'], this['income'], this['average'], this['customers'], this['refunded']) == (2, 2298, 1149, 2, 1)
    assert (last['sales'], last['income'], last['average'], last['customers'], last['refunded']) == (1, 299, 299, 1, 1)
    assert (found['ever']['sales'], found['ever']['refunded'], found['customers']) == (3, 2, 3)
    assert (found['owed'], found['held']) == (1, 1)
    by_name = {p['name']: p for p in found['products']}
    assert (by_name['Valuation']['month'], by_name['Valuation']['sold']) == (1, 2)
    money = finance.summary(NOW)
    assert [m['sales'] for m in money['months']] == [m['sales'] for m in found['months']]
    # The latest sales: the refunds too, but never a test card or one nobody paid for
    assert sorted(s['who'] for s in found['sold']) == sorted(
        [user.display_name, 'a@example.com', 'b@example.com', 'c@example.com', 'd@example.com'])


def test_the_selling_page_shows_each_sale_and_order_as_it_stands(app, client, user):
    car = make_car()
    _db.session.add_all([
        CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84),
        CarReport(car_id=car.id, user_id=user.id, kind='history_check', status='pending', cost_cents=1440),
        CarReport(car_id=car.id, user_id=user.id, kind='history_check', status='failed', cost_cents=0,
                  error='The provider has nothing on record for this car')])
    _sale(user_id=user.id, car_id=car.id, date_added=datetime.utcnow())
    _sale(email='d@example.com', status='refund_due', error='Nothing was found', date_added=datetime.utcnow())
    _db.session.commit()
    page = _page(client, '/settings/selling')
    for words in ('What Sells', 'Month By Month', 'Latest Sales', 'Reports Bought', '1 failed', 'nothing on record for this car',
                  '>Pending<', '€14.40', '€2.99', 'd@example.com', 'Refund to make', 'Nothing was found', '1 refund to make in Stripe'):
        assert words in page, words
    # Every page's tab says there is a refund to make
    assert '<span class="cp-count-alert">1</span>' in _page(client, '/settings/cars')


def test_cars_are_counted_by_make_model_fuel_and_age(app, client, user):
    def car(make, model, year, fuel, **more):
        _db.session.add(Car(garage_id=user.garage.id, registration=f'{make}{model}{year}', make=make, model=model, year=year,
                            fuel_type=fuel, **{'date_added': NOV, **more}))
    car('FORD', 'FOCUS', 2025, 'PETROL', date_added=NOW - timedelta(days=1))
    car('Ford', 'Focus', 2019, 'Petrol')
    car('BMW', '320D', 2010, 'Diesel')
    car('Volkswagen', 'Golf', 1999, '')
    car('Tesla', 'Model 3', None, None)
    car('Audi', 'A4', 2020, 'Diesel', watching=True)                # only being looked at: not in the figures
    _db.session.flush()
    first, watched = Car.query.filter_by(model='FOCUS').one(), Car.query.filter_by(watching=True).one()
    _db.session.add_all([
        ServiceEvent(car_id=first.id, title='Oil', event_type='Maintenance', date_added=NOW),
        ServiceEvent(car_id=first.id, title='NCT', event_type='NCT', date_added=NOV),
        ServiceEvent(car_id=watched.id, title='x', event_type='NCT', date_added=NOW),
        VehicleLookup(registration='A1', provider='oneauto', success=True, charged=True, date_added=NOW),
        VehicleLookup(registration='A2', provider='oneauto', success=False, charged=False, date_added=NOW),
        VehicleLookup(registration='A3', provider='oneauto', success=False, charged=True, date_added=NOV)])
    _db.session.commit()
    found = figures.cars(NOW)
    rows = lambda key: [(r['name'], r['count']) for r in found[key]]
    assert (found['total'], found['new'], found['watching'], found['garages'], found['each']) == (5, 1, 1, 1, 5)
    assert rows('makes') == [('Ford', 2), ('BMW', 1), ('Tesla', 1), ('Volkswagen', 1)] and found['makes'][0]['percent'] == 40
    assert rows('models')[0] == ('Ford Focus', 2) and found['models_in_all'] == 4
    assert rows('fuels') == [('Petrol', 2), ('Diesel', 1), ('Not known', 2)]                  # what isn't known comes last
    assert rows('ages') == [('Under 3 years', 1), ('6 to 10 years', 1), ('11 to 20 years', 1), ('Over 20 years', 1), ('Not known', 1)]
    assert (found['events'], found['new_events'], found['events_each']) == (2, 1, 0.4)
    assert [(m['start'].month, m['cars'], m['made'], m['paid'], m['missed']) for m in found['lookups']] == [(12, 1, 2, 1, 1), (11, 4, 1, 1, 1)]
    page = _page(client, '/settings/cars')
    for words in ('Ford Focus', 'Volkswagen', '1 more checked before buying', 'Events Logged', 'style="width: 40%"'):
        assert words in page, words


def test_a_site_with_no_cars_or_sales_has_the_pages_too(app, client):
    assert 'Nothing sold yet' in _page(client, '/settings/selling')
    assert '<h2>Makes</h2>' not in _page(client, '/settings/cars')
