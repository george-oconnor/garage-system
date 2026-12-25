"""Facts about a car that came back with its registration lookup.

The provider's answer is kept on the car (Car.lookup_data). One Auto API's is
JSON and carries more than the add-car form asks for: when the NCT is due, how
many owners, whether it was imported. This reads those out. RegCheck's answer
is XML with none of them, so cars looked up that way have no facts.
"""
import json
from datetime import date


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _whole(value):
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def car_facts(car):
    """A dict of what the lookup said about this car, or {} if it said nothing
    more than the form holds. Keys are only present when there's a value."""
    raw = (car.lookup_data or '').strip()
    if not raw.startswith('{'):
        return {}
    try:
        result = json.loads(raw).get('result')
    except (ValueError, AttributeError):
        return {}
    if not isinstance(result, dict):
        return {}

    def text(key):
        value = result.get(key)
        return str(value).strip() if value not in (None, '') else None

    facts = {
        'nct_due_date': _date(result.get('nct_due_date')),
        'first_registered': _date(result.get('first_registration_date')),
        'first_registered_ireland': _date(result.get('first_registration_ireland_date')),
        'owners': _whole(result.get('number_owners')),
        'imported': result.get('is_imported') if isinstance(result.get('is_imported'), bool) else None,
        'body_type': text('body_type_desc'),
        'colour': (text('colour') or '').title() or None,
        'power_bhp': _whole(result.get('power_bhp')),
        'co2_gkm': result.get('co2_gkm') if isinstance(result.get('co2_gkm'), int) else None,
        'seats': _whole(result.get('number_seats')),
        'doors': _whole(result.get('number_doors')),
        'gears': _whole(result.get('number_gears')),
        'drivetrain': text('drivetrain_desc'),
        'tax_basis': text('vehicle_tax_type'),
        'last_sold': _date(result.get('last_sold_date')),
        'power_kw': _whole(result.get('power_kw')),
        'engine_cc': _whole(result.get('engine_capacity_cc')),
        'kerb_kg': _whole(result.get('min_kerbweight_kg')),
        'gross_kg': _whole(result.get('gross_vehicleweight_kg')),
        'country': text('country_of_origin'),
    }
    # An electric car's CO2 really is 0; for anything else 0 means "not known".
    if facts['co2_gkm'] == 0 and 'ELECTRIC' != (text('fuel_type_desc') or '').upper():
        facts['co2_gkm'] = None
    # Registered here from new: the two dates are the same and one is enough.
    if facts['first_registered_ireland'] == facts['first_registered']:
        facts['first_registered_ireland'] = None
    return {key: value for key, value in facts.items() if value is not None}
