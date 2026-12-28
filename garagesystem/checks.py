"""Reports bought for a car that isn't in a garage yet: a History Check for
a car you might buy, and a Valuation bought from its public page.

The car isn't in your garage, and you may not have an account at all. Either
way the report is paid for first. For a History Check:

  with an account     pay, and the car appears under "Cars I'm Looking At"
                      with its check (hand_over)
  without one         pay (Stripe asks for the email), and the purchase is
                      held; a link goes to that email. Creating an account, or
                      logging in to one, collects it (claim): only then is the
                      check fetched, and refunded if it can't be.

A held purchase is found again by the link's token, by the same browser's
session, or by the email given to Stripe matching a confirmed account's.

A checked car is kept as a Car with watching set: its page and its report
work like any other car's, but it isn't one of the garage's own (tenancy.py).

A Valuation, with or without its forecast, works the same way for someone
with no account, with one difference: the car is taken to be their own, so it goes into their garage
as an ordinary car. Only if the garage has no room for another does it go
under "Cars I'm Looking At" instead.

Someone with an account can also buy either valuation by plate in the phone
app (api.routes.order), and the reports asked for by VIN when the register
gave one. They may only be thinking of buying the car, so it
goes under "Cars I'm Looking At" whatever the report.
"""
import json
import secrets
from datetime import date, datetime

from flask import current_app, url_for

from garagesystem import db, payments
from garagesystem.cars import reports
from garagesystem.cars.lookup import car_from, normalise_registration
from garagesystem.mail import send_email
from garagesystem.models import Car, Garage, MileageLog, Purchase, User

KIND = 'history_check'
VALUATION = 'valuation'
FORECAST = 'forecast'
OWN = (VALUATION, FORECAST)         # bought for the buyer's own car, from the valuation's page
MAX_ANNUAL_KM = 200_000
SESSION_KEY = 'check_token'
MAX_KM = 1_500_000


def kind():
    return reports.KINDS[KIND]


def open_to(user):
    """Whether this person, with an account or not, can buy one."""
    if not reports.configured():
        return False
    if getattr(user, 'is_authenticated', False):
        return payments.open_to(user)
    return payments.state() == 'open'


def price_cents(garage=None, kind_key=KIND):
    return reports.customer_price(reports.KINDS[kind_key], garage)


def collect_url(purchase, **more):
    """Where a paid-for report is collected: the address Stripe returns to,
    and the link in the email."""
    endpoint = 'shop.check_result' if purchase.kind == KIND else 'shop.collect'
    return url_for(endpoint, token=purchase.token, **more)


def to_km(mileage, unit):
    """The reading typed in, in km. None if it isn't a sensible reading."""
    try:
        reading = int(str(mileage).replace(',', '').replace(' ', ''))
    except (TypeError, ValueError):
        return None
    km = round(reading * reports.MILES_TO_KM) if unit == 'miles' else reading
    return km if 0 < km <= MAX_KM else None


def annual_km(distance, unit):
    """How far the car is driven in a year, as typed in, in km. None if it isn't sensible."""
    km = to_km(distance, unit)
    return km if km is not None and km <= MAX_ANNUAL_KM else None


def stated_annual_km(purchase):
    """The yearly distance the buyer gave for a forecast, if they gave one."""
    try:
        return int(json.loads(purchase.details or '{}').get('annual_km') or 0) or None
    except (TypeError, ValueError):
        return None


def begin(registration, mileage_km, data, raw=None, image=None, user=None, garage=None, kind_key=KIND, annual=None,
          watching=False):
    """Record what is about to be paid for. Nothing has been charged yet.
    annual: the km a year a forecast is to be worked out at. watching: the car
    isn't the buyer's own, whatever the report, so it is only looked at."""
    purchase = Purchase(
        user_id=user.id if user is not None else None, garage_id=garage.id if garage is not None else None,
        kind=kind_key, amount_cents=price_cents(garage, kind_key), live=not payments.test_mode(), agreed_at=datetime.utcnow(),
        registration=normalise_registration(registration), mileage=mileage_km, token=secrets.token_urlsafe(32),
        details=json.dumps({'data': data, 'raw': raw, 'image': image, 'annual_km': annual, 'watching': watching}))
    db.session.add(purchase)
    db.session.commit()
    return purchase


def paid(purchase, session, now):
    """Stripe says it is paid (called once, by payments.settle). Fetch it for
    the account that bought it, or hold it until there is one."""
    email = ((session.get('customer_details') or {}).get('email') or session.get('customer_email') or '').strip().lower()
    purchase.email = email[:120] or None
    user = db.session.get(User, purchase.user_id) if purchase.user_id else None
    if user is not None:
        db.session.commit()
        return hand_over(purchase, user, now)
    purchase.status, purchase.user_id, purchase.garage_id = 'held', None, None
    db.session.commit()
    try:
        send_link(purchase)
    except Exception:
        current_app.logger.exception(f'purchase {purchase.id}: the link to collect it was not sent')
    return purchase


def send_link(purchase):
    """Email the way back to a held report, in case the browser is closed."""
    if not purchase.email:
        return False
    name = current_app.config.get('APP_NAME', 'Too Many Cars')
    link = collect_url(purchase, _external=True)
    what = reports.KINDS[purchase.kind].name if purchase.kind in reports.KINDS else 'report'
    return send_email(purchase.email, f'{name}: your {what} for {purchase.registration}', (
        f'Thanks for buying a {what} for {purchase.registration}.\n\n'
        f'It is paid for and waiting. Create your free {name} account, or log in, to read it:\n{link}\n\n'
        'Keep this email: the link is how you get back to it.\n'
    ), link=(f'Read your {what}', link))


def waiting_for(user, session=None):
    """A held check this person can collect: the one this browser paid for,
    or one paid for with their (confirmed) email address. None if there isn't one."""
    token = (session or {}).get(SESSION_KEY)
    held = Purchase.query.filter(Purchase.status == 'held', Purchase.live.is_(not payments.test_mode()))
    purchase = held.filter(Purchase.token == token).first() if token else None
    if purchase is None and getattr(user, 'is_verified', False) and user.email:
        purchase = held.filter(db.func.lower(Purchase.email) == user.email.lower()).order_by(Purchase.id.desc()).first()
    return purchase


def claim(purchase, user, now=None):
    """Collect a held check for this account: fetch it into their garage.
    Only one caller gets to; the rest find it already taken."""
    now = now or datetime.utcnow()
    taken = Purchase.query.filter(Purchase.id == purchase.id, Purchase.status == 'held').update(
        # paid_at is when it was taken to be fetched: payments.settle leaves
        # alone one taken in the last few minutes.
        {'status': 'paid', 'paid_at': now, 'user_id': user.id}, synchronize_session=False)
    db.session.commit()
    db.session.refresh(purchase)
    if taken:
        hand_over(purchase, user, now)
    return purchase


def _room_in(garage, user):
    """Whether this garage can take another car of its own on its plan."""
    from garagesystem import tiers
    limit = tiers.limits_for(user, garage).cars
    return limit is None or Car.query.filter_by(garage_id=garage.id, watching=False).count() < limit


def hand_over(purchase, user, now):
    """Put the car in the garage and fetch its report, or give the money
    back. A checked car goes under "Cars I'm Looking At"; a valued one is
    taken to be their own, unless the garage has no room for another."""
    garage = (db.session.get(Garage, purchase.garage_id) if purchase.garage_id else None) or user.garage
    if garage is None:
        return payments.refund(purchase, 'There is no garage to put it in.')
    reg = normalise_registration(purchase.registration)
    car = next((c for c in garage.cars if normalise_registration(c.registration) == reg), None)
    made = car is None
    if made:
        try:
            found = json.loads(purchase.details or '{}')
        except ValueError:
            found = {}
        car = car_from(garage.id, reg, found.get('data'), found.get('raw'), found.get('image'),
                       watching=purchase.kind == KIND or bool(found.get('watching')) or not _room_in(garage, user))
        if car is None:
            return payments.refund(purchase, 'The car could not be identified.')
    # A check's reading is the advert's, kept only for a car that has none. A valuation's is the
    # owner's own, so it is kept whenever it moves the car on.
    newer = purchase.kind != KIND and (purchase.mileage or 0) > (car.latest_mileage or 0)
    if purchase.mileage and (made or not car.latest_mileage or newer):
        db.session.add(MileageLog(car_id=car.id, mileage=purchase.mileage, date=date.today(),
                                  notes='As advertised' if car.watching else None))
    purchase.user_id, purchase.garage_id, purchase.car_id = user.id, garage.id, car.id
    db.session.commit()
    db.session.refresh(car)
    payments._deliver(purchase, now)
    if made and car.watching and purchase.status in ('refunded', 'refund_due'):
        # Nothing came of it: don't leave an empty car behind. (Their own car stays: it is in their garage now.)
        gone = db.session.get(Car, car.id)
        if gone is not None and all(r.status == 'failed' for r in gone.reports):
            db.session.delete(gone)
            db.session.commit()
    return purchase
