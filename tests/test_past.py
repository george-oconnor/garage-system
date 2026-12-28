"""The Past life tab, the history check page and Cartell's web copy of a report."""
import json
from datetime import date

import pytest

from garagesystem import db as _db
from garagesystem.cars import cartell, inflation, past, reports
from garagesystem.models import Car, CarReport, MileageLog

PAGE = """
<html><body><script>var t = '<table><tr><td>not a table</td></tr></table>';</script>
<h2>Vehicle History</h2>
<table><thead><tr><th colspan="2">Colour</th></tr></thead><tbody><tr><th>Change date</th><th>Value</th></tr>
<tr><td>21-05-2012</td><td>BLACK</td></tr><tr><td>04-07-2007</td><td>SILVER</td></tr></tbody></table>
<table><thead><tr><th colspan="2">Fuel Type</th></tr></thead><tbody><tr><td>Not Recorded</td></tr></tbody></table>
<h2>Owner  History</h2>
<table><thead><tr><th colspan="3">Sale History</th></tr></thead><tbody><tr><th>Date of Sale</th><th>Held</th><th>Date Recorded</th></tr>
<tr><td class="">19-02-2026</td><td>10 Months</td><td>01-03-2026</td></tr>
<tr><td class="">13-04-2012</td><td>166 Months</td><td>16-04-2012</td></tr>
<tr><td class="alert">12-01-2007</td><td>52 Months</td><td>06-12-2007</td></tr>
<tr><td class="">29-06-2007</td><td class="alert">-5 Months</td><td>04-07-2007</td></tr></tbody></table>
<table><thead><tr><th colspan="2">Sale Type History</th></tr></thead><tbody><tr><th>Sale Type</th><th>Date Recorded</th></tr>
<tr><td>Private to Private</td><td>01-03-2026</td></tr><tr><td>Garage to Private</td><td>16-04-2012</td></tr>
<tr><td>Unknown to Garage</td><td>06-12-2007</td></tr><tr><td>Unknown</td><td>04-07-2007</td></tr></tbody></table>
</body></html>
"""

DETAILS = {
    'vehicle_identity': {'first_registration_date': '2007-06-29', 'first_registration_ireland_date': '2007-06-29',
                         'last_sold_date': '2026-02-19', 'number_owners': 3},
    'import_export_data': {'irish_data': {'mrrp': 60000}},
    'mileage': {'mileage_data_items': [
        {'source_of_mileage_observation': 'INITIAL READING', 'date_of_mileage_observation': '2007-06-29',
         'mileage_observed': 0, 'mileage_unit': 'kms'},
        {'source_of_mileage_observation': 'MOTORING WEBSITE', 'date_of_mileage_observation': '2012-03-03',
         'mileage_observed': 83000, 'mileage_unit': 'kms'}]},
    'nct_details': {'nct_pass_dates_list': [{'test_date': '2023-07-15', 'interval_months': 22},
                                            {'test_date': '2015-06-07', 'interval_months': 12},
                                            {'test_date': '2014-06-16', 'interval_months': 13}]},
    # As the provider sends it: the "due date" is really the day the pass was recorded, and the other way round.
    'cvrt_details': {'cvrt_expiry_date': '2026-11-15', 'cvrt_timeline': [
        {'cvrt_due_date': '2026-05-26', 'cvrt_recorded_date': '2026-11-15', 'interval_months': 12},
        {'cvrt_due_date': '2023-12-24', 'cvrt_recorded_date': '2024-11-15', 'interval_months': None}]},
    'tax_class_changes': {'tax_class_timeline': [{'tax_class_change_date': '2013-01-07', 'vehicle_taxation_class': 'HACKNEY'},
                                                 {'tax_class_change_date': '2008-01-17', 'vehicle_taxation_class': 'PRIVATE'}]},
    'tax_dates_list': [{'tax_expiry_date': '2027-02-28', 'tax_recorded_date': '2026-03-29', 'tax_interval_months': 14}],
    'performance_data': {'power_bhp': 272, 'power_rpm': 4000, 'driving_axle': '4x4'},
    'technical_data': {'engine_code': '368DT', 'number_gears': 6},
    'equipment_data_list': [{'item': 'Start/Stop', 'item_value': 'No'}],
    'previous_listings_list': [{'advert_heading': 'RANGE ROVER - 83000 k', 'first_seen_date': '2012-03-03',
                                'advertised_price': 36900, 'source': 'Carzone'}],
    'similar_listings_list': [{'advert_heading': 'Range Rover 2007', 'last_seen_date': '2026-11-16', 'advertised_price': 6450,
                               'advert_status': 'Live', 'vehicle_details_page_url': 'javascript:alert(1)'}],
    'cartell_intelligence_guide': {'vehicle_parc_qty': 29, 'average_previous_owners': 6.07},
}


def _check(car, page=True):
    result = {'report_details': {
        'car_history_check_report_id': 'IET-12A34B', 'car_history_check_report_public_url': 'https://www.cartell.ie/ssl/x?viewKey=k',
        'report_summary': {'is_finance_outstanding': False, 'is_written_off': False, 'is_mileage_discrepancy': False},
        'report_details': DETAILS}}
    if page:
        result['cartell_page'] = {'tried': '2026-12-23T20:00:00', 'tables': cartell.parse_page(PAGE)}
    report = CarReport(car_id=car.id, kind='history_check', status='ready', mileage=320000, cost_cents=1440,
                       raw_response=json.dumps({'success': True, 'result': result}))
    _db.session.add(report)
    _db.session.commit()
    return report


@pytest.fixture
def car(app):
    car = Car(garage_id=1, registration='07-C-24070', make='LAND ROVER', model='RANGE ROVER', year=2007)
    _db.session.add(car)
    _db.session.flush()
    _db.session.add(MileageLog(car_id=car.id, date=date(2026, 12, 1), mileage=320000))
    _db.session.commit()
    return car


@pytest.fixture
def admin(client, user, app):
    app.config.update(ONEAUTOAPI_API_KEY='k', ONEAUTOAPI_BASE_URL='https://sandbox.example', CAR_REPORTS_ENABLED=True)
    user.is_admin = True
    _db.session.commit()
    return client


def test_the_page_is_read_as_tables():
    tables = cartell.parse_page(PAGE)
    assert [(t['chapter'], t['title']) for t in tables] == [
        ('Vehicle History', 'Colour'), ('Vehicle History', 'Fuel Type'),
        ('Owner History', 'Sale History'), ('Owner History', 'Sale Type History')]
    sales = tables[2]
    assert sales['columns'] == ['Date of Sale', 'Held', 'Date Recorded']
    assert sales['rows'][0] == ['19-02-2026', '10 Months', '01-03-2026']
    assert sales['flags'] == [[2, 0], [3, 1]]            # what Cartell printed in red


def test_keepers_come_from_the_sale_history(app, car):
    report = _check(car)
    keepers = cartell.keepers(report)
    assert [(k['start'], k['end'], k['type']) for k in keepers] == [
        (date(2007, 6, 29), date(2007, 12, 1), 'Unknown'),
        (date(2007, 12, 1), date(2012, 4, 13), 'Garage'),     # 12-01-2007 was 1 Dec 2007 with day and month swapped
        (date(2012, 4, 13), date(2026, 2, 19), 'Private'),
        (date(2026, 2, 19), None, 'Private')]
    assert [k['doubt'] for k in keepers] == [False, True, False, False] and keepers[1]['fixed'] == date(2007, 12, 1)
    # Swapping only happens when it makes the date fit the day the sale was recorded.
    assert cartell.swapped(date(2007, 1, 12), date(2007, 12, 6)) == date(2007, 12, 1)
    assert cartell.swapped(date(2007, 1, 12), date(2007, 8, 1)) is None        # 1 Dec is after it was recorded
    assert cartell.swapped(date(2007, 1, 25), date(2007, 12, 6)) is None       # there is no month 25
    assert cartell.swapped(date(2007, 5, 5), date(2007, 5, 8)) is None         # the same either way
    assert keepers[2]['bought_from'] == 'a garage'
    assert [(c['what'], c['value'], c['first']) for c in cartell.changes(report)] == [
        ('Colour', 'Silver', True), ('Colour', 'Black', False)]
    assert [f['title'] for f in cartell.flagged(report)] == ['Sale History', 'Sale History']


def test_highlights_are_said_in_plain_words(app, car):
    first = date(2007, 6, 29)
    # The wrong sale date and the "minus 5 months" it causes are one thing, said once.
    [note] = cartell.explained(_check(car), first)
    assert note['head'] == 'A sale date with the day and month swapped'
    assert '12 Jan 2007' in note['text'] and 'first registered (29 Jun 2007)' in note['text']
    assert 'Read the other way round it is 1 Dec 2007' in note['text'] and 'recorded on 6 Dec 2007' in note['text']
    assert 'This page uses 1 Dec 2007' in note['text'] and 'minus 5 months' in note['text']
    # A date that swapping does not rescue is still said the old way.
    odd = cartell._odd_sale([['12-01-2007', '2 Months', '06-08-2007']], 0, [[0, 0]], first)
    assert odd['head'] == "A sale date that can't be right" and 'recorded on 6 Aug 2007' in odd['text']
    late = cartell._late_test([['15-07-2023', '22 months'], ['02-09-2021', '19 months']], 0, first)
    assert late['head'] == 'Long gap before the Jul 2023 NCT'
    assert '22 months after the pass before it on 2 Sep 2021' in late['text'] and 'tested every year' in late['text']
    tax = [['31-12-2024', '07-01-2024', '21 Months'], ['31-03-2023', '08-01-2023', '4 Months']]
    gap = cartell._tax_gap(tax, 0, first)
    assert gap['head'] == 'Gap in motor tax, 2023 to 2024'
    assert 'ran out on 31 Mar 2023 and was next taken out on 7 Jan 2024, about 9 months later' in gap['text']
    assert cartell._tax_gap(tax, 1, first)['head'] == 'First tax disc on record'


def test_commercial_tests_read_like_ncts(app, car):
    tests = past.test_history(_check(car), date(2007, 6, 29))
    assert [(t['kind'], t['said'], t['gap'], t['long']) for t in tests[:3]] == [
        ('cvrt', 'Passed', 29, True), ('cvrt', 'Passed', 5, False), ('nct', 'Passed', 22, True)]


def test_past_life_lays_it_all_out(app, car):
    report = _check(car)
    life = past.past_life(car, report, {'retail': 6000}, today=date(2026, 12, 23))
    assert [k['when'] for k in life['keepers']][-1] == 'Feb 2026 to now' and life['keepers'][-1]['you']
    assert round(sum(k['width'] for k in life['keepers'])) == 100            # the bar is filled end to end
    assert [e['label'] for e in life['eras']] == ['Not on record', 'Private', 'Taxi (hackney)']
    assert life['passes'] == 5 and life['test_kinds'] == [('nct', 'NCT', 3), ('cvrt', 'Commercial test (CVRT)', 2)]
    by_year = {t['year']: (t['kind'], t['what']) for t in life['tests']}
    assert by_year[2015] == ('nct', 'NCT') and by_year[2026] == ('cvrt', 'Commercial test (CVRT)')
    assert by_year[2023] == ('cvrt', 'NCT and Commercial test (CVRT)') and by_year[2025] == (None, '')
    # One list, newest first; the commercial test is dated by the day it was recorded, not the day it runs out
    assert [(t['kind'], t['date'], t['until']) for t in life['test_list']][:3] == [
        ('cvrt', date(2026, 5, 26), date(2026, 11, 15)), ('cvrt', date(2023, 12, 24), date(2024, 11, 15)),
        ('nct', date(2023, 7, 15), None)]
    assert [(t['gap'], t['long']) for t in life['test_list'][2:]] == [(22, True), (12, False), (13, False)]
    events = [(e['date'], e['what'], e['detail']) for e in reports.history_timeline(report)]
    assert (date(2026, 5, 26), 'Passed the commercial test (CVRT)', 'valid to 15 Nov 2026') in events
    assert not [e for e in events if e[0] == date(2026, 11, 15)]
    numbers = {n['label']: (n['big'], n['sub']) for n in life['numbers']}
    # €60,000 in 2007 is €76,900 at 2025 prices, and the car's worth is set against that.
    assert numbers['Price new'] == ('€60,000', "€76,900 in today's money")
    assert numbers['Owners'] == ('3', 'Average across others like it is 6 owners')     # Cartell's own figure, 6.07
    assert 'Still on the road' not in numbers                              # a figure we cannot stand over
    assert life['similar'][0]['url'] == ''                                  # only https links are followed

    chart = past.life_chart(report, [(date(2026, 12, 1), 320000)])
    assert [(p['y'], p['source']) for p in chart['line']][1:] == [
        (83000, 'Motoring website'), (320000, 'Your reading'), (320000, 'This check')]
    sold = next(m for m in chart['marks'] if m['label'] == 'Registered or sold')
    assert [p['x'] for p in sold['points']] == ['2007-06-29', '2007-12-01', '2012-04-13', '2026-02-19']
    assert 0 < sold['points'][1]['y'] < 83000                               # sits on the line, between the readings
    assert {m['label'] for m in chart['marks']} >= {'Test passed', 'Tax class changed', 'Colour or body changed', 'Advertised'}


def test_car_page_shows_the_past_and_splits_the_reports(admin, car):
    report = _check(car)
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Who has had it' in page and 'bought from a garage' in page and 'sale date corrected' in page
    assert 'How it has been used' in page and 'Taxi (hackney)' in page and 'Silver → Black' in page
    assert 'id="lifeChart"' in page and '<h2>Test history <button' in page
    assert page.count('tooltip: { usePointStyle: true') == 1 and page.count('usePointStyle: true') == 4   # hover shows the mark's own shape
    assert 'Passed 26 May 2026' in page and 'Pass recorded' not in page and '29 months after the last' in page
    assert 'data-tip-title="Private · bought from a garage"' in page                # hover over a bar segment
    assert 'class="pl-q" data-tip="Cartell has this sale as 12 Jan 2007' in page and 'read as 1 Dec 2007 it fits' in page
    assert 'Cartell doubts the sale date' not in page and '<small>€76,900 today</small>' in page
    assert 'It has both kinds because its tax class changed' in page
    assert 'not an offer' not in page and 'Trade-in about' not in page and 'tick the ones an event covered' not in page
    assert 'Driven wheels' in page and '>4x4<' in page                      # the technical data, on the Specification tab
    owned, offered = page.index('<h2>Your reports</h2>'), page.index('Available</h2>')
    assert owned < page.index(f'/cars/{car.id}/reports/{report.id}', owned) < offered
    assert '3 owners · no finance owed · never written off' in page
    assert 'Last checked ' in page and 'You have one from' not in page and 'Get it again' in page
    assert 'Register Details' in page and 'Refresh car details' not in page and 'not something you entered' not in page
    assert 'Last check ' in page and 'For this model, from the history check' not in page and 'Refresh car details' not in page and 'Only you can change these' not in page


def test_history_check_page_shows_everything(admin, car):
    report = _check(car)
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'Its life in one picture' in page and 'id="lifeChart"' in page and 'chart.umd' in page
    assert 'Everything in the report' in page and 'could not be read just now' not in page    # said only when Cartell's copy is missing
    assert '<caption>Sale Type History</caption>' in page and 'Unknown to Garage' in page
    assert 'class="pl-flag"' in page and 'Cartell highlights 1 thing' in page
    # The fact cards sit in the side column beside the test history, not in a row below it.
    assert page.index('How it has been used') < page.index('<h2>Identity and owners</h2>') < page.index('<script>\n    // One hover box')
    assert page.count('<h2>Mileage readings</h2>') == 1
    assert 'not a table' not in page


def test_without_the_page_the_answer_is_still_laid_out(admin, car):
    report = _check(car, page=False)
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'could not be read just now' in page
    assert '<caption>Tax discs</caption>' in page and '28 Feb 2027' in page
    assert '<caption>Equipment</caption>' in page and 'Start/Stop' in page
    assert 'The register counts 3 owners' in page                           # no sale history to draw


def test_the_page_is_fetched_once_and_only_from_cartell(app, car, monkeypatch):
    calls = []

    class Reply:
        status_code, text = 200, PAGE

    def get(url, headers=None, timeout=None):
        calls.append(url)
        return Reply()
    monkeypatch.setattr(cartell.requests, 'get', get)
    app.config['CARTELL_PAGE_FETCH'] = True

    report = _check(car, page=False)
    cartell.ensure_page(report)
    cartell.ensure_page(report)
    assert calls == ['https://www.cartell.ie/ssl/x?viewKey=k']
    assert len(cartell.keepers(_db.session.get(CarReport, report.id))) == 4

    elsewhere = _check(car, page=False)
    data = json.loads(elsewhere.raw_response)
    data['result']['report_details']['car_history_check_report_public_url'] = 'https://cartell.ie.example.com/x'
    elsewhere.raw_response = json.dumps(data)
    cartell.ensure_page(elsewhere)
    assert len(calls) == 1


def test_a_page_that_will_not_load_is_left_for_a_day(app, car, monkeypatch):
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        raise cartell.requests.ConnectionError('down')
    monkeypatch.setattr(cartell.requests, 'get', get)
    app.config['CARTELL_PAGE_FETCH'] = True
    report = _check(car, page=False)
    cartell.ensure_page(report)
    cartell.ensure_page(report)
    assert len(calls) == 1 and reports.latest(car, 'history_check').result['cartell_page']['error'] == 'ConnectionError'


def test_old_prices_in_todays_money():
    assert round(inflation.todays_money(60000, 2007)) == 76850
    assert inflation.todays_money(60000, inflation.LATEST) is None and inflation.todays_money(60000, 1950) is None
    assert inflation.todays_money(None, 2007) is None


class _Stub:
    """A report with just an answer, for the helpers that only read it."""
    def __init__(self, details=None, tables=None):
        self.kind, self.status = 'history_check', 'ready'
        self.result = {'report_details': {'report_details': details or {}}, 'cartell_page': {'tables': tables or []}}


def _table(chapter, title, columns, rows, flags=()):
    return {'chapter': chapter, 'title': title, 'columns': columns, 'rows': rows, 'flags': [list(f) for f in flags]}


def test_an_unknown_keeper_is_who_the_next_sale_says_sold_it():
    report = _Stub(tables=[
        _table('Owner History', 'Sale History', ['Date of Sale', 'Held', 'Date Recorded'], [
            ['01-03-2012', '1 Month', '05-03-2012'], ['18-01-2008', '49 Months', '01-02-2008'], ['29-06-2007', '6 Months', '04-07-2007']]),
        _table('Owner History', 'Sale Type History', ['Sale Type', 'Date Recorded'], [
            ['Private to Garage', '05-03-2012'], ['Unknown', '01-02-2008'], ['Unknown', '04-07-2007']])])
    keepers = cartell.keepers(report)
    # The garage bought it from a private owner, so the keeper before it was one. The first stays unknown.
    assert [(k['type'], k['inferred']) for k in keepers] == [('Unknown', False), ('Private', True), ('Garage', False)]


def test_tax_history_counts_gaps_between_expiries():
    report = _Stub({'tax_dates_list': [
        {'tax_expiry_date': '2024-12-31', 'tax_recorded_date': '2024-01-07', 'tax_interval_months': 21},
        {'tax_expiry_date': '2023-03-31', 'tax_recorded_date': '2023-01-08', 'tax_interval_months': 4},
        {'tax_expiry_date': '2022-11-30', 'tax_recorded_date': '2022-10-02', 'tax_interval_months': 99}]})
    tax = past.tax_history(report, date(2022, 1, 1), date(2025, 6, 1))
    assert [(d['gap'], d['long'], d['untaxed']) for d in tax['discs']] == [(21, True, 9), (4, False, 0), (None, False, 0)]
    assert [(y['year'], y['months'], y['state']) for y in tax['years']] == [
        (2022, 12, 'full'), (2023, 3, 'part'), (2024, 12, 'full'), (2025, 0, 'none')]
    assert tax['gaps'] == 1


def test_full_report_tables_are_made_readable():
    fuel = _table('Environmental', 'Fuel Efficiency', ['', 'MPG', 'L / 100KM'], [['Urban', 'N/A', '14.7'], ['Combined', 'N/A', '11.1']])
    years = [_table('Timeline', str(y), ['Activity', 'Value', 'Date Recorded'], [['Vehicle Sold', f'01-01-{y}', f'02-01-{y}']])
             for y in (2026, 2025, 2024)]
    report = _Stub(tables=[fuel] + years)
    chapters = dict(past.everything(report))
    assert chapters['Environmental'][0]['rows'] == [['Urban', '19.2', '14.7'], ['Combined', '25.4', '11.1']]   # mpg worked out
    assert fuel['rows'][0][1] == 'N/A'                                                  # the stored answer is untouched
    [timeline] = chapters['Timeline']                                                   # one table, a heading row per year
    assert [g['title'] for g in timeline['groups']] == ['2026', '2025', '2024'] and timeline['columns'][0] == 'Activity'
    assert past.fuel_economy(report) == [('Urban', 14.7, 19.2), ('Combined', 11.1, 25.4)]
    assert ('Fuel economy', [('Urban', '14.7 L/100km (19.2 mpg)'), ('Combined', '11.1 L/100km (25.4 mpg)')]) in past.technical(report)


def test_specification_and_past_life_show_more_of_the_check(admin, car):
    _check(car)
    page = admin.get(f'/cars/{car.id}').get_data(as_text=True)
    assert '<h2>Standard equipment <button' in page and '>Start/Stop<' in page and 'Options fitted to your car are not listed' in page
    # Dates sit beside a card's heading and explanations behind its "?", never on a small line underneath
    assert '</h2><p class="cp-src">' not in page and '<p class="cp-src mt' not in page
    assert '272 bhp at 4,000 rpm' in page and 'Engine and gearbox' in page
    assert '<h2>Tax history <button' in page and 'Taxed to 28 Feb 2027' in page
    # One test date on the card: the one the car takes now. The other sits behind the "?".
    assert '>NCT due<' not in page and 'Commercial test (CVRT) expires' not in page
    assert sum(page.count(label) for label in ('>Test due', '>Last test valid to', '>Test ran out')) == 1
    # The fact cards from the report page fill the side of the Past life tab too.
    assert page.index('How it has been used') < page.index('<h2>Identity and owners</h2>') < page.index('<h2>Mileage readings</h2>')


def test_untaxed_and_untested_stretches_for_the_life_chart():
    report = _Stub({
        'vehicle_identity': {'first_registration_date': '2007-06-29'},
        'tax_dates_list': [
            {'tax_expiry_date': '2024-12-31', 'tax_recorded_date': '2024-01-07', 'tax_interval_months': 21},
            {'tax_expiry_date': '2023-03-31', 'tax_recorded_date': '2023-01-08', 'tax_interval_months': 4},
            {'tax_expiry_date': '2022-11-30', 'tax_recorded_date': '2022-10-02', 'tax_interval_months': 12}],
        'nct_details': {'nct_pass_dates_list': [{'test_date': '2023-07-15', 'interval_months': 22},
                                                {'test_date': '2021-09-02', 'interval_months': 12}]}})
    found = {g['label']: g for g in past.gaps(report)}
    # Tax ran out in March 2023 and the next disc covers 2024: nine months with none.
    assert found['No tax on record']['spans'] == [
        {'from': '2023-03-31', 'to': '2023-12-31', 'title': 'No tax for 9 months', 'detail': '31 Mar 2023 to 31 Dec 2023'}]
    # A yearly test passed 22 months after the last: out of test from a year after that one.
    assert found['No test in date']['spans'] == [
        {'from': '2022-09-02', 'to': '2023-07-15', 'title': 'No test for 10 months', 'detail': '2 Sep 2022 to 15 Jul 2023'}]
    assert past.gaps(_Stub({'tax_dates_list': [{'tax_expiry_date': '2024-12-31', 'tax_interval_months': 12}]})) == []


def test_a_test_date_that_has_passed_is_not_called_due(app):
    from flask import render_template
    def card(due, state, **more):
        d = {'cvrt_details': {'cvrt_expiry_date': due}, 'tax_details': {'vehicle_taxation_class': 'GOODS'},
             'vehicle_status': {'roadworthiness_test_status': state}}
        with app.test_request_context():
            return render_template('cars/_check_facts.html', d=d, **more)
    assert '>Test due</p>' in card('2099-01-01', 'CURRENT')
    late = card('2020-01-01', 'EXPIRED')
    assert '>Test ran out</p>' in late and 'cp-value cp-warn' in late
    # Listed as current after its newest date: the date is behind, and the "?" says so.
    behind = card('2020-01-01', 'CURRENT', insights={'nct': {'basis_date': date(2020, 3, 1)}})
    assert '>Last test valid to <button' in behind and 'has most likely not reached those records yet' in behind
    assert 'You logged one on 1 Mar 2020.' in behind and 'cp-warn' not in behind


def test_the_app_is_given_the_test_date_and_nothing_to_explain_it(app):
    from garagesystem.api.report import _check_facts
    blocks = _check_facts({'cvrt_details': {'cvrt_expiry_date': '2026-11-15'}, 'nct_details': {'nct_due_date': '2023-11-26'},
                           'tax_details': {'vehicle_taxation_class': 'GOODS'},
                           'vehicle_status': {'roadworthiness_test_status': 'CURRENT'}}, date(2026, 12, 28))
    rows = next(b['rows'] for b in blocks if b and b['title'] == 'Tests and Tax')
    assert rows == [{'title': 'Last test valid to', 'value': '15 Nov 2026 · Commercial test'},
                    {'title': 'Test status', 'value': 'Current'}, {'title': 'Tax class', 'value': 'Goods'}]
