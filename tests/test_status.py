"""The four status tiles at the top of a car's page."""
from datetime import date
from types import SimpleNamespace as NS

from garagesystem.cars.status import status_tiles, tidy_caps

TODAY = date(2026, 12, 23)
NOTHING = {'nct': None, 'motor_tax': None, 'insurance': None, 'next_service': None}


def tiles(insights=None, facts=None, car=None, **kw):
    car = car or NS(latest_mileage=None, service_item=None)
    made = status_tiles(car, {**NOTHING, **(insights or {})}, facts or {}, '/add', today=TODAY, **kw)
    return {t['label']: t for t in made}


def test_a_car_with_nothing_known_asks_for_it():
    made = tiles()
    assert list(made) == ['NCT', 'Motor tax', 'Next service', 'Insurance']
    assert made['Insurance']['big'] == 'Not set' and made['Insurance']['href'] == '/add'
    assert made['Next service']['href'] == '#schedule' and made['NCT']['pct'] is None


def test_a_fresh_pass_says_so_and_a_goods_vehicle_gets_the_commercial_test():
    nct = {'status': 'scheduled', 'due_date': date(2027, 11, 15), 'basis_date': date(2026, 12, 22), 'overdue': False}
    test = tiles({'nct': nct}, {'tax_basis': 'Vehicle taxed as GOODS'})['Commercial test']
    assert (test['big'], test['tone']) == ('Passed', 'ok') and test['sub'] == 'Yesterday · next by 15 Nov 2027'
    assert 85 <= test['pct'] <= 100
    # Months later it counts down instead
    later = status_tiles(NS(latest_mileage=None, service_item=None), {**NOTHING, 'nct': nct}, {}, '/add',
                         today=date(2027, 11, 1))[0]
    assert (later['label'], later['big'], later['tone']) == ('NCT', '14 days', 'soon')


def test_failed_and_overdue_tests_are_red():
    assert tiles({'nct': {'status': 'retest_required', 'basis_date': date(2026, 12, 1)}})['NCT']['tone'] == 'bad'
    late = tiles({'nct': {'status': 'scheduled', 'due_date': date(2026, 11, 1), 'overdue': True}})['NCT']
    assert (late['big'], late['tone'], late['sub']) == ('Overdue', 'bad', 'Was due 1 Nov 2026')


def test_tax_uses_your_own_date_then_the_history_check():
    logged = {'expiry_date': date(2027, 2, 28), 'days_left': 67, 'event': NS(date=date(2026, 3, 1))}
    tax = tiles({'motor_tax': logged}, tax_estimate={'annual': 333, 'basis': '3,630 cc'})['Motor tax']
    assert (tax['big'], tax['sub']) == ('67 days', 'Runs out 28 Feb 2027') and tax['price']['text'] == 'About €333 a year' and '3,630 cc' in tax['price']['note']
    from_check = tiles(check_tax=date(2027, 2, 28))['Motor tax']
    assert from_check['big'] == '67 days' and from_check['sub'].endswith('from the history check')
    # What a year costs: the figure the check gave, ahead of our own estimate.
    assert from_check['price'] is None
    assert tiles(check_tax=date(2027, 2, 28), tax_cost=333)['Motor tax']['price']['text'] == '€333 a year'
    assert tiles({'motor_tax': logged}, tax_estimate={'annual': 710, 'basis': '2.0'}, tax_cost=333)['Motor tax']['price']['text'] == '€333 a year'
    # Insurance: the premium is what the logged renewal cost, called yearly when it ran about a year.
    cover = {'expiry_date': date(2027, 3, 1), 'days_left': 68, 'event': NS(date=date(2026, 3, 1), total_cost=812.5)}
    assert tiles({'insurance': cover})['Insurance']['price'] == {'text': '€812 a year', 'amount': 812.5, 'yearly': True, 'note': ''}
    short = {**cover, 'event': NS(date=date(2026, 12, 1), total_cost=240)}
    assert tiles({'insurance': short})['Insurance']['price']['text'] == '€240'
    assert tiles({'insurance': {**cover, 'event': NS(date=date(2026, 3, 1), total_cost=0)}})['Insurance']['price'] is None
    assert tiles(check_tax=date(2026, 12, 1))['Motor tax']['tone'] == 'bad'


def test_service_counts_down_in_km_when_it_can():
    car = NS(latest_mileage=320440, service_item=NS(interval_km=10000, interval_months=12))
    due = {'due_date': date(2027, 5, 20), 'due_mileage': 324100, 'overdue': False}
    service = tiles({'next_service': due}, car=car)['Next service']
    assert (service['big'], service['sub'], service['pct']) == ('3,660 km', 'or by 20 May 2027', 37)
    assert tiles({'next_service': {**due, 'due_mileage': 320000}}, car=car)['Next service']['big'] == 'Overdue'
    booked = {'due_date': date(2027, 1, 5), 'due_mileage': None, 'overdue': False, 'booked': True}
    assert tiles({'next_service': booked}, car=car)['Next service']['big'] == 'Booked'


def test_names_stored_in_capitals_are_tidied():
    assert tidy_caps('LAND ROVER RANGE ROVER') == 'Land Rover Range Rover'
    assert tidy_caps('BMW') == 'BMW' and tidy_caps('HYUNDAI I30') == 'Hyundai I30'
    assert tidy_caps('Škoda Octavia vRS') == 'Škoda Octavia vRS' and tidy_caps(None) is None



def test_a_test_that_needs_doing_and_is_not_booked_offers_to_book_it():
    failed = {'status': 'retest_required', 'basis_date': date(2026, 7, 29)}
    nct = tiles({'nct': failed})['NCT']
    assert (nct['link'], nct['href'], nct['external']) == ('Book now', 'https://www.ncts.ie/', True)
    assert tiles({'nct': failed}, {'tax_basis': 'GOODS'})['Commercial test']['href'] == 'https://www.cvrt.ie/'
    booked = tiles({'nct': {**failed, 'booked_date': date(2027, 1, 12)}})['NCT']
    assert booked['link'] is None and booked['sub'] == 'Failed 29 Jul 2026 · booked 12 Jan'
    # Due soon or overdue gets it too; a test that is months away does not.
    soon = {'status': 'scheduled', 'due_date': date(2027, 1, 10), 'basis_date': date(2026, 1, 10)}
    assert tiles({'nct': soon})['NCT']['link'] == 'Book now'
    assert tiles({'nct': {**soon, 'due_date': date(2027, 9, 1)}})['NCT']['link'] is None


def test_a_link_under_a_line_of_text_goes_top_right_on_the_page(app, client, db):
    from tests.factories import make_car, make_event
    car = make_car()
    make_event(car, date(2026, 7, 29), 'NCT', nct_result='Fail')
    db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'class="cp-corner" href="https://www.ncts.ie/" target="_blank" rel="noopener">Book now' in page
    # A tile with nothing else under its heading keeps its link there.
    import re
    assert re.search(r'class="cp-sub" href="[^"]+">Add your renewal date<', page)


def test_a_test_logged_without_a_result_asks_for_it():
    nct = {'status': 'scheduled', 'due_date': date(2027, 11, 15), 'basis_date': date(2026, 5, 19), 'overdue': False,
           'awaiting_result': {'date': date(2026, 12, 22), 'event_id': 7}, 'commercial': True}
    test = tiles({'nct': nct}, result_href='/events/7/edit')['Commercial test']       # named by the test, not only the register
    assert (test['big'], test['sub'], test['tone']) == ('Tested', 'Yesterday · no result logged', 'soon')
    assert (test['link'], test['href']) == ('Add the result', '/events/7/edit')
    old = tiles({'nct': {**nct, 'commercial': False, 'awaiting_result': {'date': date(2026, 5, 19), 'event_id': 7}}})['NCT']
    assert old['sub'] == 'On 19 May 2026 · no result logged' and old['link'] is None


def test_the_page_links_a_test_with_no_result_to_its_edit_form(app, client, db):
    from tests.factories import make_car, make_event
    car = make_car()
    event = make_event(car, date.today(), 'NCT')
    db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert f'href="/events/{event.id}/edit">Add the result' in page and 'Today · no result logged' in page
    assert client.get('/cars').status_code == 200
