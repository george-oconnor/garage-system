"""Notifications on the phones signed in to the app.

A phone that has allowed notifications tells the site where they go
(Device.push_token, set through /api/v1/device). Each night the things that
have newly come due, or gone overdue, are sent to it through Apple's push
service, the same things the reminder emails are about, but kept track of
apart from them: turning the emails off doesn't stop the phone. Each kind has
a switch of its own in the app (User.NOTICES), under the phone's own setting.

Nothing is sent until the site is given a push key from the Apple developer
account:

    APPLE_TEAM_ID        the developer team's id
    APPLE_PUSH_KEY_ID    the id of a key with the push service enabled
    APPLE_PUSH_KEY_FILE  where that key's .p8 file is on the server
    APPLE_BUNDLE_ID      the app's bundle identifier
"""
import time
from datetime import date as _date

from flask import current_app

from garagesystem import db
from garagesystem.models import Device, Garage, ReminderSent

LIVE = 'https://api.push.apple.com'
SANDBOX = 'https://api.sandbox.push.apple.com'
# Apple wants its token reused, and refreshed no more than every 20 minutes and no less than hourly.
TOKEN_LASTS = 40 * 60
# More than this for one person in a night is said in one notification.
AT_MOST = 4
# What Apple says of a token that will never work again.
DEAD = ('BadDeviceToken', 'Unregistered', 'DeviceTokenNotForTopic')
TIMEOUT = 15

_token = {'value': None, 'made': 0, 'for': None}


class PushError(Exception):
    pass


def _setting(name):
    return (current_app.config.get(name) or '').strip()


def configured():
    return all(_setting(n) for n in ('APPLE_TEAM_ID', 'APPLE_PUSH_KEY_ID', 'APPLE_PUSH_KEY_FILE', 'APPLE_BUNDLE_ID'))


def bearer(now=None):
    """The token Apple's push service wants, kept for a while as it asks."""
    import jwt
    from garagesystem.apple import AppleError, read_key
    now = int(now or time.time())
    who = (_setting('APPLE_TEAM_ID'), _setting('APPLE_PUSH_KEY_ID'), _setting('APPLE_PUSH_KEY_FILE'))
    if _token['value'] and _token['for'] == who and now - _token['made'] < TOKEN_LASTS:
        return _token['value']
    try:
        value = jwt.encode({'iss': who[0], 'iat': now}, read_key(who[2]), algorithm='ES256', headers={'kid': who[1]})
    except AppleError as e:
        raise PushError(str(e))
    except (ValueError, TypeError, jwt.PyJWTError) as e:
        raise PushError(f"The push key isn't one that can sign: {e}")
    _token.update(value=value, made=now, **{'for': who})
    return value


def _client():
    import httpx
    return httpx.Client(http2=True, timeout=TIMEOUT)


def send(client, device, title, body, data=None):
    """One notification to one phone: 'sent', 'gone' (the phone no longer
    takes them: its token is dropped) or 'failed'. Raises PushError when
    Apple won't hear from us at all."""
    payload = {'aps': {'alert': {'title': title, 'body': body}, 'sound': 'default'}, **(data or {})}
    if data and data.get('car_id'):
        payload['aps']['thread-id'] = f"car-{data['car_id']}"
    try:
        answer = client.post(
            f'{SANDBOX if device.push_sandbox else LIVE}/3/device/{device.push_token}', json=payload,
            headers={'authorization': f'bearer {bearer()}', 'apns-topic': _setting('APPLE_BUNDLE_ID'),
                     'apns-push-type': 'alert', 'apns-priority': '10'})
    except Exception as e:           # httpx's own errors, whatever they are
        current_app.logger.warning(f'push to device {device.id}: {type(e).__name__}')
        return 'failed'
    if answer.status_code == 200:
        return 'sent'
    try:
        reason = (answer.json() or {}).get('reason') or ''
    except ValueError:
        reason = ''
    if answer.status_code == 410 or reason in DEAD:
        device.push_token = None
        db.session.commit()
        return 'gone'
    if answer.status_code == 403:
        raise PushError(f'Apple refused the push key ({reason or 403})')
    current_app.logger.warning(f'push to device {device.id}: {answer.status_code} {reason}')
    return 'failed'


def to_user(client, user, title, body, data=None):
    """To every phone of theirs that takes notifications. Returns how many got it."""
    reached = 0
    for device in Device.query.filter(Device.user_id == user.id, Device.push_token.isnot(None)).all():
        reached += send(client, device, title, body, data) == 'sent'
    return reached


def _words(item, today):
    from garagesystem.reminders import _car_name, _when
    return _car_name(item['car']), f"{item['title']}: {_when(item, today)}"


def send_due(today=None):
    """The nightly job. Returns counts: sent (notifications), people,
    failed, and skipped (why nothing was sent, if so)."""
    from garagesystem import sharing
    from garagesystem.reminders import garage_due_items
    today = today or _date.today()
    result = {'sent': 0, 'people': 0, 'failed': 0, 'skipped': None}
    if not Device.query.filter(Device.push_token.isnot(None)).count():
        result['skipped'] = 'no phone takes them yet'
        return result
    if not configured():
        result['skipped'] = "the site hasn't been given its push key"
        return result
    with _client() as client:
        try:
            for garage in Garage.query.order_by(Garage.id).all():
                people = [m.user for m in garage.members
                          if m.user is not None and m.user.is_verified and m.user.reminder_push and (m.role == 'owner' or sharing.included(garage))
                          and any(d.push_token for d in m.user.devices)]
                if not people:
                    continue
                try:
                    items = garage_due_items(garage, today)
                except Exception:
                    db.session.rollback()
                    result['failed'] += 1
                    current_app.logger.exception('push: could not work out what is due for garage %s', garage.id)
                    continue
                for user in people:
                    # Kept apart from the emails' own record by the "p-" in front of the stage.
                    already = {(r.source_key, r.stage) for r in ReminderSent.query.filter(
                        ReminderSent.user_id == user.id, ReminderSent.source_key.in_([i['key'] for i in items]))}
                    fresh = [i for i in items if (i['key'], 'p-' + i['stage']) not in already]
                    if not fresh:
                        continue
                    if len(fresh) > AT_MOST:
                        late = sum(1 for i in fresh if i['stage'] == 'overdue')
                        notes = [(f'{len(fresh)} things need attention',
                                  f'{late} overdue, {len(fresh) - late} coming up' if late else 'All coming up soon', {})]
                    else:
                        notes = [(*_words(i, today), {'car_id': i['car'].id, 'kind': i['key'].split(':')[0]}) for i in fresh]
                    reached = sum(to_user(client, user, title, body, data) for title, body, data in notes)
                    if not reached:
                        result['failed'] += 1
                        continue        # nothing recorded, so it's tried again tomorrow
                    for i in fresh:
                        db.session.add(ReminderSent(user_id=user.id, source_key=i['key'], stage='p-' + i['stage']))
                    db.session.commit()
                    result['sent'] += reached
                    result['people'] += 1
        except PushError as e:
            db.session.rollback()
            result['skipped'] = str(e)
            current_app.logger.error(f'push: {e}')
    return result


def test(device):
    """A notification to one phone, to prove the whole chain. Returns
    'sent', 'gone', 'failed', or 'off' when the site has no push key."""
    if not configured():
        return 'off'
    with _client() as client:
        return send(client, device, current_app.config.get('APP_NAME', 'Too Many Cars'), 'Notifications are working.')
