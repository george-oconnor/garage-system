"""Finishing history checks in the background, and saying so (garagesystem/collect.py)."""
from datetime import datetime, timedelta

import pytest
import requests

from garagesystem import collect, db as _db, mail, payments, push, vouchers
from garagesystem.cars import reports
from garagesystem.models import CarReport, Purchase, ReportVoucher
from tests.test_apple import key  # noqa: F401
from tests.test_payments import buyer, shop  # noqa: F401
from tests.test_push import _phone, apns  # noqa: F401
from tests.test_reports import Answer, admin, api, car  # noqa: F401

NOW = datetime(2026, 12, 28, 12, 0)
WAIT = Answer({'success': True, 'result': {'status': 'Accepted'}}, 202)
DONE = Answer({'success': True, 'result': {'report_details': {'report_details': {'vehicle_identity': {'number_owners': 2}}}}})
NONE = Answer({'success': False, 'error': 'Vehicle not found'}, 404)


@pytest.fixture(autouse=True)
def address(app):
    app.config['SITE_URL'] = 'https://cars.example'


def _pending(user, car_id, age=timedelta(minutes=5), **more):
    report = CarReport(car_id=car_id, user_id=user.id, status='pending', mileage=80000, cost_cents=1440, raw_response='{"kept": 1}',
                       date_added=NOW - age, **{'kind': 'history_check', **more})
    _db.session.add(report)
    _db.session.commit()
    return report


def _sold(report, user):
    bought = Purchase(user_id=user.id, garage_id=user.garage.id, car_id=report.car_id, report_id=report.id, kind='history_check',
                      amount_cents=1999, status='delivered', stripe_payment_intent='pi_1')
    _db.session.add(bought)
    _db.session.commit()
    return bought


def test_a_finished_check_is_collected_and_its_buyer_told_once(app, buyer, api, apns):
    report = _pending(buyer, buyer.car_id)
    _phone(buyer)
    api['answers'] = [WAIT]
    assert collect.run(NOW) == {'asked': 1, 'ready': 0, 'failed': 0, 'told': 0}
    assert report.status == 'pending' and mail.outbox == [] and apns.got == []
    api['answers'] = [DONE]
    assert collect.run(NOW + timedelta(minutes=2)) == {'asked': 1, 'ready': 1, 'failed': 0, 'told': 1}
    assert (report.status, report.cost_cents, report.tell) == ('ready', 1440, None)
    # The same request as the order's, which is what makes it the same report
    assert api['calls'][0] == api['calls'][1] and api['calls'][0][1]['current_mileage'] == round(80000 / reports.MILES_TO_KM)
    [message] = mail.outbox
    link = f'https://cars.example/cars/{buyer.car_id}/reports/{report.id}'
    assert message['to'] == 'bea@example.com' and message['subject'].endswith('your History Check is ready')
    assert link in message['body'] and link in message['html'] and 'Nissan Juke (251D561) is ready' in message['body']
    [(_, payload, _)] = apns.got
    assert payload['aps']['alert'] == {'title': 'Your History Check is ready', 'body': 'Nissan Juke (251D561)'}
    assert (payload['car_id'], payload['report_id'], payload['name']) == (buyer.car_id, report.id, 'History Check')
    # Nothing more, however often it runs
    assert not any(collect.run(NOW + timedelta(minutes=4)).values()) and len(mail.outbox) == 1 and len(apns.got) == 1


def test_only_in_the_ways_they_want(app, buyer, api, apns):
    _phone(buyer)
    buyer.report_push = False
    first = _pending(buyer, buyer.car_id)
    api['answers'] = [DONE]
    assert collect.run(NOW)['told'] == 1 and apns.got == [] and len(mail.outbox) == 1
    buyer.report_push, buyer.report_emails = True, False
    second = _pending(buyer, buyer.car_id)
    api['answers'] = [DONE]
    assert collect.run(NOW)['told'] == 0 and len(apns.got) == 1 and len(mail.outbox) == 1
    assert (first.tell, second.tell) == (None, None)
    # One that couldn't be fetched is emailed all the same
    _pending(buyer, buyer.car_id)
    api['answers'] = [NONE]
    assert collect.run(NOW)['told'] == 1 and len(mail.outbox) == 2


def test_one_finished_while_its_page_is_open_needs_no_message(app, shop, buyer, api):
    report = _pending(buyer, buyer.car_id)
    report.date_added = datetime.utcnow()
    _db.session.commit()
    api['answers'] = [WAIT, WAIT]
    assert "send an email when it&#39;s ready" in shop.get(f'/cars/{buyer.car_id}/reports/{report.id}').get_data(as_text=True)
    api['answers'] = [DONE]
    shop.get(f'/cars/{buyer.car_id}/reports/{report.id}')
    assert _db.session.get(CarReport, report.id).status == 'ready'
    assert not any(collect.run().values()) and mail.outbox == []


def test_one_that_fails_is_refunded_and_said_so(app, buyer, api, apns, monkeypatch):
    refunds = []
    monkeypatch.setattr(payments, '_stripe', lambda *a, **k: refunds.append(a) or {})
    report = _pending(buyer, buyer.car_id)
    bought = _sold(report, buyer)
    _phone(buyer)
    api['answers'] = [NONE]
    assert collect.run(NOW) == {'asked': 1, 'ready': 0, 'failed': 1, 'told': 1}
    assert (report.status, report.cost_cents, bought.status, len(refunds)) == ('failed', 0, 'refunded', 1)
    assert "couldn't be fetched" in mail.outbox[0]['subject'] and 'refunded €19.99' in mail.outbox[0]['body']
    assert f'https://cars.example/cars/{buyer.car_id}\n' in mail.outbox[0]['body']
    assert 'report_id' not in apns.got[0][1] and 'refunded €19.99' in apns.got[0][1]['aps']['alert']['body']
    collect.run(NOW + timedelta(hours=1))
    assert len(refunds) == 1 and len(mail.outbox) == 1


def test_a_refund_missed_by_a_crash_is_made_on_the_next_run(app, buyer, api, monkeypatch):
    monkeypatch.setattr(payments, '_stripe', lambda *a, **k: {})
    report = _pending(buyer, buyer.car_id)
    bought = _sold(report, buyer)
    api['answers'] = [NONE]
    reports.check_again(report, waits=(), tell=True, now=NOW)       # ...and the job stops here
    assert bought.status == 'delivered'
    assert collect.run(NOW)['told'] == 1 and bought.status == 'refunded'


def test_a_free_one_that_fails_is_theirs_again(app, buyer, api):
    report = _pending(buyer, buyer.car_id)
    _db.session.add(ReportVoucher(user_id=buyer.id, kind='history_check', used_at=NOW, report_id=report.id))
    _db.session.commit()
    api['answers'] = [NONE]
    collect.run(NOW)
    assert vouchers.held(buyer, 'history_check') is not None and 'still yours to use' in mail.outbox[0]['body']


def test_past_its_time_it_is_given_up_and_never_ordered_again(app, shop, buyer, api, monkeypatch):
    monkeypatch.setattr(payments, '_stripe', lambda *a, **k: {})
    report = _pending(buyer, buyer.car_id, age=timedelta(days=2))
    bought = _sold(report, buyer)
    assert collect.run(NOW) == {'asked': 0, 'ready': 0, 'failed': 1, 'told': 1}
    assert api['calls'] == [] and bought.status == 'refunded'
    # The cost and what the provider did send are kept
    assert (report.status, report.cost_cents, report.raw_response) == ('failed', 1440, '{"kept": 1}')
    # Nor does opening its page order another
    late = _pending(buyer, buyer.car_id, age=timedelta(days=400))
    shop.get(f'/cars/{buyer.car_id}/reports/{late.id}')
    assert api['calls'] == [] and _db.session.get(CarReport, late.id).status == 'failed'


@pytest.mark.parametrize('trouble', [500, 503, 429, 402, 401, None])
def test_trouble_reaching_the_provider_does_not_lose_the_report(app, buyer, api, monkeypatch, trouble):
    report = _pending(buyer, buyer.car_id)
    if trouble is None:
        def down(*a, **k):
            raise requests.exceptions.ConnectionError()
        monkeypatch.setattr(reports.requests, 'get', down)
    else:
        api['answers'] = [Answer({'success': False, 'error': 'Not now'}, trouble)]
    assert collect.run(NOW) == {'asked': 1, 'ready': 0, 'failed': 0, 'told': 0}
    assert (report.status, report.cost_cents, report.raw_response) == ('pending', 1440, '{"kept": 1}') and mail.outbox == []


def test_an_order_that_cannot_reach_the_provider_still_fails(admin, car, api):
    api['answers'] = [Answer({'success': False, 'error': 'Down'}, 503)]
    admin.post(f'/cars/{car.id}/reports/order/history_check')
    assert (CarReport.query.one().status, CarReport.query.one().cost_cents) == ('failed', 0)


def test_it_asks_less_often_as_the_order_ages(app, buyer, api):
    report = _pending(buyer, buyer.car_id, age=timedelta(0))
    api['answers'] = [WAIT] * 2000
    now = NOW
    while now < NOW + timedelta(hours=23, minutes=48):
        collect.run(now)
        now += timedelta(minutes=2)
    assert report.status == 'pending' and 35 <= len(api['calls']) <= 50
    # Two runs at the same moment ask once
    before = len(api['calls'])
    assert not collect._take(report, report.asked_at) and len(api['calls']) == before


def test_an_email_that_will_not_go_is_tried_again_without_a_second_notification(app, buyer, api, apns, monkeypatch):
    report = _pending(buyer, buyer.car_id)
    _phone(buyer)
    api['answers'] = [DONE]
    monkeypatch.setattr(collect, 'send_email', lambda *a, **k: False)
    assert collect.run(NOW)['told'] == 0 and report.tell == 'email' and len(apns.got) == 1
    monkeypatch.undo()
    app.config['SITE_URL'] = 'https://cars.example'
    assert collect.run(NOW + timedelta(minutes=2))['told'] == 1 and report.tell is None
    # One that never goes is let drop after a day
    report.tell = 'email'
    _db.session.commit()
    monkeypatch.setattr(collect, 'send_email', lambda *a, **k: False)
    collect.run(NOW + timedelta(days=2))
    assert report.tell is None


def test_other_reports_and_deleted_accounts(app, buyer, api, monkeypatch):
    other = _pending(buyer, buyer.car_id, kind='valuation', age=timedelta(days=3))
    gone = _pending(buyer, buyer.car_id)
    gone.user_id = None
    _db.session.commit()
    api['answers'] = [DONE]
    assert collect.run(NOW) == {'asked': 1, 'ready': 1, 'failed': 0, 'told': 0}
    assert (other.status, gone.status, gone.tell) == ('pending', 'ready', None) and mail.outbox == []


def test_the_command_says_nothing_when_there_is_nothing_to_do(app, buyer, api):
    runner = app.test_cli_runner()
    assert runner.invoke(args=['collect-reports']).output == ''
    report = _pending(buyer, buyer.car_id)
    report.date_added = datetime.utcnow()
    _db.session.commit()
    api['answers'] = [DONE]
    assert '1 asked for, 1 ready, 0 failed, 1 told' in runner.invoke(args=['collect-reports']).output


@pytest.mark.parametrize('then', [503, None])
def test_an_order_they_accepted_survives_trouble_straight_after(admin, car, api, monkeypatch, then):
    answers = [WAIT] + ([Answer({'success': False}, then)] if then else [])

    def get(*a, **k):
        if not answers:
            raise requests.exceptions.ReadTimeout()
        return answers.pop(0)
    monkeypatch.setattr(reports.requests, 'get', get)
    admin.post(f'/cars/{car.id}/reports/order/history_check')
    assert (CarReport.query.one().status, CarReport.query.one().cost_cents) == ('pending', 1440)


def test_the_buyer_hears_when_somebody_else_opened_it_first(app, client, user, buyer, car, api):
    """client is the tester, whose garage this car is in; Bea ordered the report."""
    report = _pending(buyer, car.id)
    report.date_added = datetime.utcnow()
    _db.session.commit()
    api['answers'] = [DONE]
    client.get(f'/cars/{car.id}/reports/{report.id}')
    assert _db.session.get(CarReport, report.id).tell == 'all'
    assert collect.run()['told'] == 1 and mail.outbox[0]['to'] == 'bea@example.com'
