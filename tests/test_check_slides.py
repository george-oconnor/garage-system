"""A History Check told as slides (cars.check_slides)."""
import copy
import json
from datetime import date, datetime, timedelta

import pytest

from garagesystem import db as _db
from garagesystem.cars import check_slides
from garagesystem.models import MileageLog
from tests import test_past
from tests.test_past import _check, admin, car  # noqa: F401  (fixtures)

TODAY = date(2026, 12, 25)


def told(car, report):
    return {s['key']: s for s in check_slides.slides(car, report, TODAY)}


def rewrite(report, change):
    data = json.loads(report.raw_response)
    change(data['result']['report_details'])
    report.raw_response = json.dumps(data)
    _db.session.commit()
    return report


def test_a_whole_check_in_order(app, car):
    report = _check(car)
    slides = check_slides.slides(car, report, TODAY)
    assert [s['key'] for s in slides] == ['hello', 'verdict', 'owners', 'mileage', 'tests', 'notes']
    s = {x['key']: x for x in slides}
    assert s['hello'] == {'key': 'hello', 'title': 'The Story Of Your Range Rover', 'text': '19 years · 3 owners · 5 tests passed'}
    assert s['verdict']['title'] == 'The Big Three Are Clear' and s['verdict']['tone'] == 'good'
    assert [(c['value'], c['tone']) for c in s['verdict']['checks']] == [('None', 'good'), ('Never', 'good'), ('Consistent', 'good')]
    assert s['owners']['numbers'][0]['value'] == 3 and s['owners']['text'] == 'Cars like it average 6'
    assert [b['label'] for b in s['owners']['bar']] == ['Unknown', 'Garage', 'Private', 'Private']
    assert s['owners']['rows'] == [{'label': 'Kept longest', 'value': '14 years'}, {'label': 'Last changed hands', 'value': 'Feb 2026'}]
    assert [(p['km'], p['x']) for p in s['mileage']['chart']][0] == (0, 0.0) and s['mileage']['chart'][-1]['y'] == 100.0
    assert s['mileage']['numbers'][0]['value'] == 320000 and s['mileage']['text'].startswith('About 16,4')
    years = {y['year']: y.get('what') for y in s['tests']['years']}
    assert min(years) == 2011 and years[2014] == 'NCT' and years[2015] == 'NCT' and years[2016] is None and years[2026] == 'Commercial test'
    assert [x['label'] for x in s['tests']['legend']] == ['NCT', 'Commercial test', 'No test in date']
    assert s['notes']['title'] == 'One Thing To Note' and s['notes']['text'] == 'It is not a finding against the car'
    assert s['notes']['points'] == ['A sale date with the day and month swapped']
    json.dumps(slides)                                       # the app is sent these as they are


def test_what_is_wrong_is_said_first_and_what_is_not_known_is_never_called_clear(app, car):
    report = _check(car)

    def flags(**said):
        return told(car, rewrite(report, lambda d: d['report_summary'].update(said)))['verdict']
    owed = flags(is_finance_outstanding=True)
    assert (owed['title'], owed['tone']) == ('Finance Is Owed On It', 'bad')
    assert owed['checks'][0] == {'label': 'Finance owed', 'value': 'Yes', 'tone': 'bad'}
    assert flags(is_written_off=True)['title'] == '2 Things To Know First'
    unsure = flags(is_finance_outstanding=None, is_written_off=False)
    assert unsure['title'] == 'What The Check Says' and 'tone' not in unsure
    assert unsure['checks'][0] == {'label': 'Finance owed', 'value': 'Not stated', 'tone': None}


def test_a_thin_check_makes_nothing_up(app, car):
    MileageLog.query.delete()
    report = _check(car, page=False)
    report.mileage = None
    rewrite(report, lambda d: d.update(report_details={'vehicle_identity': {'first_registration_date': '2024-05-01'}}))
    s = told(car, report)
    assert list(s) == ['hello', 'verdict'] and 'None' not in s['hello']['text']
    rewrite(report, lambda d: d.update(report_summary={}))
    assert check_slides.slides(car, report, TODAY) == []
    report.status = 'pending'
    assert check_slides.slides(car, report, TODAY) == []


def test_the_worth_is_the_reports_own_figure(app, car):
    report = rewrite(_check(car), lambda d: d['report_details'].update(
        cartell_price_guide={'retail_valuation_good': 6400, 'trade_valuation_good': 4600}))
    worth = told(car, report)['worth']
    assert [(n['prefix'], n['value']) for n in worth['numbers']] == [('€', 6400), ('€', 4600)]
    assert worth['rows'][0] == {'label': 'New in 2007', 'value': '€60,000'}


def test_the_page_opens_them_once_for_a_new_check(app, car, admin):
    report = _check(car)
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'id="checkModal"' in page and 'data-greet="yes"' in page and f'data-seen="checkSlides{report.id}"' in page
    assert 'See It As Slides' in page and 'The Big Three Are Clear' in page and 'data-done="Full report"' in page
    report.date_added = datetime.utcnow() - timedelta(days=15)
    _db.session.commit()
    page = admin.get(f'/cars/{car.id}/reports/{report.id}').get_data(as_text=True)
    assert 'data-greet="no"' in page and 'See It As Slides' in page


def test_the_app_is_sent_the_same(app, car, admin, user):
    from garagesystem.api import report as layout
    from garagesystem.cars import reports
    report = _check(car)
    doc = layout.document(car, report, reports.KINDS['history_check'])
    assert doc['greet'] is True and doc['slides'] == check_slides.slides(car, report)
    report.date_added = datetime.utcnow() - timedelta(days=15)
    doc = layout.document(car, report, reports.KINDS['history_check'])
    assert doc['greet'] is False and doc['slides']
