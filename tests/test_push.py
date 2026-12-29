"""Notifications on the phones signed in to the app (garagesystem/push.py)."""
from datetime import date, timedelta

import pytest

from garagesystem import db as _db, push
from garagesystem.api import sign_in
from garagesystem.models import Device, ReminderSent
from tests.factories import make_car, make_event
from tests.test_apple import key  # noqa: F401  (a signing key of our own making)

TODAY = date(2026, 12, 24)


class Apns:
    """Stands in for Apple's push service."""

    def __init__(self):
        self.got, self.answers = [], {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, json=None, headers=None):
        self.got.append((url, json, headers))
        status, reason = self.answers.get(url.rsplit('/', 1)[1], (200, ''))

        class Answer:
            status_code = status

            @staticmethod
            def json():
                return {'reason': reason}
        return Answer()


@pytest.fixture
def apns(app, key, monkeypatch):
    app.config.update(APPLE_TEAM_ID='TEAM1', APPLE_PUSH_KEY_ID='PUSHKEY', APPLE_PUSH_KEY_FILE=app.config['APPLE_KEY_FILE'])
    fake = Apns()
    monkeypatch.setattr(push, '_client', lambda: fake)
    monkeypatch.setitem(push._token, 'value', None)
    return fake


def _phone(user, token='aa' * 32, sandbox=False):
    device, key = sign_in(user, 'iPhone')
    device.push_token, device.push_sandbox = token, sandbox
    _db.session.commit()
    return device, {'Authorization': f'Bearer {key}'}


def _due(user):
    """A car with tax overdue and insurance coming up."""
    car = make_car(year=2025)          # too new to need a test, so only what is added here is due
    make_event(car, TODAY - timedelta(days=400), 'Tax', expiry_date=TODAY - timedelta(days=5))
    make_event(car, TODAY - timedelta(days=350), 'Insurance', expiry_date=TODAY + timedelta(days=10))
    _db.session.commit()
    return car


def test_what_is_newly_due_is_sent_once(app, user, apns):
    car = _due(user)
    _phone(user)
    assert push.send_due(TODAY) == {'sent': 2, 'people': 1, 'failed': 0, 'skipped': None}
    url, payload, headers = apns.got[0]
    assert url == f'{push.LIVE}/3/device/{"aa" * 32}'
    assert headers['apns-topic'] == 'ie.toomanycars.app' and headers['apns-push-type'] == 'alert'
    assert headers['authorization'].startswith('bearer ')
    assert payload['aps']['alert']['title'] == 'Skoda Octavia (201D12345)'
    assert 'was due' in payload['aps']['alert']['body'] and payload['car_id'] == car.id and payload['kind'] == 'tax'
    assert payload['aps']['thread-id'] == f'car-{car.id}'
    assert {r.stage for r in ReminderSent.query} == {'p-overdue', 'p-soon'}
    assert push.send_due(TODAY)['sent'] == 0 and len(apns.got) == 2            # not again the next night
    # The emails keep their own count: nothing here stops one going out.
    from garagesystem.reminders import send_reminders
    app.config['SITE_URL'] = 'https://example.test'
    assert send_reminders(TODAY)['items'] == 2


def test_turning_the_emails_off_does_not_stop_the_phone(app, user, apns):
    _due(user)
    _phone(user)
    user.reminder_emails = False
    _db.session.commit()
    assert push.send_due(TODAY)['sent'] == 2


def test_reminders_turned_off_in_the_app(app, user, apns):
    _phone(user)
    _due(user)
    user.reminder_push = False
    _db.session.commit()
    assert push.send_due(TODAY)['sent'] == 0 and apns.got == [] and user.reminder_emails
    user.reminder_push = True
    _db.session.commit()
    assert push.send_due(TODAY)['sent'] == 2


def test_a_lot_at_once_is_one_notification(app, user, apns):
    for n in range(3):
        car = make_car(registration=f'25{n}D1', year=2025)
        make_event(car, TODAY - timedelta(days=400), 'Tax', expiry_date=TODAY - timedelta(days=5))
        make_event(car, TODAY - timedelta(days=350), 'Insurance', expiry_date=TODAY + timedelta(days=10))
    _db.session.commit()
    _phone(user)
    assert push.send_due(TODAY)['sent'] == 1
    alert = apns.got[0][1]['aps']['alert']
    assert alert['title'] == '6 things need attention' and alert['body'] == '3 overdue, 3 coming up'
    assert ReminderSent.query.count() == 6


def test_a_phone_that_no_longer_takes_them_is_forgotten(app, user, apns):
    _due(user)
    gone, _ = _phone(user, 'bb' * 32)
    kept, _ = _phone(user, 'cc' * 32, sandbox=True)
    apns.answers['bb' * 32] = (410, 'Unregistered')
    assert push.send_due(TODAY)['sent'] == 2
    assert _db.session.get(Device, gone.id).push_token is None and _db.session.get(Device, kept.id).push_token
    assert any(url.startswith(push.SANDBOX) for url, _, _ in apns.got)          # a test build's go to the test service


def test_a_failure_is_tried_again_tomorrow(app, user, apns):
    _due(user)
    _phone(user)
    apns.answers['aa' * 32] = (503, 'ServiceUnavailable')
    assert push.send_due(TODAY) == {'sent': 0, 'people': 0, 'failed': 1, 'skipped': None}
    assert ReminderSent.query.count() == 0
    apns.answers.clear()
    assert push.send_due(TODAY)['sent'] == 2


def test_nothing_goes_without_a_key_or_a_phone(app, user, apns):
    _due(user)
    assert 'no phone' in push.send_due(TODAY)['skipped']
    _phone(user)
    app.config['APPLE_PUSH_KEY_ID'] = ''
    assert 'push key' in push.send_due(TODAY)['skipped'] and apns.got == []
    app.config['APPLE_PUSH_KEY_ID'] = 'PUSHKEY'
    apns.answers['aa' * 32] = (403, 'InvalidProviderToken')
    assert 'refused the push key' in push.send_due(TODAY)['skipped']
    assert ReminderSent.query.count() == 0


def test_apples_token_is_kept_for_a_while(app, apns):
    import jwt
    first = push.bearer(now=1_700_000_000)
    assert push.bearer(now=1_700_000_900) == first                              # reused
    assert push.bearer(now=1_700_000_000 + push.TOKEN_LASTS + 1) != first       # then made again
    assert jwt.get_unverified_header(first)['kid'] == 'PUSHKEY'
    assert jwt.decode(first, options={'verify_signature': False}) == {'iss': 'TEAM1', 'iat': 1_700_000_000}


def test_a_phone_can_ask_for_a_test_notification(app, user, apns):
    client = app.test_client()
    device, headers = _phone(user)
    assert client.post('/api/v1/device/test', headers=headers).json == {'sent': True}
    assert apns.got[0][1]['aps']['alert']['body'] == 'Notifications are working.'
    app.config['APPLE_TEAM_ID'] = ''
    r = client.post('/api/v1/device/test', headers=headers)
    assert r.status_code == 503 and r.json['error']['code'] == 'not_set_up'
    device.push_token = None
    _db.session.commit()
    assert client.post('/api/v1/device/test', headers=headers).status_code == 409
