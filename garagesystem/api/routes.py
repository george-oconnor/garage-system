"""The routes of the app's data interface. See garagesystem/api/__init__.py."""
import os
from datetime import date as _date, datetime

from flask import current_app, g, jsonify, render_template, request, url_for
from flask_login import current_user

from garagesystem import db, limiter, memberships, payments, reminders, sharing, tiers, units, uploads
from garagesystem.account import delete_account, deletion_blocker
from garagesystem.api import ApiError, VERSION, api, shapes, sign_in
from garagesystem.cars.utils import change_reading, convert_mileage_to_km, first_reading
from garagesystem.cars.forms import FUEL_TYPES, TRANSMISSIONS
from garagesystem.models import (Car, CarReport, Device, EventLineItem, FuelLog, GarageInvite, MaintenanceSchedule,
                                 MileageLog, PART_STATUSES, ServiceEvent, StockItem, TASK_STATUSES, Task, TaskPart, User)
from garagesystem.shelf.forms import STOCK_CATEGORIES, STOCK_UNITS
from garagesystem.tenancy import (all_cars_query, current_garage, garage_id, get_car_or_404,
                                  get_event_or_404, get_fuel_log_or_404, get_line_item_or_404,
                                  get_mileage_log_or_404, get_part_or_404, get_stock_or_404, get_task,
                                  get_task_or_404, open_events_query, stock_query, tasks_query)

EVENT_TYPES = ('Service', 'Repair', 'Maintenance', 'NCT', 'Tax', 'Insurance', 'Inspection', 'Modification',
               'Purchase', 'Other')
# A receipt's photos are shrunk to this before they're kept.
RECEIPT_EDGE = 2000
RECEIPT_PAGES = 6


# ── Reading what the app sent ───────────────────────────────

def _sent():
    """The request's fields: a JSON body, or a form when a file comes too."""
    if request.is_json:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, 'invalid', "That isn't JSON.")
        return body
    return request.form.to_dict()


def _text(sent, name, limit, required=False):
    value = sent.get(name)
    value = value.strip() if isinstance(value, str) else ''
    if not value:
        if required:
            raise ApiError(400, 'missing', f'{name} is needed.', name)
        return None
    return value[:limit]


def _number(sent, name, kind=float, required=False, least=0, most=None):
    value = sent.get(name)
    if value is None or value == '':
        if required:
            raise ApiError(400, 'missing', f'{name} is needed.', name)
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        number = kind(float(value)) if kind is int else float(value)
    except (TypeError, ValueError):
        raise ApiError(400, 'invalid', f"{name} isn't a number.", name)
    if number != number or number < least or (most is not None and number > most):
        raise ApiError(400, 'invalid', f'{name} is out of range.', name)
    return number


def _day(sent, name, default=None, future=False):
    value = sent.get(name)
    if not value:
        return default
    try:
        found = _date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ApiError(400, 'invalid', f'{name} must be a date like 2026-12-25.', name)
    if not future and found > _date.today():
        raise ApiError(400, 'invalid', f"{name} can't be in the future.", name)
    return found


def _yes(sent, name, default=False):
    value = sent.get(name)
    if value is None or value == '':
        return default
    return value is True or str(value).lower() in ('1', 'true', 'yes', 'on')


def _km(sent, name='mileage', required=False, held=None):
    """An odometer reading in km, whichever unit it was typed in. `held` is the
    reading being changed: sent back as it was shown, it is kept to the km."""
    number = _number(sent, name, int, required=required, least=0, most=2_000_000)
    if number is None:
        return None
    unit = sent.get('unit') or 'km'
    if unit not in ('km', 'miles'):
        raise ApiError(400, 'invalid', 'unit must be km or miles.', 'unit')
    return convert_mileage_to_km(number, unit, held)


def _by_garage(sent, kind):
    """Whether a garage did the job. A receipt doesn't say so: it may be for
    the parts of a job someone did themself."""
    return (kind == 'NCT' or sent.get('done_by') == 'garage'
            or (sent.get('done_by') != 'me' and bool(_text(sent, 'garage_name', 200))))


def _raise_mileage(car, km):
    if km and (car.current_mileage is None or km > car.current_mileage):
        car.current_mileage = km


# ── Signing in and out ──────────────────────────────────────

def _login_key():
    sent = request.get_json(silent=True)
    email = sent.get('email') if isinstance(sent, dict) else ''
    return 'login:' + str(email or '').strip().lower()[:120]


@api.route('/status')
def status():
    return jsonify(name=current_app.config.get('APP_NAME', 'Too Many Cars'), api=VERSION)


@api.route('/login', methods=['POST'])
@limiter.limit('10 per minute; 60 per hour')
@limiter.limit('10 per 15 minutes', key_func=_login_key)
def login():
    from garagesystem.users.routes import _find_user, _password_matches
    from garagesystem.users.utils import send_verification_email
    sent = _sent()
    user = _find_user(sent.get('email') if isinstance(sent.get('email'), str) else '')
    if not _password_matches(user, str(sent.get('password') or '')):
        raise ApiError(401, 'wrong_login', "That email and password don't match.")
    if not user.is_verified:
        send_verification_email(user, from_app=True)
        db.session.commit()
        raise ApiError(403, 'unconfirmed', f'Confirm your email address first. We have sent the link to {user.email}.')
    device, key = sign_in(user, _text(sent, 'device_name', 100) or 'iPhone', _text(sent, 'device_model', 50),
                          _text(sent, 'app_version', 20))
    return jsonify(key=key, device=shapes.device(device, device), user=shapes.user(user),
                   garage=shapes.garage(user.garage, user) if user.garage else None), 201


# ── Before there is an account ──────────────────────────────
#
# The app's welcome starts where the front page does: with the car's plate.
# These do for it what the pages' plate box and sign-up form do, with the
# same limits and the same robot check, so the screens can be the app's own.

ROBOT = "We couldn't confirm you're not a robot. Try again."


def _sign_up_open():
    from garagesystem.users.utils import registration_open
    return registration_open()


def _lookups_open():
    from garagesystem.cars.lookup import visitor_lookups_open
    return _sign_up_open() and visitor_lookups_open()


def _robot_trouble(what, detail):
    """Trouble with the app's robot check, where it can be seen: the log and,
    as a warning, Sentry. Nothing crashes when the check fails, so nothing
    else would say that people in the app can't look a car up."""
    import re
    import sentry_sdk
    what = re.sub(r'[^a-z0-9 ,._:-]', '', str(what or '').lower())[:60] or 'unknown'
    detail = re.sub(r'[^a-z0-9 ,._:-]', '', str(detail or '').lower())[:120] or 'none'
    current_app.logger.warning(f"The app's robot check: {what} ({detail})")
    with sentry_sdk.new_scope() as scope:
        # One issue for each kind of trouble, however it is worded on the day.
        scope.fingerprint = ['app-robot-check', what, detail]
        scope.set_tag('robot_check', what)
        scope.set_extra('detail', detail)
        scope.set_extra('app', (request.headers.get('User-Agent') or '')[:200])
        sentry_sdk.capture_message(f"The app's robot check: {what} ({detail})", level='warning')


def _robot_passed(sent):
    from garagesystem.users.utils import turnstile_passed
    passed = turnstile_passed(sent.get('robot') if isinstance(sent.get('robot'), str) else '')
    if not passed:
        _robot_trouble('turned down', g.get('robot_said'))
    return passed


def _picture_for(data, raw=None):
    """A picture of a looked-up car, in the body the lookup's own answer
    (raw) gives it. A nicety: first_picture never raises."""
    from garagesystem.cars import photos
    if not (data and data.get('make') and data.get('model')):
        return None
    return photos.first_picture(data['make'], photos.sized(data['model'], data.get('variant')), data.get('year') or None, data.get('colour'),
                                body=photos.body_in(raw), same_age=True)


@api.route('/start')
def start():
    """What the welcome can offer: a look-up by plate, an account, and the
    page that holds the robot check when one is asked for."""
    from garagesystem.users.utils import turnstile_enabled
    return jsonify(sign_up=_sign_up_open(), lookup=_lookups_open(), reports=_visitor_reports(),
                   robot_check=url_for('api.robot_check', _external=True) if turnstile_enabled() else None)


def _visitor_reports():
    """The reports someone with no account can buy for a car they have
    looked up: paid for first, then an account made to read it (checks.py)."""
    from garagesystem import checks
    from garagesystem.cars import reports
    if not (_lookups_open() and checks.open_to(None)):
        return []
    kinds = [reports.KINDS[key] for key in (checks.KIND, checks.VALUATION) if key in reports.KINDS]
    return [{'key': kind.key, 'name': kind.name, 'about': kind.blurb, 'price': checks.price_cents(None, kind.key) / 100}
            for kind in kinds]


@api.route('/robot-check')
def robot_check():
    """The robot check on a page of its own, for the app to hold inside its
    own screens. It hands each answer to the app, and is otherwise empty."""
    from garagesystem.users.utils import turnstile_enabled
    if not turnstile_enabled():
        raise ApiError(404, 'not_found', "That isn't here.")
    return render_template('api/robot_check.html', site_key=current_app.config['TURNSTILE_SITE_KEY'])


@api.route('/robot-check/trouble', methods=['POST'])
@limiter.limit('6 per hour')
def robot_check_trouble():
    """The robot check's own page saying it has gone wrong inside the app: it
    gave no answer, or wouldn't run at all. It changes nothing; it is only
    passed on (_robot_trouble), a few times an hour from one address."""
    sent = request.get_json(silent=True)
    sent = sent if isinstance(sent, dict) else {}
    _robot_trouble(sent.get('what') or 'unknown', sent.get('error'))
    return '', 204


@api.route('/lookup', methods=['POST'])
@limiter.limit('30 per hour; 100 per day')
def lookup():
    """Look a car up for someone with no account, as the front page's plate
    box does (main.routes.visitor_lookup). Answers with as much of the car as
    a visitor is shown; found is false when there was nothing to show."""
    import re
    from garagesystem.cars.lookup import lookup_for_visitor, normalise_registration, visitor_teaser
    from garagesystem.users.utils import client_ip
    sent = _sent()
    if not _lookups_open():
        raise ApiError(403, 'closed', "Looking a car up isn't on offer just now.")
    reg = normalise_registration(sent.get('registration') if isinstance(sent.get('registration'), str) else '')
    if not re.fullmatch(r'[A-Z0-9]{3,12}', reg):
        raise ApiError(400, 'invalid', 'Enter your registration, like 12-D-12345.', 'registration')
    if not _robot_passed(sent):
        raise ApiError(403, 'robot', ROBOT)
    looked_up = lookup_for_visitor(reg, client_ip())
    return jsonify(car=shapes.visitor_car(visitor_teaser(reg), _picture_for(looked_up.data, looked_up.raw)))


@api.route('/lookup/picture/wrong', methods=['POST'])
@limiter.limit('10 per hour')
def lookup_wrong_picture():
    """Someone with no account says the stock photo of the car they looked
    up is the wrong car. Noted for an administrator; answers with a free
    picture to show instead, or none."""
    from garagesystem.cars import photos
    from garagesystem.cars.lookup import known
    sent = _sent()
    shown = sent.get('picture') if isinstance(sent.get('picture'), str) else ''
    if not photos.report(shown, photos.visitor()):
        raise ApiError(404, 'not_found', "That isn't a stock photo on show.")
    data = (known(sent.get('registration') if isinstance(sent.get('registration'), str) else '') or ({},))[0]
    free = photos.free_picture(data.get('make'), photos.sized(data.get('model'), data.get('variant')), data.get('year') or None, same_age=True)
    return jsonify(picture=free or None, stock_picture=False)


@api.route('/lookup/order', methods=['POST'])
@limiter.limit('20 per hour')
def lookup_order():
    """An address that opens a report's order page in the app's browser,
    for someone with no account and the car they have just looked up. Only
    for a car that was looked up a moment ago: nothing is looked up here."""
    from garagesystem import inapp
    from garagesystem.cars.lookup import known, normalise_registration, visitor_teaser
    sent = _sent()
    want = sent.get('report')
    if want not in [r['key'] for r in _visitor_reports()]:
        raise ApiError(404, 'not_found', "That isn't on offer just now.")
    reg = normalise_registration(sent.get('registration') if isinstance(sent.get('registration'), str) else '')
    found = known(reg) if reg else None
    if not found or not visitor_teaser(reg)['found']:
        raise ApiError(404, 'not_found', 'Look the car up first.', 'registration')
    token = None
    if sent.get('purchase_token'):
        token = inapp.keep_token(None, sent.get('purchase_token'))
        if token is None:
            raise ApiError(400, 'invalid', "That isn't a purchase token.", 'purchase_token')
    return jsonify(url=inapp.visitor_link(reg, _picture_for(found[0], found[1]), want, token), expires_in=inapp.LINK_LASTS)


@api.route('/register', methods=['POST'])
@limiter.limit('5 per hour; 20 per day')
def register():
    """A new account, as the sign-up page makes one (users.routes.register):
    the same rules for each field, the same robot check, and the same answer
    whether or not the address already has an account, so this can't be used
    to find out who does. The account is confirmed from an email, so nothing
    is signed in here; the email's link ends by opening the app again. registration is the car they looked up, which goes
    into their garage."""
    from werkzeug.datastructures import MultiDict
    from garagesystem import bcrypt
    from garagesystem.account import purge_stale_data
    from garagesystem import checks
    from garagesystem.cars.lookup import add_visitor_car, known
    from garagesystem.tenancy import create_user_with_garage
    from garagesystem.users.forms import RegisterForm
    from garagesystem.users.utils import send_already_registered_email, send_verification_email
    sent = _sent()
    if not _sign_up_open():
        raise ApiError(403, 'closed', 'Registration is not available.')
    password = sent.get('password') if isinstance(sent.get('password'), str) else ''
    form = RegisterForm(formdata=MultiDict({
        'first_name': _text(sent, 'first_name', 200) or '', 'last_name': _text(sent, 'last_name', 200) or '',
        'email': _text(sent, 'email', 200) or '', 'password': password, 'confirm_password': password,
    }), meta={'csrf': False})
    if not form.validate():
        for name in ('first_name', 'last_name', 'email', 'password'):
            if form[name].errors:
                raise ApiError(400, 'invalid', f'{form[name].label.text}: {form[name].errors[0]}', name)
        raise ApiError(400, 'invalid', "That can't be used to make an account.")
    km = checks.to_km(sent.get('mileage'), sent.get('unit'))      # what's on the clock, if they said
    if not _yes(sent, 'accept_terms'):
        raise ApiError(400, 'invalid', 'Agree to the terms and privacy policy to create an account.', 'accept_terms')
    if not _robot_passed(sent):
        raise ApiError(403, 'robot', ROBOT)

    purge_stale_data()   # housekeeping: unconfirmed accounts, old lookup records
    email = form.email.data.strip().lower()
    existing = User.query.filter(db.func.lower(User.email) == email).first()
    if existing:
        # The same answer as a new sign-up; the address's owner gets told by email.
        if existing.is_verified:
            send_already_registered_email(existing)
        else:
            send_verification_email(existing, from_app=True)
            db.session.commit()
    else:
        user = create_user_with_garage(form.first_name.data, email,
                                       bcrypt.generate_password_hash(password).decode('utf-8'),
                                       last_name=form.last_name.data)
        user.terms_accepted_at = datetime.utcnow()
        db.session.flush()
        registration = _text(sent, 'registration', 20)
        found = known(registration) if registration else None
        if found:
            # Only a car that was looked up a moment ago: the picture is found again here,
            # so the app can't hand in an address of its own.
            add_visitor_car(user, user.garage.id, registration, _picture_for(found[0], found[1]), km=km)
        send_verification_email(user, from_app=True)   # confirming hands them back to the app
        db.session.commit()
    return jsonify(email=email), 201


@api.route('/logout', methods=['POST'])
def logout():
    db.session.delete(g.device)
    db.session.commit()
    return '', 204


@api.route('/me')
def me():
    return jsonify(user=shapes.user(current_user), garage=shapes.garage(current_garage(), current_user),
                   device=shapes.device(g.device, g.device))


# ── This phone, and the others ──────────────────────────────

@api.route('/device', methods=['PUT'])
def this_device():
    """What the phone tells us about itself: its name, the app's version and
    where its notifications go. A blank push_token stops them."""
    sent = _sent()
    device = g.device
    if 'push_token' in sent:
        token = _text(sent, 'push_token', 200)
        if token:
            # A phone has one token; if an earlier sign-in on it still holds it, that one lets go.
            Device.query.filter(Device.push_token == token, Device.id != device.id).update({'push_token': None})
        device.push_token = token
        device.push_sandbox = _yes(sent, 'sandbox')
    if 'device_name' in sent:
        device.name = _text(sent, 'device_name', 100) or device.name
    if 'app_version' in sent:
        device.app_version = _text(sent, 'app_version', 20)
    db.session.commit()
    return jsonify(device=shapes.device(device, device))


@api.route('/device/test', methods=['POST'])
@limiter.limit('10 per hour')
def test_notification():
    """Send this phone a notification, to prove the whole chain works."""
    from garagesystem import push
    if not g.device.push_token:
        raise ApiError(409, 'no_token', "This phone hasn't said where its notifications go.")
    try:
        outcome = push.test(g.device)
    except push.PushError as e:
        current_app.logger.error(f'push test: {e}')
        outcome = 'failed'
    if outcome == 'off':
        raise ApiError(503, 'not_set_up', "The site can't send notifications yet.")
    if outcome != 'sent':
        raise ApiError(502, 'not_sent', "Apple didn't take it." if outcome == 'failed' else "Apple says this phone no longer takes them.")
    return jsonify(sent=True)


@api.route('/devices')
def devices():
    return jsonify(devices=[shapes.device(d, g.device) for d in current_user.devices])


@api.route('/devices/<int:device_id>', methods=['DELETE'])
def sign_device_out(device_id):
    device = Device.query.filter_by(id=device_id, user_id=current_user.id).first_or_404()
    db.session.delete(device)
    db.session.commit()
    return '', 204


# ── The garage ──────────────────────────────────────────────

@api.route('/garage')
def garage():
    """Everything the first screen shows: the cars, and what needs doing."""
    today = _date.today()
    place = current_garage()
    cars = sorted(place.cars, key=lambda c: (c.watching, c.id))
    attention = [dict(shapes.due({'key': i['key'], 'source': i['key'].split(':')[0], 'title': i['title'],
                                  'overdue': i['stage'] == 'overdue', 'due_soon': True, 'due_date': i['due_date'],
                                  'due_mileage': i['due_mileage'], 'first': i['first'], 'notes': i['notes']}, i['car'], today))
                 for i in reminders.garage_due_items(place, today)]
    return jsonify(garage=shapes.garage(place, current_user), cars=[shapes.car(c, today) for c in cars],
                   attention=attention, gifts=_gifts(cars), garages=_garages(place), can=CAN)


def _garages(place):
    """The garages this person can work in, and which one they are in now."""
    return [{'id': m.garage_id, 'name': m.garage.name, 'here': m.garage_id == place.id}
            for m in sharing.open_to(current_user)]


def _gifts(cars):
    """The free reports waiting for this person, and where each is had."""
    from garagesystem import vouchers
    from garagesystem.cars import norecord, reports
    nothing = {c.id: norecord.kinds_for(c) for c in cars}
    return [{'id': v.id, 'key': v.kind, 'name': reports.KINDS[v.kind].name, 'about': reports.KINDS[v.kind].blurb,
             'given': shapes.day(v.date_added.date()),
             'cars': [{'car_id': c.id, 'needs': (norecord.not_offered(reports.KINDS[v.kind]) if v.kind in nothing[c.id]
                                                   else reports.missing_for(c, reports.KINDS[v.kind])),
                       'path': f'/cars/{c.id}/reports/order/{v.kind}'} for c in cars]}
            for v in vouchers.waiting(current_user) if v.kind in reports.KINDS]


@api.route('/cars/<int:car_id>')
def car(car_id):
    return jsonify(car=shapes.car_in_full(get_car_or_404(car_id)))


# What the app can do on its own screens and no longer needs a page of the
# site for. /garage sends it, so an app can tell which calls are here.
CAN = ['account', 'board', 'cars', 'events', 'lines', 'order-watch', 'orders', 'papers', 'people', 'plan', 'plan-free', 'reports', 'watching']


# ── The people in the garage ────────────────────────────────
#
# What the Garage card on the Account page does (people.routes), under the
# same rules (garagesystem/sharing.py). Every answer is the whole of it as it
# now stands, so the app's screen has nothing to work out.

def _people():
    place = current_garage()
    owner = sharing.owns(current_user, place)
    return jsonify(
        garage=shapes.garage(place, current_user),
        people=[shapes.person(m, current_user) for m in place.members],
        invites=[{'id': i.id, 'email': i.email, 'sent': shapes.day(i.date_added.date())}
                 for i in sharing.waiting(place)] if owner else [],
        can_invite=sharing.can_invite(current_user, place),
        garages=_garages(place))


def _owned_garage():
    place = current_garage()
    if not sharing.owns(current_user, place):
        raise ApiError(403, 'not_allowed', "Only the garage's owner can do that.")
    return place


@api.route('/garage/people')
def people():
    return _people()


@api.route('/garage', methods=['PUT'])
def rename_garage():
    place = _owned_garage()
    place.name = ' '.join(_text(_sent(), 'name', 100, required=True).split())
    db.session.commit()
    return _people()


@api.route('/garage/invites', methods=['POST'])
@limiter.limit('10 per hour')
def invite_to_garage():
    place = _owned_garage()
    if not sharing.can_invite(current_user, place):
        raise ApiError(403, 'plan', "Your plan doesn't include sharing your garage.")
    _, problem = sharing.invite(place, _text(_sent(), 'email', 200, required=True), current_user)
    if problem:
        raise ApiError(409, 'not_invited', problem, 'email')
    return _people(), 201


@api.route('/garage/invites/<int:invite_id>', methods=['DELETE'])
def cancel_garage_invite(invite_id):
    found = GarageInvite.query.filter_by(id=invite_id, garage_id=_owned_garage().id, accepted_at=None).first_or_404()
    db.session.delete(found)
    db.session.commit()
    return _people()


@api.route('/garage/people/<int:user_id>', methods=['DELETE'])
def remove_from_garage(user_id):
    if sharing.remove(_owned_garage(), user_id) is None:
        raise ApiError(404, 'not_found', "They aren't in this garage.")
    return _people()


@api.route('/garage/leave', methods=['POST'])
def leave_garage():
    place = current_garage()
    if sharing.owns(current_user, place):
        raise ApiError(409, 'owner', "It's your garage, so you can't leave it.")
    sharing.remove(place, current_user.id)
    g.pop('garage', None)          # tenancy keeps it for the request: they are in their own now
    return _people()


@api.route('/garage/switch', methods=['POST'])
def switch_garage():
    """Work in another of their garages. It is one setting for the person, so the site follows it."""
    if not sharing.switch(db.session.get(User, current_user.id), _number(_sent(), 'id', int, required=True)):
        raise ApiError(404, 'not_found', "That isn't one of your garages.")
    return _people()


# ── Adding and changing a car ───────────────────────────────
#
# What the Add Car and Edit Car pages do (cars.routes), with the same fields
# and the same limits.

FUELS = [f for f, _ in FUEL_TYPES if f]
GEARBOXES = [t for t, _ in TRANSMISSIONS if t]


def _fill_car(found, sent):
    """The fields a car's form carries, onto the car. A plate another car in
    the garage has is turned away."""
    reg = _text(sent, 'registration', 20, required=True).upper()
    others = all_cars_query().filter(Car.registration == reg)
    if found.id is not None:
        others = others.filter(Car.id != found.id)
    if others.first() is not None:
        raise ApiError(409, 'taken', 'You already have a car with this registration.', 'registration')
    found.registration = reg
    found.make = _text(sent, 'make', 100, required=True)
    found.model = _text(sent, 'model', 100, required=True)
    found.variant = _text(sent, 'variant', 200)
    found.year = _number(sent, 'year', int, least=1880, most=_date.today().year + 1)
    found.color = _text(sent, 'colour', 50)
    vin = _text(sent, 'vin', 50)
    found.vin = vin.upper() if vin else None
    found.engine_size = _text(sent, 'engine_size', 20)
    # A car keeps a fuel or gearbox it already has, even one the list has since dropped.
    found.fuel_type = _one_of(sent, 'fuel_type', FUELS + [found.fuel_type or ''], None) or None
    found.transmission = _one_of(sent, 'transmission', GEARBOXES + [found.transmission or ''], None) or None
    found.purchase_date = _day(sent, 'bought')
    found.purchase_price = _number(sent, 'paid', most=100_000_000)
    found.purchase_mileage = _km(sent, 'bought_mileage', held=found.purchase_mileage)
    found.notes = _text(sent, 'notes', 5000)


@api.route('/cars/lookup', methods=['POST'])
@limiter.limit('30 per hour')
def look_up_car():
    """What the register holds for a plate, to start a new car from, as the
    Add Car page's first step does. It comes off the same allowance. A VIN is
    taken too, for a car the register doesn't know by its plate. `found` false
    is a plate to fill in by hand; `said` says why."""
    from garagesystem.cars import vin as vins
    from garagesystem.cars.lookup import (NOT_FOUND_MESSAGE, lookup_vehicle, lookup_vin, lookups_remaining,
                                          vin_lookup_available)
    from garagesystem.cars.status import tidy_caps
    from garagesystem.cars.utils import normalize_fuel_type, normalize_transmission, parse_irish_plate
    if not tiers.room_for_a_car():
        raise _no_room()
    reg = _text(_sent(), 'registration', 20, required=True).upper()
    by_vin = vins.looks_like(reg) and vin_lookup_available()
    parsed = {} if by_vin else parse_irish_plate(reg)
    result = lookup_vin(reg, current_user, garage_id()) if by_vin else lookup_vehicle(reg, current_user, garage_id())
    data = result.data or {}
    year = data.get('year') or parsed.get('year')
    try:
        year = int(year) if year else None
    except (TypeError, ValueError):
        year = None
    found = bool(data.get('make'))
    return jsonify(found=found, said=None if found else (result.error or NOT_FOUND_MESSAGE),
                   lookups_left=lookups_remaining(current_user),
                   # What a bigger plan gives, for someone who has used theirs up; null otherwise.
                   more_lookups=tiers.more_lookups(current_garage()) if result.source == 'limit' else None,
                   car={'registration': '' if by_vin else reg, 'make': tidy_caps(data.get('make')) or None,
                        'model': tidy_caps(data.get('model')) or None, 'variant': data.get('variant') or None,
                        'year': year,
                        'colour': data.get('colour') or None,
                        'fuel_type': normalize_fuel_type(data.get('fuel_type', '')) or None,
                        'engine_size': str(data.get('engine_size') or '') or None,
                        'transmission': normalize_transmission(data.get('transmission', '')) or None,
                        'vin': vins.tidy(reg) if by_vin else (data.get('vin') or None)})


def _no_room():
    tier = tiers.of(current_garage())
    cars = 'one car' if tier.cars == 1 else f'{tier.cars} cars'
    higher = tiers.next_up(tier)
    return ApiError(403, 'plan', f'{tier.name} covers {cars}.' + (f' {higher.name} is the next step up.' if higher else ''))


@api.route('/cars', methods=['POST'])
def add_car():
    """A new car, as the Add Car page makes one. `mileage` is what it reads
    today, and is kept as its first reading so that it counts beside the
    mileage it was bought at."""
    from garagesystem.cars import photos
    from garagesystem.cars.lookup import known
    from garagesystem.cars.routes import SERVICE_DEFAULT_KM, SERVICE_DEFAULT_MONTHS, _sync_purchase_mileage_log
    if not tiers.room_for_a_car():
        raise _no_room()
    sent = _sent()
    found = Car(garage_id=garage_id())
    _fill_car(found, sent)
    found.current_mileage = _km(sent)
    looked_up = known(found.registration)       # what the register said, if it was asked a moment ago
    found.lookup_data = looked_up[1] if looked_up else None
    found.image_url = photos.first_picture(found.make, photos.sized(found.model, found.variant), found.year, found.color,
                                           body=photos.body_in(found.lookup_data))
    found.image_until = photos.until_of(found.image_url)
    db.session.add(found)
    db.session.flush()
    _sync_purchase_mileage_log(found)
    first_reading(found, found.current_mileage)
    # Every car's schedule starts with its regular service (cars.routes.add_car_details).
    db.session.add(MaintenanceSchedule(car_id=found.id, name='Service', interval_km=SERVICE_DEFAULT_KM,
                                       interval_months=SERVICE_DEFAULT_MONTHS, is_service=True))
    db.session.commit()
    return jsonify(car=shapes.car_in_full(found)), 201


@api.route('/cars/watch', methods=['POST'])
@limiter.limit('30 per hour')
def watch_car():
    """Keep a car looked up a moment ago (/shop/plate) under the cars they
    are looking at, without buying a report on it. It takes none of the
    plan's room, and the look-up is already off the allowance. One already
    in the garage is answered as it is."""
    from garagesystem.cars.lookup import car_from, known, normalise_registration
    reg = normalise_registration(_text(_sent(), 'registration', 20, required=True))
    found = _car_with(reg)
    if found is not None:
        return jsonify(car=shapes.car_in_full(found))
    looked_up = known(reg)
    data, raw = looked_up or (None, None)
    if data:
        found = car_from(garage_id(), reg, data, raw, _picture_for(data, raw), watching=True)
    if found is None:
        raise ApiError(404, 'not_found', 'Look the car up again first.', 'registration')
    db.session.commit()
    return jsonify(car=shapes.car_in_full(found)), 201


@api.route('/cars/<int:car_id>/bought', methods=['POST'])
def bought_car(car_id):
    """A car they were looking at is now theirs, as "I bought it" on its page does it."""
    from garagesystem.cars.routes import now_theirs
    found = get_car_or_404(car_id)
    if found.watching:
        if not tiers.room_for_a_car():
            raise _no_room()
        now_theirs(found)
        db.session.commit()
        db.session.refresh(found)
    return jsonify(car=shapes.car_in_full(found))


@api.route('/cars/<int:car_id>', methods=['PUT'])
def change_car(car_id):
    """Replaces the car's own details, so every field is sent. `mileage` is
    the exception: left out, the reading the car has is kept."""
    from garagesystem.cars.routes import _sync_purchase_mileage_log
    from garagesystem.cars import photos
    from garagesystem.cars.status import tidy_caps
    from garagesystem.cars.utils import fetch_car_image
    found = get_car_or_404(car_id)
    sent = _sent()
    was = (tidy_caps(found.make), tidy_caps(found.model))       # as the app was sent them
    _fill_car(found, sent)
    if sent.get('mileage') not in (None, ''):
        change_reading(found, _km(sent, held=found.current_mileage))
    _sync_purchase_mileage_log(found)
    if (tidy_caps(found.make), tidy_caps(found.model)) != was or not found.image_url:
        found.image_url = fetch_car_image(found.make, photos.sized(found.model, found.variant), found.year)
        found.image_until = None
    found.date_modified = datetime.utcnow()
    db.session.commit()
    return jsonify(car=shapes.car_in_full(found))


@api.route('/cars/<int:car_id>/open', methods=['POST'])
def open_car(car_id):
    """Opens a car the plan doesn't cover, and locks one that is open in its place."""
    found, place = get_car_or_404(car_id), _owned_garage()
    if not tiers.locked(found):
        raise ApiError(409, 'open_already', 'This car is open already.')
    if not tiers.swap(found, get_car_or_404(_number(_sent(), 'instead_of', int, required=True, most=2 ** 31 - 1))):
        raise ApiError(409, 'chosen_already', "You've already chosen which car stays open.")
    return jsonify(car=shapes.car_in_full(found))


@api.route('/cars/<int:car_id>', methods=['DELETE'])
def delete_car(car_id):
    """The car and everything logged against it, as the car's page deletes it."""
    found = get_car_or_404(car_id)
    owner = found.garage_id
    files = [(uploads.CAR_IMAGES, found.image_custom)]
    for event in found.service_events:
        files += [(uploads.INVOICES, event.invoice_filename), (uploads.NCT_CERTS, event.nct_cert_filename),
                  (uploads.NCT_CERTS, event.certificate_filename)]
    db.session.delete(found)
    db.session.commit()
    for kind, filename in files:
        uploads.delete_upload(owner, kind, filename)
    return '', 204


# ── The reports a car holds ─────────────────────────────────

def _report_or_404(found, report_id):
    from garagesystem.cars import reports
    row = CarReport.query.filter_by(id=report_id, car_id=found.id).first()
    kind = reports.KINDS.get(row.kind) if row is not None else None
    if kind is None:
        raise ApiError(404, 'not_found', "That isn't here.")
    return row, kind


@api.route('/cars/<int:car_id>/reports/<int:report_id>')
def report(car_id, report_id):
    """One report, laid out for the app to draw (api.report). Asking does
    what opening the report's page does: one still being prepared is checked
    again, and one that has failed is refunded."""
    from garagesystem.api import report as layout
    from garagesystem.cars import cartell, reports
    found = get_car_or_404(car_id)
    row, kind = _report_or_404(found, report_id)
    refunded = None
    if row.status == 'pending' and reports.configured():
        reports.check_again(row, tell=row.user_id != current_user.id)
        if row.status == 'failed':
            bought = payments.report_failed(row)
            if bought is not None and bought.status == 'refunded':
                from garagesystem import analytics
                analytics.refunded(bought)
                refunded = bought
    if row.kind == 'history_check' and row.status == 'ready':
        cartell.ensure_page(row)
    return jsonify(report=layout.document(found, row, kind, refunded))


@api.route('/cars/<int:car_id>/reports', methods=['POST'])
@limiter.limit('30 per hour')
def order_on_credit(car_id):
    """Order a report on the site's own credit, as an administrator's button
    on the report's order page does (cars.order_report). It is ordered there
    and then, with no card. cost is what the app showed: if it has changed,
    nothing is ordered."""
    from garagesystem import vouchers
    from garagesystem.cars import norecord, reports
    from garagesystem.cars.utils import compute_car_insights
    found = get_car_or_404(car_id)
    if not current_user.is_admin:
        raise ApiError(404, 'not_found', "That isn't here.")
    sent = _sent()
    kind = reports.KINDS.get(sent.get('report') if isinstance(sent.get('report'), str) else '')
    if kind is None or kind not in reports.on_offer(current_user, found):
        raise ApiError(404, 'not_found', "That report can't be had for this car.", 'report')
    if vouchers.held(current_user, kind.key) is not None:
        raise ApiError(409, 'free', f'You have a free {kind.name} waiting. Use that instead.')
    if round((_number(sent, 'cost', required=True) or 0) * 100) != kind.cost_cents:
        raise ApiError(409, 'price', f'It now costs €{kind.cost_cents / 100:.2f}. Check it and try again.', 'cost')
    problem = reports.missing_for(found, kind)
    if problem:
        raise ApiError(409, 'needs', problem)
    row, error = reports.order(found, kind, current_user, annual_km=compute_car_insights(found).get('annual_mileage'))
    if row is None:
        raise ApiError(409, 'refused', error)
    if row.status == 'failed':
        why = norecord.why(kind, kind.key in norecord.kinds_for(found))
        raise ApiError(502, 'not_fetched', f'{norecord.sorry(kind)}. {why} The supplier said: {row.error}')
    return jsonify(report=row.id, status=row.status, path=f'/cars/{found.id}/reports/{row.id}'), 201


@api.route('/cars/<int:car_id>/reports/<int:report_id>/use', methods=['POST'])
def use_report(car_id, report_id):
    """Add a schedule report's items to the car's schedule, or a dealer
    history's visits to its events (cars.routes.use_report)."""
    from garagesystem.cars import reports
    found = get_car_or_404(car_id)
    row, _ = _report_or_404(found, report_id)
    if row.status != 'ready' or row.kind not in ('schedule', 'dealer_history'):
        raise ApiError(404, 'not_found', "That isn't here.")
    if row.kind == 'schedule':
        added, changed = reports.import_schedule(found, row)
        parts = [f"{added} {'item' if added == 1 else 'items'} added to the schedule" if added
                 else 'No new schedule items to add']
        if changed:
            parts.append("the regular service now follows the manufacturer's interval")
        said = ', and '.join(parts) + '.'
    else:
        added = reports.import_history(found, row)
        said = (f"{added} dealer {'service' if added == 1 else 'services'} added to the events." if added
                else 'Nothing to add: those dates already have a service.')
    return jsonify(said=said, car=shapes.car_in_full(found))


@api.route('/events')
def events():
    """Every car's events as one list, newest first: what was done across the
    garage. `limit` (100, at most 300) and `offset` page through it."""
    limit = min(max(request.args.get('limit', default=100, type=int) or 100, 1), 300)
    offset = max(request.args.get('offset', default=0, type=int) or 0, 0)
    found = open_events_query()
    rows = found.order_by(ServiceEvent.date.desc(), ServiceEvent.id.desc()).offset(offset).limit(limit).all()
    return jsonify(events=shapes.events(rows), in_all=found.count())


@api.route('/cars/<int:car_id>/picture')
def car_picture(car_id):
    found = get_car_or_404(car_id)
    if not found.image_custom:
        raise ApiError(404, 'not_found', "That car has no photo of its own.")
    return uploads.send_upload(found.garage_id, uploads.CAR_IMAGES, found.image_custom)


@api.route('/cars/<int:car_id>/picture', methods=['PUT', 'POST'])
def set_car_picture(car_id):
    found = get_car_or_404(car_id)
    upload = request.files.get('photo')
    extension = uploads.image_extension(upload) if upload and upload.filename else None
    if extension is None:
        raise ApiError(400, 'invalid', 'The photo must be a JPEG, PNG or WebP image.', 'photo')
    _room_for_uploads()
    old = found.image_custom
    found.image_custom = uploads.save_upload(upload, found.garage_id, uploads.CAR_IMAGES, f'car_{found.id}', extension)
    db.session.commit()
    if old:
        uploads.delete_upload(found.garage_id, uploads.CAR_IMAGES, old)
    return jsonify(car=shapes.car(found))


@api.route('/cars/<int:car_id>/picture/wrong', methods=['POST'])
def wrong_car_picture(car_id):
    """The stock photo on this car is the wrong car: it goes from the car at
    once for a free picture, and is noted for an administrator."""
    from garagesystem.cars import photos
    found = get_car_or_404(car_id)
    photos.report_on(found, photos.member(current_user))
    return jsonify(car=shapes.car(found))


# ── Logging ─────────────────────────────────────────────────

@api.route('/cars/<int:car_id>/mileage', methods=['POST'])
def add_mileage(car_id):
    found = get_car_or_404(car_id)
    sent = _sent()
    log = MileageLog(car_id=found.id, mileage=_km(sent, required=True), date=_day(sent, 'date', _date.today()),
                     notes=_text(sent, 'notes', 300))
    db.session.add(log)
    _raise_mileage(found, log.mileage)
    db.session.commit()
    return jsonify(reading=shapes.reading(log), car=shapes.car(found)), 201


@api.route('/cars/<int:car_id>/mileage/<int:log_id>', methods=['DELETE'])
def delete_mileage(car_id, log_id):
    log = get_mileage_log_or_404(car_id, log_id)
    if log.source_event_id or log.source_fuel_id or log.is_purchase_mileage:
        raise ApiError(409, 'linked', 'That reading belongs to an event or a fill-up. Remove that instead.')
    db.session.delete(log)
    db.session.commit()
    return '', 204


@api.route('/cars/<int:car_id>/fuel', methods=['POST'])
def add_fuel(car_id):
    from garagesystem.upkeep.routes import _sync_fuel_mileage_log
    found = get_car_or_404(car_id)
    sent = _sent()
    fuel = FuelLog(
        car_id=found.id, date=_day(sent, 'date', _date.today()), mileage=_km(sent),
        litres=_number(sent, 'litres', required=True, least=0.01, most=2000),
        total_cost=_number(sent, 'cost', most=100000), full_tank=_yes(sent, 'full_tank', True),
        station=_text(sent, 'station', 120), notes=_text(sent, 'notes', 300),
    )
    db.session.add(fuel)
    db.session.flush()
    _sync_fuel_mileage_log(found, fuel)
    _raise_mileage(found, fuel.mileage)
    db.session.commit()
    stats = shapes.compute_fuel_stats(found.ordered_fuel_logs)
    return jsonify(fill=shapes.fill(fuel, stats.get('per_log')), car=shapes.car(found)), 201


@api.route('/cars/<int:car_id>/fuel/<int:fuel_id>', methods=['DELETE'])
def delete_fuel(car_id, fuel_id):
    fuel = get_fuel_log_or_404(car_id, fuel_id)
    MileageLog.query.filter_by(source_fuel_id=fuel.id).delete()
    db.session.delete(fuel)
    db.session.commit()
    return '', 204


@api.route('/cars/<int:car_id>/events', methods=['POST'])
def add_event(car_id):
    """A job, a test or a renewal. Sent as a form when the receipt comes with
    it: one PDF, or up to six photos, each in a part named `receipt`. `job` is
    the whiteboard job this finishes: its parts go on the event."""
    from garagesystem.events.routes import (RENEWAL_TYPES, _complete_task_with_event, _set_schedule_items,
                                            _sync_mileage_log)
    found = get_car_or_404(car_id)
    sent = _sent()
    job = None
    if sent.get('job'):
        job = get_task(_number(sent, 'job', int, most=2 ** 31 - 1))
        if job is None or job.car_id != found.id:
            raise ApiError(400, 'invalid', "That job isn't on the whiteboard for this car.", 'job')
        if job.event_id:
            raise ApiError(400, 'invalid', 'That job has already been logged.', 'job')
    kind = sent.get('type') or 'Maintenance'
    if kind not in EVENT_TYPES:
        raise ApiError(400, 'invalid', 'type must be one of: ' + ', '.join(EVENT_TYPES) + '.', 'type')
    receipts = [f for f in request.files.getlist('receipt') if f and f.filename]
    by_garage = _by_garage(sent, kind)
    result = sent.get('result') if kind == 'NCT' else None
    if result not in (None, '', 'Pass', 'Fail'):
        raise ApiError(400, 'invalid', 'result must be Pass or Fail.', 'result')
    receipt = _receipt_pdf(receipts) if receipts else None      # checked before anything is saved
    event = ServiceEvent(
        car_id=found.id, title=_text(sent, 'title', 200, required=True), event_type=kind,
        provider_type='ThirdParty' if by_garage else 'Self', date=_day(sent, 'date', _date.today()),
        mileage_at_event=_km(sent), garage_name=_text(sent, 'garage_name', 200) if by_garage else None,
        garage_address=_text(sent, 'garage_address', 300) if by_garage else None,
        invoice_number=_text(sent, 'invoice_number', 100) if by_garage else None,
        notes=_text(sent, 'notes', 5000), total_cost_override=_number(sent, 'cost', most=1_000_000),
        nct_result=result or None,
        nct_next_due=_day(sent, 'next_due', future=True) if result == 'Pass' else None,
        expiry_date=_day(sent, 'expires', future=True) if kind in RENEWAL_TYPES else None,
    )
    ids = sent.get('schedule') if isinstance(sent.get('schedule'), list) else request.form.getlist('schedule')
    _set_schedule_items(event, found, [int(i) for i in ids if str(i).isdigit()])
    db.session.add(event)
    _raise_mileage(found, event.mileage_at_event)
    db.session.flush()
    _sync_mileage_log(found, event)
    if receipt is not None:
        event.invoice_filename = _keep_receipt(receipt, found.garage_id, event.id)
    short = _complete_task_with_event(job, event) if job else []
    db.session.commit()
    said = [f'Not enough on the shelf for: {", ".join(short)}. Nothing was taken off the shelf for it.'] if short else []
    return jsonify(event=shapes.event(event), car=shapes.car(found), said=said), 201


@api.route('/events/<int:event_id>', methods=['PUT'])
def change_event(event_id):
    """Replaces what an event says, so every field is sent, as add_event takes
    them. Its receipt and anything else kept with it stay as they are, apart
    from a test's papers when it stops being a test (events.routes.edit_event)."""
    from garagesystem.events.routes import RENEWAL_TYPES, _delete_nct_cert, _set_schedule_items, _sync_mileage_log
    event = get_event_or_404(event_id)
    found = event.car
    sent = _sent()
    kind = sent.get('type') or event.event_type
    if kind not in EVENT_TYPES:
        raise ApiError(400, 'invalid', 'type must be one of: ' + ', '.join(EVENT_TYPES) + '.', 'type')
    by_garage = _by_garage(sent, kind)
    result = sent.get('result') if kind == 'NCT' else None
    if result not in (None, '', 'Pass', 'Fail'):
        raise ApiError(400, 'invalid', 'result must be Pass or Fail.', 'result')
    event.title = _text(sent, 'title', 200, required=True)
    event.event_type = kind
    event.provider_type = 'ThirdParty' if by_garage else 'Self'
    event.date = _day(sent, 'date', event.date)
    event.mileage_at_event = _km(sent, held=event.mileage_at_event)
    event.garage_name = _text(sent, 'garage_name', 200) if by_garage else None
    if not by_garage:
        event.garage_address = event.invoice_number = None
    else:                           # an app from before these were sent leaves them out
        if 'garage_address' in sent:
            event.garage_address = _text(sent, 'garage_address', 300)
        if 'invoice_number' in sent:
            event.invoice_number = _text(sent, 'invoice_number', 100)
    event.notes = _text(sent, 'notes', 5000)
    if not event.line_items:        # itemised on the site: its lines are its cost
        event.total_cost_override = _number(sent, 'cost', most=1_000_000)
    event.nct_result = result or None
    event.nct_next_due = _day(sent, 'next_due', future=True) if result == 'Pass' else None
    gone = []                       # a test's papers, once it isn't a test or isn't a pass
    if kind != 'NCT':
        gone += [event.nct_cert_filename, event.certificate_filename]
        event.nct_cert_filename = event.certificate_filename = None
    elif result != 'Pass':
        gone.append(event.certificate_filename)
        event.certificate_filename = None
    event.expiry_date = _day(sent, 'expires', future=True) if kind in RENEWAL_TYPES else None
    ids = sent.get('schedule') if isinstance(sent.get('schedule'), list) else request.form.getlist('schedule')
    _set_schedule_items(event, found, [int(i) for i in ids if str(i).isdigit()])
    event.date_modified = datetime.utcnow()
    _raise_mileage(found, event.mileage_at_event)
    _sync_mileage_log(found, event)
    db.session.commit()
    for name in gone:
        if name:
            _delete_nct_cert(name)
    return jsonify(event=shapes.event(event), car=shapes.car(found))


@api.route('/events/<int:event_id>', methods=['DELETE'])
def delete_event(event_id):
    """The event, its reading, and the papers kept with it; anything it took
    from the shelf goes back (events.routes.delete_event)."""
    from garagesystem.events.routes import _delete_invoice, _delete_nct_cert, _return_stock
    event = get_event_or_404(event_id)
    papers = [event.nct_cert_filename, event.certificate_filename]
    receipt = event.invoice_filename
    MileageLog.query.filter_by(source_event_id=event.id).delete()
    for item in event.line_items:
        _return_stock(item)
    tasks_query().filter_by(event_id=event.id).update({'event_id': None})
    db.session.delete(event)
    db.session.commit()
    for name in papers:
        if name:
            _delete_nct_cert(name)
    if receipt:
        _delete_invoice(receipt)
    return '', 204


@api.route('/events/<int:event_id>/lines', methods=['POST'])
def add_line(event_id):
    """A part, labour or anything else on a job, taken off the shelf when
    `shelf_id` names an item there (events.routes.add_line_item)."""
    from garagesystem.events.forms import ITEM_TYPES
    from garagesystem.events.routes import _take_from_stock
    event = get_event_or_404(event_id)
    if not shapes.takes_lines(event):
        raise ApiError(400, 'invalid', "Parts can't be listed on a test, or on a job whose invoice gives its cost.")
    sent = _sent()
    kinds = [key for key, _ in ITEM_TYPES]
    kind = sent.get('kind') or 'Parts'
    if kind not in kinds:
        raise ApiError(400, 'invalid', 'kind must be one of: ' + ', '.join(kinds) + '.', 'kind')
    stock = None
    if sent.get('shelf_id'):
        stock = get_stock_or_404(_number(sent, 'shelf_id', int, most=2 ** 31 - 1))
    quantity = _number(sent, 'quantity', least=0.001, most=1_000_000)
    quantity = 1.0 if quantity is None else quantity
    cost = _number(sent, 'unit_cost', most=1_000_000)
    if cost is None:
        cost = (stock.unit_cost if stock else None) or 0
    item = EventLineItem(
        description=_text(sent, 'description', 300, required=stock is None) or stock.name, item_type=kind,
        part_number=_text(sent, 'part_number', 100) or (stock.part_number if stock else None), quantity=quantity,
        unit_cost=cost, shipping_cost=_number(sent, 'shipping', most=1_000_000) or 0)
    if stock is not None:
        if not _take_from_stock(stock, quantity):
            raise ApiError(400, 'not_enough', f'Only {stock.quantity:g} {stock.unit} of {stock.name} on the shelf.',
                           'quantity')
        item.stock_item_id = stock.id
    event.line_items.append(item)
    db.session.commit()
    return jsonify(event=shapes.event(event), car=shapes.car(event.car)), 201


@api.route('/events/<int:event_id>/lines/<int:line_id>', methods=['DELETE'])
def remove_line(event_id, line_id):
    """Take a line off a job. What came from the shelf goes back."""
    from garagesystem.events.routes import _return_stock
    item = get_line_item_or_404(event_id, line_id)
    event = item.event
    _return_stock(item)
    event.line_items.remove(item)
    db.session.commit()
    return jsonify(event=shapes.event(event), car=shapes.car(event.car))


@api.route('/events/<int:event_id>/receipt', methods=['PUT', 'POST'])
def set_receipt(event_id):
    """Add the receipt to an event already logged, or replace it."""
    event = get_event_or_404(event_id)
    receipts = [f for f in request.files.getlist('receipt') if f and f.filename]
    if not receipts:
        raise ApiError(400, 'missing', 'receipt is needed.', 'receipt')
    receipt = _receipt_pdf(receipts)
    old = event.invoice_filename
    event.invoice_filename = _keep_receipt(receipt, event.car.garage_id, event.id)
    db.session.commit()
    if old:
        uploads.delete_upload(event.car.garage_id, uploads.INVOICES, old)
    return jsonify(event=shapes.event(event))


@api.route('/events/<int:event_id>/files/<which>')
def event_file(event_id, which):
    event = get_event_or_404(event_id)
    kind, name = {
        'receipt': (uploads.INVOICES, event.invoice_filename),
        'test_report': (uploads.NCT_CERTS, event.nct_cert_filename),
        'certificate': (uploads.NCT_CERTS, event.certificate_filename),
    }.get(which, (None, None))
    if not name:
        raise ApiError(404, 'not_found', "That isn't here.")
    return uploads.send_upload(event.car.garage_id, kind, name)


def _test_paper(event_id, which):
    """The event, and the column that names this one of a test's papers."""
    event = get_event_or_404(event_id)
    column = {'test_report': 'nct_cert_filename', 'certificate': 'certificate_filename'}.get(which)
    if column is None:
        raise ApiError(404, 'not_found', "That isn't here.")
    return event, column


@api.route('/events/<int:event_id>/files/<which>', methods=['PUT', 'POST'])
def set_test_paper(event_id, which):
    """Add a test's report or certificate, or replace it, and log the odometer
    readings printed on it as the site does (events.routes.add_certificate).
    One PDF, or up to six photos, each in a part named `file`."""
    from garagesystem.cars import certs
    from garagesystem.events.routes import _delete_nct_cert
    event, column = _test_paper(event_id, which)
    if event.event_type != 'NCT':
        raise ApiError(400, 'invalid', 'Only a test has these papers.')
    if which == 'certificate' and event.nct_result != 'Pass':
        raise ApiError(400, 'invalid', 'Only a passed test has a certificate.')
    files = [f for f in request.files.getlist('file') if f and f.filename]
    if not files:
        raise ApiError(400, 'missing', 'file is needed.', 'file')
    pdf = _papers_pdf(files, 'file', 'document')
    old = getattr(event, column)
    setattr(event, column, _keep_pdf(pdf, event.car.garage_id, uploads.NCT_CERTS,
                                     f"{'cert' if which == 'certificate' else 'nct'}_{event.id}"))
    db.session.commit()
    if old:
        _delete_nct_cert(old)
    result = certs.read_into_history(event.car, event, getattr(event, column))
    said = [message for message, _ in certs.told(result)]
    if result is None:
        said.append("Couldn't find any dated odometer readings on that file.")
    db.session.commit()
    return jsonify(event=shapes.event(event), car=shapes.car(event.car), said=said)


@api.route('/events/<int:event_id>/files/<which>', methods=['DELETE'])
def remove_test_paper(event_id, which):
    """Take a test's report or certificate off it. Readings logged from it stay."""
    from garagesystem.events.routes import _delete_nct_cert
    event, column = _test_paper(event_id, which)
    old = getattr(event, column)
    if not old:
        raise ApiError(404, 'not_found', "That isn't here.")
    setattr(event, column, None)
    if which == 'test_report':
        event.certificate_in_report = False
    db.session.commit()
    _delete_nct_cert(old)
    return jsonify(event=shapes.event(event), car=shapes.car(event.car))


# ── Receipts and test papers ────────────────────────────────

def _room_for_uploads():
    """The same limit the pages keep: a garage's uploads stop at its plan's size."""
    if not tiers.enforced():
        return
    place = current_garage()
    tier = tiers.limits_for(current_user, place)
    if tiers.storage_used(place.id) >= tier.upload_mb * tiers.MB:
        size = f'{tier.upload_mb // 1024} GB' if tier.upload_mb >= 1024 else f'{tier.upload_mb} MB'
        raise ApiError(413, 'storage_full', f'Your uploads have reached the {size} that comes with {tier.name}.')


def _receipt_pdf(files):
    """Events keep their receipt as a PDF, which is what the pages and the
    History PDF expect."""
    return _papers_pdf(files, 'receipt', 'receipt')


def _papers_pdf(files, field, called):
    """What was sent as one PDF's bytes: the PDF itself, or its photos as pages."""
    import io
    _room_for_uploads()
    if len(files) == 1 and uploads.is_pdf(files[0]):
        return files[0].read()
    if len(files) > RECEIPT_PAGES:
        raise ApiError(400, 'invalid', f'A {called} can have up to {RECEIPT_PAGES} photos.', field)
    from PIL import Image, ImageOps, UnidentifiedImageError
    pages = []
    for upload in files:
        if uploads.image_extension(upload) is None:
            raise ApiError(400, 'invalid', f'A {called} is a PDF, or JPEG, PNG or WebP photos.', field)
        try:
            picture = ImageOps.exif_transpose(Image.open(upload.stream))
            picture.thumbnail((RECEIPT_EDGE, RECEIPT_EDGE))
            pages.append(picture.convert('RGB'))
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            raise ApiError(400, 'invalid', "One of those photos couldn't be read.", field)
    out = io.BytesIO()
    pages[0].save(out, 'PDF', save_all=True, append_images=pages[1:], resolution=150)
    return out.getvalue()


def _keep_receipt(pdf, garage_id, event_id):
    return _keep_pdf(pdf, garage_id, uploads.INVOICES, f'invoice_{event_id}')


def _keep_pdf(pdf, garage_id, kind, prefix):
    import uuid
    filename = f'{prefix}_{uuid.uuid4().hex[:12]}.pdf'
    path = uploads.upload_path(garage_id, kind, filename)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as out:
        out.write(pdf)
    return filename


# ── Selling ─────────────────────────────────────────────────

@api.route('/shop')
def shop():
    """What can be bought, and what has been. The app shows the list and
    opens each thing's own page on the site (web_link) to buy it."""
    from garagesystem import checks, vouchers
    from garagesystem.cars import reports
    place = current_garage()
    selling = payments.open_to(current_user)
    plans = []
    if memberships.open_to(current_user):
        now = tiers.of(place)
        plans = [{'key': t.key, 'name': t.name, 'month': t.month_cents / 100, 'year': t.year_cents / 100,
                  'cars': t.cars, 'current': t.key == now.key, 'includes': _includes(t)}
                 for t in tiers.TIERS.values() if t.month_cents]
    saving = tiers.saving(place) if selling else None
    on_sale = []
    if selling:
        for found in sorted(place.cars, key=lambda c: (c.watching, c.id)):
            for kind in reports.on_offer(current_user, found):
                price = reports.customer_price(kind, place)
                if price is None:
                    continue
                less = reports.price_on(kind, saving)
                if vouchers.held(current_user, kind.key) is not None:
                    price, less = 0, None
                have = reports.latest(found, kind.key)
                on_sale.append({
                    'car_id': found.id, 'key': kind.key, 'name': kind.name, 'about': kind.blurb, 'price': price / 100,
                    'plan_price': less / 100 if less else None,
                    # What it takes from the site's own credit, for an administrator (order_on_credit).
                    'site_cost': kind.cost_cents / 100 if current_user.is_admin else None,
                    'needs': reports.missing_for(found, kind),
                    # Asked for at the car's latest reading, so it is worth showing which.
                    'at_mileage': found.latest_mileage if kind.needs_mileage else None,
                    'needs_mileage': bool(kind.needs_mileage and not found.latest_mileage),
                    'have': f'/cars/{found.id}/reports/{have.id}' if have else None,
                    'path': f'/cars/{found.id}/reports/order/{kind.key}'})
    bought = []
    for row in payments.purchases_of(current_user):
        p = row['purchase']
        path = row['link'] or (f'/cars/{p.car_id}/reports/{p.report_id}' if p.car_id and p.report_id else None)
        bought.append({'id': p.id, 'name': row['name'], 'car_id': p.car_id, 'date': shapes.day(p.date_added.date()),
                       'price': p.amount_cents / 100, 'status': p.status, 'report_id': p.report_id,
                       'path': path if p.status == 'delivered' else None})
    # The site's Reports page lists the same (shop.garage_reports).
    kept = [{'id': r.id, 'car_id': found.id, 'key': r.kind, 'name': kind.name,
             'date': shapes.day(r.date_added.date()), 'mileage': r.mileage,
             'says': reports.headline(r) or None, 'status': r.status,
             # One whose answer is no longer held has nothing to open.
             'path': f'/cars/{found.id}/reports/{r.id}' if r.status in ('ready', 'pending') else None}
            for found, r, kind in reports.kept_by(place.cars)]
    # A History Check on any car by its plate, in the garage or not (shop.check).
    by_plate = None
    if checks.open_to(current_user):
        kind = checks.kind()
        by_plate = {'key': kind.key, 'name': kind.name, 'about': kind.blurb, 'price': checks.price_cents(place) / 100,
                    'path': '/check'}
    return jsonify(selling=bool(selling or plans), plans=plans, plans_path='/pricing', reports=on_sale, bought=bought,
                   kept=kept, by_plate=by_plate, saving=_saving(saving),
                   # An administrator can have a report on the site's own credit (order_on_credit).
                   site_credit=bool(selling and current_user.is_admin))


def _includes(tier):
    """The lines of a plan, saying which aren't done yet, as the pricing page does."""
    return [words if tiers.built(flag) else f'{words} (soon)' for words, flag in tier.includes]


def _saving(tier):
    """What a bigger plan takes off reports, for someone who isn't on it."""
    return {'plan': tier.name, 'percent': tier.report_discount, 'month': tier.month_cents / 100} if tier else None


def _plate_kinds(data, registration):
    """What can be bought by plate for a car that isn't in the garage, given
    what the register said of it. The reports asked for by VIN are among them
    when it gave one. Any the provider has already told this garage it has
    nothing for are left out."""
    from garagesystem import checks
    from garagesystem.cars import norecord, reports
    nothing = norecord.kinds_for_plate(current_garage(), registration, data.get('vin'))
    by_vin = [k.key for k in reports.KINDS.values() if k.needs == 'vin'] if (data.get('vin') or '').strip() else []
    return [key for key in (checks.KIND, checks.VALUATION, checks.FORECAST, *by_vin) if key not in nothing]


@api.route('/shop/plate', methods=['POST'])
@limiter.limit('30 per hour')
def shop_plate():
    """Look a car up by its plate to choose a report for it. It comes off
    the same allowance as adding a car; one looked up lately costs nothing.
    A car already in the garage is answered with its id: its own reports
    are in /shop. The car is shown as a visitor is shown it."""
    from garagesystem import checks
    from garagesystem.cars import reports
    from garagesystem.cars.lookup import (allowance, lookup_vehicle, lookups_remaining, normalise_registration,
                                          visitor_teaser)
    from garagesystem.shop.routes import PLATE
    if not checks.open_to(current_user):
        raise ApiError(404, 'not_found', "Reports aren't on sale just now.")
    reg = normalise_registration(_text(_sent(), 'registration', 20, required=True))
    if not PLATE.fullmatch(reg):
        raise ApiError(400, 'invalid', 'Enter a registration, like 12-D-12345.', 'registration')
    mine = _car_with(reg)
    if mine is not None:
        return jsonify(car_id=mine.id, car=None, reports=[], later=[], saving=None, lookups_left=lookups_remaining(current_user))
    place = current_garage()
    result = lookup_vehicle(reg, current_user, garage_id())
    if result.source == 'limit':
        most, days = allowance(current_user)
        used = (f"You've used the {most} plate lookups that come with {tiers.of(place).name}." if days is None
                else f"You've used your {most} plate lookups for the last {days} days.")
        more = tiers.more_lookups(place)
        # 'plan': a bigger one would help, so the app offers the plans.
        raise ApiError(403, 'plan' if more else 'lookups', f'{used} {more}' if more else used)
    teaser = visitor_teaser(reg)
    found = bool(result.data and teaser['found'])
    saving = tiers.saving(place)
    offered = []
    kinds = _plate_kinds(result.data, reg) if found else []
    for key in kinds:
        kind = reports.KINDS[key]
        if reports.customer_price(kind, place) is None:
            continue
        less = reports.price_on(kind, saving)
        offered.append({'key': key, 'name': kind.name, 'about': kind.blurb, 'price': checks.price_cents(place, key) / 100,
                        'plan_price': less / 100 if less else None, 'asks_distance': key == checks.FORECAST,
                        'needs_mileage': kind.needs_mileage})
    later = [kind.name for kind in reports.KINDS.values()
             if found and kind.needs == 'vin' and not (result.data.get('vin') or '').strip() and reports.customer_price(kind, place) is not None]
    return jsonify(car_id=None, car=shapes.visitor_car(teaser, _picture_for(result.data, result.raw) if found else None),
                   reports=offered, later=later, saving=_saving(saving), lookups_left=lookups_remaining(current_user))


def _car_with(reg):
    from garagesystem.cars.lookup import normalise_registration
    return next((c for c in all_cars_query() if normalise_registration(c.registration) == reg), None)


@api.route('/orders', methods=['POST'])
@limiter.limit('30 per hour')
def order():
    """Order a report from the app's own screen, which has already said what
    the site's order pages say (cars.order_report, shop.check). Nothing is
    charged here: it answers with an address that opens Stripe's page in the
    app's browser, signed in, and the order's id to ask about afterwards.

    For a car in the garage send car_id; for any other, registration (looked
    up a moment ago through /shop/plate), mileage and unit when the report
    needs a reading, and for a forecast annual. price is what the app showed: if it has changed, nothing
    is ordered. sheet: the app has a card form of its own, so it is given
    what that needs in place of the address, once the site has the key for it."""
    from garagesystem import checks, inapp, vouchers
    from garagesystem.cars import reports
    from garagesystem.cars.lookup import known, normalise_registration, visitor_teaser
    sent = _sent()
    if not payments.open_to(current_user):
        raise ApiError(404, 'not_found', "Reports aren't on sale just now.")
    place = current_garage()
    kind = reports.KINDS.get(sent.get('report') if isinstance(sent.get('report'), str) else '')
    price = reports.customer_price(kind, place) if kind is not None and reports.configured() else None
    if price is None:
        raise ApiError(404, 'not_found', "That report isn't on sale just now.", 'report')
    if not _yes(sent, 'agree'):
        raise ApiError(400, 'invalid', 'Agree to have it delivered straight away.', 'agree')
    if round((_number(sent, 'price', required=True) or 0) * 100) != price:
        raise ApiError(409, 'price', f'The price is now €{price / 100:.2f}. Check it and try again.', 'price')
    token = None
    if sent.get('purchase_token'):
        token = inapp.keep_token(current_user, sent.get('purchase_token'))
        if token is None:
            raise ApiError(400, 'invalid', "That isn't a purchase token.", 'purchase_token')

    car = None
    if sent.get('car_id') is not None:
        car = get_car_or_404(_number(sent, 'car_id', int, required=True))
    else:
        reg = normalise_registration(_text(sent, 'registration', 20, required=True))
        car = _car_with(reg)            # added since it was looked up: its own record is used
    if car is not None:
        if vouchers.held(current_user, kind.key) is not None:
            raise ApiError(409, 'free', f'You have a free {kind.name} waiting. Use that instead.')
        if kind not in reports.on_offer(current_user, car):
            raise ApiError(404, 'not_found', "That report isn't on sale for this car.", 'report')
        problem = reports.missing_for(car, kind)
        if problem:
            raise ApiError(409, 'needs', problem)
        purchase = payments.begin(car, kind, current_user, place, price)
    else:
        found = known(reg)
        if not found or not visitor_teaser(reg)['found']:
            raise ApiError(404, 'not_found', 'Look the car up again first.', 'registration')
        if kind.key not in _plate_kinds(found[0], reg):
            raise ApiError(404, 'not_found', 'That report needs the car to be in your garage.', 'report')
        # An app from before needs_mileage sends a reading whatever the report: it is kept.
        km = checks.to_km(sent.get('mileage'), sent.get('unit'))
        if km is None and (kind.needs_mileage or sent.get('mileage') not in (None, '')):
            raise ApiError(400, 'invalid', "Enter the car's mileage, in numbers.", 'mileage')
        annual = None
        if kind.key == checks.FORECAST:
            annual = checks.annual_km(sent.get('annual'), sent.get('unit'))
            if annual is None:
                raise ApiError(400, 'invalid', 'Enter how far the car is driven in a year, in numbers.', 'annual')
        purchase = checks.begin(reg, km, found[0], found[1], _picture_for(found[0], found[1]), current_user, place,
                                kind.key, annual, watching=True)
    # Bought in the app, though this request isn't its browser's (inapp.py).
    purchase.channel, purchase.apple_token_id = inapp.IOS, token.id if token else None
    db.session.commit()
    form_key = payments.publishable() if _yes(sent, 'sheet') else None
    try:
        if form_key:
            secret = payments.open_intent(purchase, kind, car, current_user)
            return jsonify(order=purchase.id, url=None, sheet={'key': form_key, 'secret': secret, 'email': current_user.email}), 201
        payments.checkout(purchase, kind, car, current_user,
                          return_url=url_for('app_pages.paid', purchase_id=purchase.id, _external=True),
                          cancel_url=url_for('app_pages.paid', purchase_id=purchase.id, _external=True))
    except payments.PaymentError as e:
        current_app.logger.error(f'purchase {purchase.id}: {e}')
        raise ApiError(502, 'payment', "Card payment isn't working just now. Nothing was charged.")
    return jsonify(order=purchase.id, expires_in=inapp.LINK_LASTS,
                   url=inapp.web_link(g.device, url_for('app_pages.pay', purchase_id=purchase.id), token)), 201


@api.route('/orders/<int:purchase_id>/cancel', methods=['POST'])
@limiter.limit('120 per hour')
def cancel_order(purchase_id):
    """The app's card form was closed without paying. Answers as
    order_status does: it may turn out to have been paid."""
    from garagesystem.models import Purchase
    purchase = Purchase.query.filter_by(id=purchase_id, user_id=current_user.id).first()
    if purchase is None:
        raise ApiError(404, 'not_found', "That order isn't here.")
    payments.give_up(purchase)
    return order_status(purchase_id)


@api.route('/orders/<int:purchase_id>')
@limiter.limit('1500 per hour')
def order_status(purchase_id):
    """How an order stands, once the app's browser has closed. Asks Stripe,
    as coming back from its page does, so it is right even when that page
    was shut before it could go anywhere. With ?watch=1 Stripe isn't asked:
    the app does that every couple of seconds while its page is open, to
    shut it as soon as the order is paid."""
    from garagesystem.cars import norecord, reports
    from garagesystem.models import Purchase
    from garagesystem.shop.routes import ask_stripe
    purchase = Purchase.query.filter_by(id=purchase_id, user_id=current_user.id).first()
    if purchase is None:
        raise ApiError(404, 'not_found', "That order isn't here.")
    if request.args.get('watch') != '1':
        ask_stripe(purchase)
    failed = purchase.status in ('refunded', 'refund_due')
    kind = reports.KINDS.get(purchase.kind)
    ready = purchase.status == 'delivered' and purchase.car_id and purchase.report_id
    return jsonify(order=purchase.id, status=purchase.status, car_id=purchase.car_id,
                   # Why there is no report, for one that was refunded, and whether to try again.
                   title=norecord.sorry(kind) if failed else None, why=norecord.why(kind, purchase.none_held) if failed else None,
                   money=norecord.money(purchase) if failed else None, again=not purchase.none_held if failed else None,
                   path=f'/cars/{purchase.car_id}/reports/{purchase.report_id}' if ready else None)


@api.route('/web-link', methods=['POST'])
@limiter.limit('120 per hour')
def web_link():
    """An address that opens a page of the site in the app's browser, signed
    in, once. Whatever is bought there counts as bought in the app, against
    the Apple purchase token the app sends along."""
    from garagesystem import inapp
    from garagesystem.users.utils import safe_next
    sent = _sent()
    path = safe_next(sent.get('path') if isinstance(sent.get('path'), str) else '', None)
    if path is None or path.startswith('/api/'):
        raise ApiError(400, 'invalid', 'path must be a page on this site, like /pricing.', 'path')
    if path == '/settings' and not current_user.is_admin:
        # Apps up to update 20.4 open this for "People and Settings". It is the site's own
        # settings now, for its administrator; a garage's are on the Account page.
        path = '/account'
    token = None
    if sent.get('purchase_token'):
        token = inapp.keep_token(current_user, sent.get('purchase_token'))
        if token is None:
            raise ApiError(400, 'invalid', "That isn't a purchase token.", 'purchase_token')
    return jsonify(url=inapp.web_link(g.device, path[:500], token), expires_in=inapp.LINK_LASTS)


# ── The garage's plan ───────────────────────────────────────
#
# Changing a membership on the app's own screen. Joining is still done on the
# site's pricing page. The sums are Stripe's (garagesystem/memberships.py).

def _loses(place, tier):
    """What a smaller plan would mean for this garage, in words."""
    if not tiers.enforced():
        return []
    said = []
    others = [m for m in place.members if m.role != 'owner']
    if others and tiers.of(place).members and not tier.members:
        who = (others[0].user.full_name or others[0].user.display_name if len(others) == 1
               else f'The {len(others)} people you share with')
        said.append(f"{who} won't be able to open your garage.")
    have = sum(1 for c in place.cars if not c.watching)
    # An administrator's cars are never locked, whatever the plan.
    if tiers.car_limit(place, tier) is not None and have > tier.cars:
        rest = have - tier.cars
        stay = 'One of your' if tier.cars == 1 else f'{tier.cars} of your'
        said.append(f"{stay} {have} cars {'stays' if tier.cars == 1 else 'stay'} open, and you can pick which, once. "
                    + ('The other is locked' if rest == 1 else f'The other {rest} are locked')
                    + ', with nothing deleted, until you move to a bigger plan.')
    return said


def _plan(place):
    member = memberships.has_membership(place)
    credit = memberships.credit(place) if member else None
    return jsonify(
        garage=shapes.garage(place, current_user), member=member, interval=place.sub_interval if member else None,
        late=member and place.sub_status == 'past_due', credit=credit / 100 if credit else None,
        plans=[{'key': t.key, 'name': t.name, 'month': t.month_cents / 100, 'year': t.year_cents / 100, 'cars': t.cars,
                'current': t.key == tiers.of(place).key, 'includes': _includes(t),
                'loses': _loses(place, t)}
               for t in tiers.TIERS.values()] if member or memberships.open_to(current_user) else [])


def _member_garage():
    place = _owned_garage()
    if not memberships.has_membership(place):
        raise ApiError(409, 'no_membership', "You don't have a membership to change.")
    return place


def _not_now(place, e):
    current_app.logger.error(f'plan of garage {place.id} (app): {e}')
    return ApiError(503, 'try_again', "That isn't working just now. Nothing has changed.")


@api.route('/membership')
@limiter.limit('120 per hour')
def membership():
    return _plan(_owned_garage())


@api.route('/membership/quote', methods=['POST'])
@limiter.limit('60 per hour')
def membership_quote():
    """What another plan would cost or credit today. Nothing is changed."""
    place, sent = _member_garage(), _sent()
    tier = tiers.TIERS.get(sent.get('plan') if isinstance(sent.get('plan'), str) else '')
    interval = sent.get('interval')
    if tier is None or not tier.month_cents:
        raise ApiError(400, 'invalid', "That isn't a plan.", 'plan')
    if interval not in ('month', 'year'):
        raise ApiError(400, 'invalid', 'interval must be month or year.', 'interval')
    try:
        found = memberships.quote(place, tier, interval)
    except memberships.NoChange as e:
        raise ApiError(409, 'no_change', str(e))
    except payments.PaymentError as e:
        raise _not_now(place, e)
    return jsonify(plan=tier.key, name=tier.name, interval=interval, price=memberships.cents(tier, interval) / 100,
                   charge=found['charge'] / 100, credit=found['credit'] / 100, renews=shapes.moment(found['renews']),
                   card=found['card'], loses=_loses(place, tier), ticket=found['ticket'],
                   path=f'/membership/switch/{tier.key}/{interval}')


@api.route('/membership/switch', methods=['POST'])
@limiter.limit('20 per hour')
def membership_switch():
    """Make the change a quote was for, at what it said or not at all."""
    from garagesystem import inapp
    place, sent = _member_garage(), _sent()
    token = None
    if sent.get('purchase_token'):
        token = inapp.keep_token(current_user, sent.get('purchase_token'))
        if token is None:
            raise ApiError(400, 'invalid', "That isn't a purchase token.", 'purchase_token')
    try:
        memberships.switch(place, _text(sent, 'ticket', 2000, required=True), token.id if token else None, in_app=True)
    except memberships.NoChange as e:
        raise ApiError(409, 'no_change', str(e))
    except payments.PaymentError as e:
        if e.status == 402:
            current_app.logger.warning(f'plan of garage {place.id} (app): {e}')
            raise ApiError(402, 'card', "Your bank didn't take the payment, so your plan hasn't changed.")
        current_app.logger.error(f'plan of garage {place.id} (app): {e}')
        # It may have gone through with only the answer lost: Stripe's webhook then says so.
        raise ApiError(503, 'unsure', "We didn't hear back from the bank. Check your plan before trying again.")
    return _plan(place)


@api.route('/membership/cancel', methods=['POST'])
@limiter.limit('20 per hour')
def membership_cancel():
    return _set_ending(True)


@api.route('/membership/keep', methods=['POST'])
@limiter.limit('20 per hour')
def membership_keep():
    return _set_ending(False)


@api.route('/membership/free', methods=['POST'])
@limiter.limit('20 per hour')
def membership_free():
    """Down to the free plan. One that is paid for is cancelled, as above; one that was given ends now."""
    place = _owned_garage()
    try:
        memberships.to_free(place)
    except memberships.NoChange as e:
        raise ApiError(409, 'no_change', str(e))
    except payments.PaymentError as e:
        raise _not_now(place, e)
    return _plan(place)


def _set_ending(ending):
    place = _member_garage()
    try:
        memberships.set_ending(place, ending)
    except payments.PaymentError as e:
        raise _not_now(place, e)
    return _plan(place)


# ── The shelf ───────────────────────────────────────────────

SHELF_CATEGORIES = [c for c, _ in STOCK_CATEGORIES]
SHELF_UNITS = [u for u, _ in STOCK_UNITS]


def _one_of(sent, name, allowed, default):
    value = sent.get(name)
    if value is None or value == '':
        return default
    if value not in allowed:
        raise ApiError(400, 'invalid', f'{name} must be one of: {", ".join(allowed)}.', name)
    return value


def _fill_shelf_item(item, sent):
    """The same fields, and the same limits, as the Shelf page's form."""
    before = item.quantity
    item.name = _text(sent, 'name', 200, required=True)
    item.category = _one_of(sent, 'category', SHELF_CATEGORIES, 'Other')
    item.part_number = _text(sent, 'part_number', 100)
    item.quantity = _number(sent, 'quantity', required=True, most=1_000_000)
    item.unit = _one_of(sent, 'unit', SHELF_UNITS, 'pcs')
    item.unit_cost = _number(sent, 'cost_each', most=100000)
    item.min_quantity = _number(sent, 'restock_at', most=1_000_000)
    item.location = _text(sent, 'location', 100)
    item.fits = _text(sent, 'fits', 200)
    item.notes = _text(sent, 'notes', 300)
    if before is None or item.quantity > before:
        item.last_restocked = datetime.utcnow()


@api.route('/shelf')
def shelf():
    """What's on the shelf, in the order the Shelf page lists it."""
    items = stock_query().order_by(StockItem.name).all()
    place = {c: n for n, c in enumerate(SHELF_CATEGORIES)}
    items.sort(key=lambda i: place.get(i.category, len(place)))
    return jsonify(items=[shapes.shelf_item(i) for i in items], categories=SHELF_CATEGORIES, units=SHELF_UNITS,
                   worth=round(sum((i.unit_cost or 0) * i.quantity for i in items), 2))


@api.route('/shelf', methods=['POST'])
def add_shelf_item():
    item = StockItem(garage_id=garage_id(), quantity=None)
    _fill_shelf_item(item, _sent())
    db.session.add(item)
    db.session.commit()
    return jsonify(item=shapes.shelf_item(item)), 201


@api.route('/shelf/<int:stock_id>')
def shelf_item(stock_id):
    """One item, with the last twenty jobs that took some of it."""
    item = get_stock_or_404(stock_id)
    used = (EventLineItem.query.filter_by(stock_item_id=item.id)
            .order_by(EventLineItem.date_added.desc()).limit(20).all())
    return jsonify(item=shapes.shelf_item(item), used=[shapes.shelf_use(line) for line in used])


@api.route('/shelf/<int:stock_id>', methods=['PUT'])
def change_shelf_item(stock_id):
    item = get_stock_or_404(stock_id)
    _fill_shelf_item(item, _sent())
    db.session.commit()
    return jsonify(item=shapes.shelf_item(item))


@api.route('/shelf/<int:stock_id>/adjust', methods=['POST'])
def adjust_shelf_item(stock_id):
    """One more or one fewer, as the page's + and - do. Never below nothing."""
    from garagesystem.shelf.routes import adjust_quantity
    item = get_stock_or_404(stock_id)
    by = _number(_sent(), 'by', required=True, least=-1_000_000, most=1_000_000)
    if by:
        adjust_quantity(item, by)
        db.session.commit()
    return jsonify(item=shapes.shelf_item(item))


@api.route('/shelf/<int:stock_id>', methods=['DELETE'])
def delete_shelf_item(stock_id):
    from garagesystem.shelf.routes import remove_item
    remove_item(get_stock_or_404(stock_id))
    db.session.commit()
    return '', 204


# ── The whiteboard ──────────────────────────────────────────
#
# What the whiteboard's pages do (board.routes), with the same limits.

JOB_PRIORITIES = ['normal', 'high', 'low']


@api.route('/board')
def whiteboard():
    """The whiteboard as its page shows it: what's to do, most pressing first,
    then what was done in the last two weeks."""
    from garagesystem.board.utils import jobs_on_board
    today = _date.today()
    to_do, _, done = jobs_on_board(today)
    return jsonify(jobs=[shapes.job(t, today) for t in to_do], done=[shapes.job(t, today) for t in done])


def _fill_job(task, sent):
    from garagesystem.board.utils import set_status
    title = _text(sent, 'title', 200, required=True)
    car = get_car_or_404(_number(sent, 'car_id', int, most=2 ** 31 - 1)) if sent.get('car_id') else None
    status = _one_of(sent, 'status', TASK_STATUSES, task.status or 'todo')
    priority = _one_of(sent, 'priority', JOB_PRIORITIES, 'normal')
    due_date, due_mileage = _day(sent, 'due_date', future=True), _km(sent, 'due_mileage', held=task.due_mileage)
    task.title, task.car_id, task.priority = title, car.id if car else None, priority
    task.due_date, task.due_mileage, task.notes = due_date, due_mileage, _text(sent, 'notes', 5000)
    set_status(task, status)


@api.route('/board/jobs', methods=['POST'])
def add_job():
    task = Task(garage_id=garage_id())
    _fill_job(task, _sent())
    db.session.add(task)
    db.session.commit()
    return jsonify(job=shapes.job(task)), 201


@api.route('/board/jobs/<int:job_id>', methods=['PUT'])
def change_job(job_id):
    """Replaces what the job says, apart from its parts."""
    task = get_task_or_404(job_id)
    _fill_job(task, _sent())
    db.session.commit()
    return jsonify(job=shapes.job(task))


@api.route('/board/jobs/<int:job_id>/done', methods=['POST'])
def finish_job(job_id):
    from garagesystem.board.utils import set_status
    task = get_task_or_404(job_id)
    set_status(task, 'done')
    db.session.commit()
    return jsonify(job=shapes.job(task))


@api.route('/board/jobs/<int:job_id>/reopen', methods=['POST'])
def reopen_job(job_id):
    """Put a finished job back on the list."""
    from garagesystem.board.utils import set_status
    task = get_task_or_404(job_id)
    if not task.is_open:
        set_status(task, 'todo')
    db.session.commit()
    return jsonify(job=shapes.job(task))


@api.route('/board/jobs/<int:job_id>', methods=['DELETE'])
def delete_job(job_id):
    """Rub a job off. A reminder stays away until the next time it's due."""
    from garagesystem.board.utils import rub_off
    rub_off(get_task_or_404(job_id))
    db.session.commit()
    return '', 204


@api.route('/board/wipe', methods=['POST'])
def wipe_board():
    """The eraser: the finished jobs come off now."""
    from garagesystem.board.utils import wipe_done_jobs
    wiped = wipe_done_jobs()
    db.session.commit()
    return jsonify(wiped=wiped)


@api.route('/board/jobs/<int:job_id>/parts', methods=['POST'])
def add_job_part(job_id):
    """A part the job needs. `shelf_id` takes it from the shelf, which fills in
    what is left out; it leaves the shelf when the job is logged."""
    from garagesystem.board.utils import change_part_status
    task, sent = get_task_or_404(job_id), _sent()
    stock = get_stock_or_404(_number(sent, 'shelf_id', int, most=2 ** 31 - 1)) if sent.get('shelf_id') else None
    quantity = _number(sent, 'quantity', least=0.001, most=1_000_000)
    cost = _number(sent, 'unit_cost', most=1_000_000)
    part = TaskPart(
        description=_text(sent, 'description', 300, required=stock is None) or stock.name,
        part_number=_text(sent, 'part_number', 100) or (stock.part_number if stock else None),
        quantity=1.0 if quantity is None else quantity,
        unit_cost=stock.unit_cost if cost is None and stock else cost,
        shipping_cost=_number(sent, 'shipping', most=1_000_000) or None,
        status='needed', stock_item_id=stock.id if stock else None)
    status = _one_of(sent, 'status', PART_STATUSES, 'arrived' if stock else 'needed')
    task.parts.append(part)
    said = [change_part_status(part, status)]
    if stock and stock.quantity < part.quantity:
        said.append(f'Only {stock.quantity:g} {stock.unit} of {stock.name} on the shelf.')
    db.session.commit()
    return jsonify(job=shapes.job(task), said=[s for s in said if s]), 201


@api.route('/board/parts/<int:part_id>', methods=['PUT'])
def change_job_part(part_id):
    """Replaces what the part says. Which shelf item it comes from stays."""
    from garagesystem.board.utils import change_part_status
    part, sent = get_part_or_404(part_id), _sent()
    description = _text(sent, 'description', 300, required=True)
    quantity = _number(sent, 'quantity', required=True, least=0.001, most=1_000_000)
    cost, shipping = _number(sent, 'unit_cost', most=1_000_000), _number(sent, 'shipping', most=1_000_000)
    status = _one_of(sent, 'status', PART_STATUSES, part.status)
    part.description, part.part_number = description, _text(sent, 'part_number', 100)
    part.quantity, part.unit_cost, part.shipping_cost = quantity, cost, shipping or None
    said = change_part_status(part, status)
    db.session.commit()
    return jsonify(job=shapes.job(part.task), said=[said] if said else [])


@api.route('/board/parts/<int:part_id>', methods=['DELETE'])
def remove_job_part(part_id):
    part = get_part_or_404(part_id)
    task = part.task
    task.parts.remove(part)
    db.session.commit()
    return jsonify(job=shapes.job(task))


# ── The account ─────────────────────────────────────────────

@api.route('/account/units', methods=['PUT'])
def set_units():
    """Kilometres or miles, L/100 km or mpg, as the Account page has them. The
    interface's own distances stay in km; what the site words for the app follows this."""
    sent = _sent()
    wrong = units.choose(current_user, sent.get('distance'), sent.get('economy'))
    if wrong:
        raise ApiError(400, 'invalid', f"That isn't one of the choices for {wrong}.", wrong)
    db.session.commit()
    return jsonify(user=shapes.user(current_user))


@api.route('/account/reminders', methods=['PUT'])
def set_reminder_emails():
    """Whether reminders are emailed, as the switch on the Account page has it."""
    sent = _sent()
    if not isinstance(sent.get('emails'), bool):
        raise ApiError(400, 'invalid', 'emails must be true or false.', 'emails')
    current_user.reminder_emails = sent['emails']
    db.session.commit()
    return jsonify(user=shapes.user(current_user))


@api.route('/account/notifications', methods=['PUT'])
def set_notifications():
    """What they are told of, and how: any of the switches in User.NOTICES,
    as {"push": {"gifts": false}}. Those left out stay as they are."""
    sent = _sent()
    changes = {}
    for how, kinds in User.NOTICES.items():
        asked = sent.get(how, {})
        if not isinstance(asked, dict):
            raise ApiError(400, 'invalid', f'{how} must be a set of switches.', how)
        for what, on in asked.items():
            if what not in kinds or not isinstance(on, bool):
                raise ApiError(400, 'invalid', f'{how} takes true or false for: {", ".join(kinds)}.', how)
            changes[kinds[what]] = on
    for column, on in changes.items():
        setattr(current_user, column, on)
    db.session.commit()
    return jsonify(user=shapes.user(current_user))


def _checked(form, names):
    """The Account page's own rules for a form, or what is wrong with the first field that breaks one."""
    if not form.validate():
        name = next((n for n in names if form[n].errors), None)
        raise ApiError(400, 'invalid', f'{form[name].label.text}: {form[name].errors[0]}' if name else "That can't be saved.", name)


@api.route('/account/name', methods=['PUT'])
@limiter.limit('30 per hour')
def change_my_name():
    from werkzeug.datastructures import MultiDict
    from garagesystem.users.forms import NameForm
    sent, names = _sent(), ('first_name', 'last_name')
    form = NameForm(formdata=MultiDict({n: _text(sent, n, 200) or '' for n in names}), meta={'csrf': False})
    _checked(form, names)
    current_user.first_name, current_user.last_name = form.first_name.data, form.last_name.data
    db.session.commit()
    return jsonify(user=shapes.user(current_user))


@api.route('/account/password', methods=['PUT'])
@limiter.limit('10 per hour')
def change_my_password():
    """As the Account page does it. Every other phone is signed out; this one stays."""
    from werkzeug.datastructures import MultiDict
    from garagesystem import bcrypt
    from garagesystem.api import sign_out_everywhere
    from garagesystem.users.forms import ChangePasswordForm
    from garagesystem.users.routes import _password_matches
    from garagesystem.users.utils import send_password_changed_email
    sent = _sent()
    now, new = (sent.get(n) if isinstance(sent.get(n), str) else '' for n in ('current', 'password'))
    form = ChangePasswordForm(formdata=MultiDict({'current_password': now, 'password': new, 'confirm_password': new}), meta={'csrf': False})
    _checked(form, ('current_password', 'password'))
    if not _password_matches(current_user, now):
        raise ApiError(403, 'wrong_password', "That isn't your current password.", 'current')
    current_user.password = bcrypt.generate_password_hash(new).decode('utf-8')
    sign_out_everywhere(current_user, but=g.device)
    db.session.commit()
    send_password_changed_email(current_user)
    return jsonify(user=shapes.user(current_user))


@api.route('/account', methods=['DELETE'])
@limiter.limit('10 per hour')
def delete_my_account():
    """Delete the account for good, as the Account page does. The password
    is asked for again."""
    from garagesystem.users.routes import _password_matches
    sent = _sent()
    blocker = deletion_blocker(current_user)
    if blocker:
        raise ApiError(409, 'cannot_delete', blocker)
    if not _password_matches(current_user, str(sent.get('password') or '')):
        raise ApiError(403, 'wrong_password', "That isn't your password.", 'password')
    user = db.session.get(User, current_user.id)
    try:
        for membership in user.memberships:
            if membership.role == 'owner':
                memberships.cancel_now(membership.garage)
    except payments.PaymentError as e:
        current_app.logger.error(f'account deletion (app): membership not cancelled: {e}')
        raise ApiError(503, 'try_again', "We couldn't cancel your membership just now, so nothing has been deleted.")
    delete_account(user)
    return '', 204


@api.route('/<path:nowhere>', methods=['GET', 'POST', 'PUT', 'DELETE'])
def nowhere(nowhere):
    raise ApiError(404, 'not_found', "That isn't here.")
