"""Paid registration lookups, with a monthly allowance per account.

The lookup providers charge per call, so on a public site each account gets
VEHICLE_LOOKUPS_PER_MONTH of them in any 30 days. After that the add-car form
is filled in by hand (the free plate parser still gives year and county).
Site administrators aren't limited.

Every call is recorded in vehicle_lookup. A registration that was looked up
successfully in the last VEHICLE_LOOKUP_CACHE_DAYS is answered from that
record instead: no call, no charge to us, and nothing off the allowance.

The home page lets a visitor look their car up before they have an account
(lookup_for_visitor). That is paid for by the site to get people in the door,
so it has its own limits: VISITOR_PER_DAY for one visitor, and
VISITOR_LOOKUPS_PER_DAY for the whole site (0 switches it off). The car they
looked up is put in their garage when they sign up (add_visitor_car).
"""
import hashlib
import hmac
import json
from collections import namedtuple
from datetime import datetime, timedelta

from flask import current_app

from garagesystem import db
from garagesystem.cars.utils import lookup_vehicle_api
from garagesystem.models import VehicleLookup

ALLOWANCE_DAYS = 30
# Paid lookups one visitor without an account may make in a day.
VISITOR_PER_DAY = 2
# How long the car a visitor looked up waits to be added when they log in.
VISITOR_CAR_WAITS = timedelta(hours=2)

# data: the provider's details as a dict, or None. error: a message for the
# person, or ''. raw: the provider's response text. source: 'provider',
# 'cache', 'limit' (allowance used up) or 'off' (no provider configured).
LookupResult = namedtuple('LookupResult', 'data error raw source')

PLATE_CENTS = 18            # what One Auto charges for a plate looked up on the register

NOT_FOUND_MESSAGE = "We couldn't find details for that registration. Please fill them in below."


def normalise_registration(registration):
    return (registration or '').upper().replace('-', '').replace(' ', '').strip()


def provider_configured():
    cfg = current_app.config
    if cfg.get('VEHICLE_LOOKUP_PROVIDER') == 'vehicledataglobal':
        return bool(cfg.get('VEHICLEDATAGLOBAL_API_KEY'))
    if cfg.get('VEHICLE_LOOKUP_PROVIDER') == 'oneauto':
        return bool(cfg.get('ONEAUTOAPI_API_KEY'))
    return bool(cfg.get('VEHICLE_LOOKUP_USERNAME'))


def monthly_allowance():
    return int(current_app.config.get('VEHICLE_LOOKUPS_PER_MONTH', 3))


def allowance(user):
    """(how many paid lookups, in how many days) for this account; the days
    are None when the allowance is for the life of the account. Set by the
    garage's tier once tiers are enforced, by the site's setting before."""
    from garagesystem import tiers
    if tiers.enforced():
        tier = tiers.of(user.garage)
        return tier.lookups, tier.lookup_days
    return monthly_allowance(), ALLOWANCE_DAYS


def lookups_remaining(user, now=None):
    """How many paid lookups the user has left, or None for no limit."""
    if user.is_admin:
        return None
    most, days = allowance(user)
    if days is None:
        return max(0, most - (user.lookups_made or 0))
    since = (now or datetime.utcnow()) - timedelta(days=days)
    used = VehicleLookup.query.filter(
        VehicleLookup.user_id == user.id, VehicleLookup.charged.is_(True), VehicleLookup.date_added >= since,
    ).count()
    return max(0, most - used)


def used_up_message(user):
    from garagesystem import tiers
    most, days = allowance(user)
    if days is None:
        return (f"You've used the {most} automatic lookups that come with {tiers.of(user.garage).name}, "
                'so please fill in the details below.')
    return f"You've used your {most} automatic lookups for this month, so please fill in the details below."


def _cached(registration, now, at_least_days=0):
    days = max(int(current_app.config.get('VEHICLE_LOOKUP_CACHE_DAYS', 180)), at_least_days)
    return (VehicleLookup.query
            .filter(VehicleLookup.registration == registration, VehicleLookup.success.is_(True),
                    # Another provider's answer has different gaps (no colour, say)
                    VehicleLookup.provider == (current_app.config.get('VEHICLE_LOOKUP_PROVIDER') or 'regcheck'),
                    VehicleLookup.data_json.isnot(None), VehicleLookup.date_added >= now - timedelta(days=days))
            .order_by(VehicleLookup.date_added.desc()).first())


def lookup_vehicle(registration, user, garage_id, now=None):
    """Look a registration up for this user, from the cache if possible and
    within their allowance if not. Commits the record of a provider call."""
    now = now or datetime.utcnow()
    reg = normalise_registration(registration)
    if not reg or not provider_configured():
        return LookupResult(None, '', None, 'off')

    hit = _cached(reg, now)
    if hit:
        return LookupResult(_kept(hit), '', hit.raw_response, 'cache')

    if lookups_remaining(user, now) == 0:
        return LookupResult(None, used_up_message(user), None, 'limit')

    data, error, raw = lookup_vehicle_api(reg)
    # The provider answered (found or not found), so the call counts. A
    # timeout, a connection failure or an HTTP error from the provider is
    # our problem, not something to take off the person's allowance.
    answered = raw is not None and not (error or '').startswith('API returned HTTP')
    db.session.add(VehicleLookup(
        user_id=user.id, garage_id=garage_id, registration=reg,
        provider=current_app.config.get('VEHICLE_LOOKUP_PROVIDER') or 'regcheck',
        success=bool(data), charged=answered,
        data_json=json.dumps(data) if data else None, raw_response=raw if data else None,
        date_added=now,
    ))
    if answered:
        user.lookups_made = (user.lookups_made or 0) + 1
    db.session.commit()

    if not data and not user.is_admin:
        # Provider messages talk about API keys and Settings; not for the public.
        error = NOT_FOUND_MESSAGE
    return LookupResult(data, error or '', raw, 'provider')


# ── By VIN, for a car the register can't find by its plate ──

VIN_PROVIDER = 'oneauto-vin'


def vin_lookup_available():
    return bool(current_app.config.get('ONEAUTOAPI_API_KEY'))


def lookup_vin(vin, user, garage_id, now=None):
    """Name a car from its VIN, for someone adding one: an import still on
    its old plate, or a car too new for the register. Comes off the same
    allowance as a plate lookup, and is answered from the record the same
    way. The record keeps the VIN where a plate lookup keeps the plate."""
    from garagesystem.cars import vin as vins
    now = now or datetime.utcnow()
    number = vins.tidy(vin)
    if not vins.looks_like(number) or not vin_lookup_available():
        return LookupResult(None, '', None, 'off')
    days = int(current_app.config.get('VEHICLE_LOOKUP_CACHE_DAYS', 180))
    hit = (VehicleLookup.query
           .filter(VehicleLookup.registration == number, VehicleLookup.success.is_(True),
                   VehicleLookup.provider == VIN_PROVIDER, VehicleLookup.data_json.isnot(None),
                   VehicleLookup.date_added >= now - timedelta(days=days))
           .order_by(VehicleLookup.date_added.desc()).first())
    if hit:
        return LookupResult(_kept(hit), '', hit.raw_response, 'cache')
    if lookups_remaining(user, now) == 0:
        return LookupResult(None, used_up_message(user), None, 'limit')

    data, error, result = vins.decode(number)
    answered = bool(data) or error == 'nothing'      # an outage isn't taken off the allowance
    raw = json.dumps({'success': True, 'result': result}) if result else None
    db.session.add(VehicleLookup(
        user_id=user.id, garage_id=garage_id, registration=number, provider=VIN_PROVIDER,
        success=bool(data), charged=answered, data_json=json.dumps(data) if data else None,
        raw_response=raw, date_added=now))
    if answered:
        user.lookups_made = (user.lookups_made or 0) + 1
    db.session.commit()
    return LookupResult(data, '' if data else "We couldn't find a car with that VIN. Please fill in the details below.",
                        raw, 'provider')


# ── Visitors, before they have an account ───────────────────

def visitor_daily_cap():
    """Paid lookups the site will make for visitors in a day; 0 is off."""
    return max(int(current_app.config.get('VISITOR_LOOKUPS_PER_DAY', 0) or 0), 0)


def visitor_lookups_open():
    return provider_configured() and visitor_daily_cap() > 0


def visitor_key(ip):
    """A visitor's address, scrambled with the site's secret so the record
    can count their lookups without holding the address itself."""
    secret = str(current_app.config.get('SECRET_KEY') or '').encode()
    return hmac.new(secret, (ip or 'unknown').encode(), hashlib.sha256).hexdigest()[:32]


def visitor_lookups_today(now=None):
    since = (now or datetime.utcnow()) - timedelta(days=1)
    return VehicleLookup.query.filter(
        VehicleLookup.visitor_key.isnot(None), VehicleLookup.charged.is_(True), VehicleLookup.date_added >= since,
    ).count()


def lookup_for_visitor(registration, ip, now=None):
    """Look a registration up for someone with no account. From the cache if
    possible; otherwise a paid call, while this visitor and the site are both
    within the day's limits. source is 'limit' when either has run out."""
    now = now or datetime.utcnow()
    reg = normalise_registration(registration)
    if not reg or not visitor_lookups_open():
        return LookupResult(None, '', None, 'off')

    hit = _cached(reg, now)
    if hit:
        return LookupResult(_kept(hit), '', hit.raw_response, 'cache')

    key = visitor_key(ip)
    since = now - timedelta(days=1)
    mine = VehicleLookup.query.filter(
        VehicleLookup.visitor_key == key, VehicleLookup.charged.is_(True), VehicleLookup.date_added >= since,
    ).count()
    if mine >= VISITOR_PER_DAY or visitor_lookups_today(now) >= visitor_daily_cap():
        return LookupResult(None, '', None, 'limit')

    data, error, raw = lookup_vehicle_api(reg)
    answered = raw is not None and not (error or '').startswith('API returned HTTP')
    db.session.add(VehicleLookup(
        user_id=None, garage_id=None, visitor_key=key, registration=reg,
        provider=current_app.config.get('VEHICLE_LOOKUP_PROVIDER') or 'regcheck',
        success=bool(data), charged=answered,
        data_json=json.dumps(data) if data else None, raw_response=raw if data else None,
        date_added=now,
    ))
    db.session.commit()
    return LookupResult(data, '' if data else NOT_FOUND_MESSAGE, raw, 'provider')


def visitor_teaser(registration, now=None):
    """What a visitor is shown about the car they looked up: enough to see
    the lookup is real and the car is theirs, with the rest kept for when
    they have an account. The VIN, engine number, owner count and import
    status never appear here. Reads their lookup back from the record, for
    at least a day however short the cache is."""
    from garagesystem.cars.facts import _date
    from garagesystem.cars.status import tidy_caps
    from garagesystem.cars.utils import normalize_fuel_type, normalize_transmission, parse_irish_plate

    reg = normalise_registration(registration)
    plate = parse_irish_plate(reg)
    teaser = {
        'registration': reg, 'found': False, 'name': '', 'facts': [],
        'year': plate.get('year') if plate.get('parsed') else None,
        'county': plate.get('county') if plate.get('parsed') and not str(plate.get('county')).startswith('Unknown') else '',
    }
    hit = _cached(reg, now or datetime.utcnow(), at_least_days=1) if reg and provider_configured() else None
    if not hit:
        return teaser
    data = _kept(hit)
    try:
        raw = json.loads(hit.raw_response or '{}').get('result') or {}
    except (ValueError, AttributeError):
        raw = {}
    try:
        year = int(data.get('year') or 0) or teaser['year']
    except (TypeError, ValueError):
        year = teaser['year']
    make, model = tidy_caps((data.get('make') or '').strip()), tidy_caps((data.get('model') or '').strip())

    registered = _date(data.get('first_registration_date'))
    where = ' in '.join(x for x in (registered.strftime('%B %Y') if registered else '', teaser['county']) if x)
    fuel = normalize_fuel_type(data.get('fuel_type', ''))
    engine = data.get('engine_size') or ''
    if engine in ('0', '0.0'):
        engine = ''
    nct = _date(data.get('nct_due_date'))
    body = tidy_caps(str(raw.get('body_type_desc') or '').strip()) if isinstance(raw, dict) else ''
    facts = [
        ('Version', tidy_caps((data.get('variant') or '').strip())),
        ('Body', body),
        ('Colour', (data.get('colour') or '').title()),
        ('Engine', ' '.join(x for x in (f'{engine} litre' if engine else '', fuel.lower() if engine else fuel) if x)),
        ('Gearbox', normalize_transmission(data.get('transmission', ''))),
        ('First registered', where),
        ('NCT was due' if nct and nct < (now or datetime.utcnow()).date() else 'NCT due', nct.strftime('%B %Y') if nct else ''),
    ]
    teaser.update(found=True, year=year, name=' '.join(str(x) for x in (year, make, model) if x),
                  facts=[(label, value) for label, value in facts if value])
    return teaser


def waiting_car(session, now=None):
    """The car this browser looked up on the front page within the last
    while, as the session holds it, or None. Older than that it is left
    alone, so logging in days later doesn't add a forgotten lookup."""
    looked_up = session.get('visitor_car')
    if not looked_up or not looked_up.get('registration'):
        return None
    try:
        at = datetime.fromisoformat(looked_up.get('at') or '')
    except ValueError:
        return None
    return looked_up if (now or datetime.utcnow()) - at < VISITOR_CAR_WAITS else None


def _kept(hit):
    """The details a kept lookup found. Read through here so one kept
    before the model's name was made whole (cars.utils.whole_model) reads
    the same as one made now."""
    from garagesystem.cars.utils import whole_model
    data = json.loads(hit.data_json)
    if isinstance(data, dict) and data.get('model'):
        data['model'], data['variant'] = whole_model(data.get('model'), data.get('variant'))
    return data


def known(registration, now=None):
    """What a recent lookup of this registration found, as (details, the
    provider's raw answer), or None."""
    reg = normalise_registration(registration)
    hit = _cached(reg, now or datetime.utcnow(), at_least_days=1) if reg and provider_configured() else None
    if not hit:
        return None
    return _kept(hit), hit.raw_response


def car_from(garage_id, registration, data, raw=None, image_url=None, watching=False):
    """A new car in this garage, built from what a lookup found. None when
    the lookup doesn't say what the car is. watching: a car the garage is
    only looking at, which gets no service schedule. The caller commits."""
    from garagesystem.cars import photos
    from garagesystem.cars.routes import SERVICE_DEFAULT_KM, SERVICE_DEFAULT_MONTHS
    from garagesystem.cars.utils import normalize_fuel_type, normalize_transmission
    from garagesystem.models import Car, MaintenanceSchedule

    if not (data and data.get('make') and data.get('model')):
        return None
    try:
        year = int(data.get('year')) if data.get('year') else None
    except (TypeError, ValueError):
        year = None
    car = Car(
        garage_id=garage_id, registration=normalise_registration(registration),
        make=data['make'].strip(), model=data['model'].strip(),
        variant=(data.get('variant') or '').strip() or None, year=year, color=data.get('colour') or None,
        vin=(data.get('vin') or '').upper().strip() or None, engine_size=data.get('engine_size') or None,
        fuel_type=normalize_fuel_type(data.get('fuel_type', '')) or None,
        transmission=normalize_transmission(data.get('transmission', '')) or None,
        lookup_data=raw or None, image_url=image_url or None, image_until=photos.until_of(image_url), watching=watching,
    )
    db.session.add(car)
    db.session.flush()
    if not watching:
        db.session.add(MaintenanceSchedule(car_id=car.id, name='Service', interval_km=SERVICE_DEFAULT_KM,
                                           interval_months=SERVICE_DEFAULT_MONTHS, is_service=True))
    return car


def add_visitor_car(user, garage_id, registration, image_url=None, now=None):
    """Put the car a visitor looked up on the home page into the garage of
    the account they have just created, and make that lookup theirs (it is
    the first one off their allowance). Returns the car, or None when there
    is no lookup to build it from. The caller commits."""
    from garagesystem.cars.routes import SERVICE_DEFAULT_KM, SERVICE_DEFAULT_MONTHS
    from garagesystem.cars.utils import normalize_fuel_type, normalize_transmission
    from garagesystem.models import Car, MaintenanceSchedule

    reg = normalise_registration(registration)
    hit = _cached(reg, now or datetime.utcnow(), at_least_days=1) if reg and provider_configured() else None
    if not hit:
        return None
    car = car_from(garage_id, reg, _kept(hit), hit.raw_response, image_url)
    if car is None:
        return None
    if hit.user_id is None and hit.visitor_key:
        hit.user_id, hit.garage_id = user.id, garage_id
        user.lookups_made = (user.lookups_made or 0) + 1
    return car
