"""An estimate of a private car's annual motor tax.

The tables are the Department of Transport's, read from Motor Tax Online
(motortax.ie, "Motor Tax Rates By Basis of Assessment") on 23 December 2026.
They change with the Budget, so RATES_AS_OF is shown beside every figure and
the figure is always called an estimate: the car's real rate is on its
renewal notice.
"""
import re
from datetime import date

RATES_AS_OF = date(2026, 12, 23)

# (highest value in the band, annual rate in euro)
WLTP = [(0, 120), (50, 140), (80, 150), (90, 160), (100, 170), (110, 180), (120, 190), (130, 200), (140, 210),
        (150, 270), (160, 280), (170, 420), (190, 600), (200, 790), (225, 1250), (999, 2400)]
NEDC = [(1, 120), (80, 170), (100, 180), (110, 190), (120, 200), (130, 270), (140, 280), (155, 400), (170, 600),
        (190, 790), (225, 1250), (999, 2400)]
ENGINE_CC = [(1000, 199), (1100, 299), (1200, 330), (1300, 358), (1400, 385), (1500, 413), (1600, 514), (1700, 544),
             (1800, 636), (1900, 673), (2000, 710), (2100, 906), (2200, 951), (2300, 994), (2400, 1034),
             (2500, 1080), (2600, 1294), (2700, 1345), (2800, 1391), (2900, 1443), (3000, 1494), (15000, 1809)]
ELECTRIC = 120
VINTAGE_AGE = 30   # older cars are taxed at a flat vintage rate, which isn't estimated here


def _rate(table, value):
    for top, rate in table:
        if value <= top:
            return rate
    return None


def engine_cc(text):
    """'1998cc', '3630' and '1.6' all mean an engine size; give it in cc."""
    match = re.search(r'\d+(?:\.\d+)?', (text or '').replace(',', ''))
    if not match:
        return None
    number = float(match.group())
    if number <= 0:
        return None
    return round(number * 1000) if number < 20 else round(number)


def motor_tax_estimate(car, facts, today=None):
    """{'annual': euro, 'basis': words} for a private car, or None when
    there isn't enough to go on. `facts` is car_facts(car)."""
    today = today or date.today()
    registered = facts.get('first_registered')
    year = registered.year if registered else car.year
    if year and today.year - year >= VINTAGE_AGE:
        return None
    basis = (facts.get('tax_basis') or '').upper()
    if basis and 'PRIVATE' not in basis:
        return None            # goods, taxi and so on: different tables entirely
    co2 = facts.get('co2_gkm')

    if (car.fuel_type or '') == 'Electric':
        return {'annual': ELECTRIC, 'basis': 'electric car'}
    if 'WLTP' in basis and co2 is not None:
        return {'annual': _rate(WLTP, co2), 'basis': f'{co2} g/km CO₂ (WLTP)'}
    if 'CO2' in basis and 'WLTP' not in basis and co2 is not None:
        return {'annual': _rate(NEDC, co2), 'basis': f'{co2} g/km CO₂'}
    # Cars first registered before 2008 are taxed on engine size. 2008 itself
    # was the changeover year, so it's left alone unless the lookup said.
    on_engine_size = 'C.C' in basis or ' CC' in basis
    if 'CO2' not in basis and year and (year < 2008 or on_engine_size):
        cc = engine_cc(car.engine_size)
        rate = _rate(ENGINE_CC, cc) if cc else None
        if rate:
            return {'annual': rate, 'basis': f'{cc:,} cc engine'}
    return None
