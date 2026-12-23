"""Paid registration lookups, with a monthly allowance per account.

The lookup providers charge per call, so on a public site each account gets
VEHICLE_LOOKUPS_PER_MONTH of them in any 30 days. After that the add-car form
is filled in by hand (the free plate parser still gives year and county).
Site administrators aren't limited.

Every call is recorded in vehicle_lookup. A registration that was looked up
successfully in the last VEHICLE_LOOKUP_CACHE_DAYS is answered from that
record instead: no call, no charge to us, and nothing off the allowance.
"""
import json
from collections import namedtuple
from datetime import datetime, timedelta

from flask import current_app

from garagesystem import db
from garagesystem.cars.utils import lookup_vehicle_api
from garagesystem.models import VehicleLookup

ALLOWANCE_DAYS = 30

# data: the provider's details as a dict, or None. error: a message for the
# person, or ''. raw: the provider's response text. source: 'provider',
# 'cache', 'limit' (allowance used up) or 'off' (no provider configured).
LookupResult = namedtuple('LookupResult', 'data error raw source')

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


def lookups_remaining(user, now=None):
    """How many paid lookups the user has left, or None for no limit."""
    if user.is_admin:
        return None
    since = (now or datetime.utcnow()) - timedelta(days=ALLOWANCE_DAYS)
    used = VehicleLookup.query.filter(
        VehicleLookup.user_id == user.id, VehicleLookup.charged.is_(True), VehicleLookup.date_added >= since,
    ).count()
    return max(0, monthly_allowance() - used)


def _cached(registration, now):
    days = int(current_app.config.get('VEHICLE_LOOKUP_CACHE_DAYS', 180))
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
        return LookupResult(json.loads(hit.data_json), '', hit.raw_response, 'cache')

    if lookups_remaining(user, now) == 0:
        return LookupResult(
            None,
            f"You've used your {monthly_allowance()} automatic lookups for this month, "
            'so please fill in the details below.',
            None, 'limit')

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
    db.session.commit()

    if not data and not user.is_admin:
        # Provider messages talk about API keys and Settings; not for the public.
        error = NOT_FOUND_MESSAGE
    return LookupResult(data, error or '', raw, 'provider')
