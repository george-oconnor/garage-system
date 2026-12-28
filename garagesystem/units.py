"""Kilometres or miles, L/100 km or mpg: how each person has asked to be shown
distances and fuel economy (their account page).

Everything is stored in km and in litres per 100 km, and this only words it, so
changing the setting changes no record. Whoever is signed in is asked for their
units; a visitor gets km. A job with nobody signed in, such as the reminder
emails, says whose units it wants with `using(user)`.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from flask import has_request_context

KM_PER_MILE = 1.609344
MPG_PER_L100 = 282.481     # miles per imperial gallon = 282.481 / (litres per 100 km)

# What each setting can be: (stored as, as the app is told it, its name)
DISTANCES = (('km', 'km', 'Kilometres (km)'), ('mi', 'miles', 'Miles (mi)'))
ECONOMIES = (('l100', 'l_per_100km', 'L/100 km'), ('mpg', 'mpg', 'mpg'))

_someone = ContextVar('units_of', default=None)


@contextmanager
def using(user):
    """Word distances for this person, whoever is signed in."""
    token = _someone.set(user)
    try:
        yield
    finally:
        _someone.reset(token)


def _person():
    someone = _someone.get()
    if someone is not None:
        return someone
    if not has_request_context():
        return None
    from flask_login import current_user
    return current_user if current_user.is_authenticated else None


def distance_unit():
    """'km' or 'mi': the label, and what the site's forms call it."""
    return 'mi' if getattr(_person(), 'distance_unit', None) == 'mi' else 'km'


def economy_unit():
    """'l100' or 'mpg'."""
    return 'mpg' if getattr(_person(), 'economy_unit', None) == 'mpg' else 'l100'


def in_miles():
    return distance_unit() == 'mi'


def word():
    """'km' or 'miles', as the order forms and the app name them."""
    return 'miles' if in_miles() else 'km'


# ── Showing ─────────────────────────────────────────────────

def number(km):
    """A distance in the person's unit, as a whole number."""
    if km is None:
        return None
    return round(km / KM_PER_MILE) if in_miles() else round(km)


def dist(km):
    """'80,000 km' or '49,710 mi'. Nothing for no reading."""
    return '' if km is None else f'{number(km):,} {distance_unit()}'


def neat(km):
    """A typical service interval, as someone would say it: 15,000 km, or 9,500 miles
    rather than 9,321. Returns the km to keep."""
    if km is None or not in_miles():
        return km
    return round(max(round(km / KM_PER_MILE / 500), 1) * 500 * KM_PER_MILE)


def factor():
    """What to multiply km by, for the charts."""
    return 1 / KM_PER_MILE if in_miles() else 1


def per_distance(cost_per_km):
    """A cost per km as one per mile, for someone who uses miles."""
    if cost_per_km is None:
        return None
    return cost_per_km * KM_PER_MILE if in_miles() else cost_per_km


def economy_label(electric=False):
    """An electric car's fill-ups are in kWh, so it has units of its own."""
    if economy_unit() == 'mpg':
        return 'mi/kWh' if electric else 'mpg'
    return 'kWh/100km' if electric else 'L/100km'


def economy_number(per_100km, electric=False):
    """Litres (or kWh) per 100 km in the person's unit, to one decimal place."""
    if not per_100km:
        return ''
    if economy_unit() == 'mpg':
        return f'{100 / per_100km / KM_PER_MILE if electric else MPG_PER_L100 / per_100km:.1f}'
    return f'{per_100km:.1f}'


def economy(per_100km, electric=False):
    """'6.2 L/100km' or '45.6 mpg'."""
    return f'{economy_number(per_100km, electric)} {economy_label(electric)}' if per_100km else ''


# ── Taking in ───────────────────────────────────────────────

def to_km(value, unit, held=None):
    """A distance typed in either unit, in km. `held` is what is stored already: a
    reading in km shown in miles and sent back untouched would otherwise come back up
    to a km out, and count as a change."""
    if value is None or unit not in ('mi', 'miles'):
        return value
    if held is not None and round(held / KM_PER_MILE) == value:
        return held
    return round(value * KM_PER_MILE)


def show_in(field, unit_field, km):
    """Put a stored distance in a form, in the person's unit."""
    field.data, unit_field.data = number(km), distance_unit()


# ── The setting ─────────────────────────────────────────────

def told(user):
    """The setting as the app is sent it."""
    return {'distance': next((app for key, app, _ in DISTANCES if key == user.distance_unit), 'km'),
            'economy': next((app for key, app, _ in ECONOMIES if key == user.economy_unit), 'l_per_100km')}


def choose(user, distance=None, economy=None):
    """Keep someone's choice, by either name for it. Returns the name of the field
    that isn't one of the choices, or None when all is well."""
    found = {}
    for field, choices, value in (('distance', DISTANCES, distance), ('economy', ECONOMIES, economy)):
        if value is None:
            continue
        key = next((key for key, app, _ in choices if value in (key, app)), None)
        if key is None:
            return field
        found[f'{field}_unit'] = key
    for name, key in found.items():
        setattr(user, name, key)
    return None
