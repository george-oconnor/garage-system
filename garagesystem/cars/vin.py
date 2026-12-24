"""What a VIN says about a car, from One Auto API.

Two services answer by VIN. The decoder (Cartell) names the car: make,
model, version, body, fuel, gearbox and year. The manufacturer lookup
(Ezyvin) adds what the factory recorded: engine, power, drive, paint and
trim. Adding a car by its VIN uses the first; the VIN Check that is sold
(garagesystem/quick.py) asks both.
"""
import re

from garagesystem import oneauto

# Seventeen letters and digits, never I, O or Q.
SHAPE = re.compile(r'[A-HJ-NPR-Z0-9]{17}')
DECODER, DECODER_CENTS = '/cartell/vindecoder/', 18
MAKERS, MAKERS_CENTS = '/ezyvin/vinlookup/', 36


def tidy(value):
    return re.sub(r'[\s\-]', '', str(value or '')).upper()


def looks_like(value):
    return bool(SHAPE.fullmatch(tidy(value)))


def _s(result, field):
    value = (result or {}).get(field)
    return str(value).strip() if value not in (None, '') else ''


def decode(vin):
    """Name the car this VIN belongs to. Returns (details, error, raw
    result): details in the plate lookup's own shape, so a car is built from
    either the same way; error is 'nothing', 'unreachable', and so on."""
    vin = tidy(vin)
    result, error = oneauto.ask(DECODER, {'vehicle_identification_number': vin})
    if not isinstance(result, dict) or not (_s(result, 'manufacturer_desc') and (_s(result, 'model_range_desc') or _s(result, 'model_desc'))):
        return None, error or 'nothing', None
    make = _s(result, 'manufacturer_desc')
    model = _s(result, 'model_range_desc') or _s(result, 'model_desc')
    return {
        'make': make, 'model': model, 'variant': _s(result, 'derivative_desc') or _s(result, 'model_desc'),
        'colour': '', 'fuel_type': _s(result, 'fuel_type_desc'), 'engine_size': '',
        'transmission': _s(result, 'transmission_desc'), 'vin': vin, 'year': _s(result, 'manufactured_year'),
        'body': _s(result, 'body_type_desc'),
        'description': ' '.join(x for x in (make, model, _s(result, 'derivative_desc')) if x),
    }, None, result


def makers_record(vin, waits=(2, 3)):
    """What the manufacturer holds against this VIN, or None. It is prepared
    on request, so it is asked for a few times."""
    result, error = oneauto.ask(MAKERS, {'vehicle_identification_number': tidy(vin)}, waits=waits)
    return (result if isinstance(result, dict) else None), error
