"""Motor tax estimate: the right table for the car, and silence when unsure."""
from datetime import date
from types import SimpleNamespace as Car

from garagesystem.cars.tax import engine_cc, motor_tax_estimate

TODAY = date(2026, 12, 23)
WLTP = 'PRIVATE vehicle taxed on CO2 (WLTP)'
NEDC = 'PRIVATE vehicle taxed on CO2 (NEDC)'


def est(facts=None, year=2022, engine='1598cc', fuel='Petrol'):
    result = motor_tax_estimate(Car(year=year, engine_size=engine, fuel_type=fuel), facts or {}, TODAY)
    return result and result['annual']


def test_wltp_bands():
    for co2, rate in ((0, 120), (1, 140), (50, 140), (51, 150), (109, 180), (120, 190), (140, 210), (141, 270),
                      (170, 420), (171, 600), (225, 1250), (226, 2400), (400, 2400)):
        assert est({'tax_basis': WLTP, 'co2_gkm': co2}) == rate, co2


def test_nedc_bands():
    for co2, rate in ((0, 120), (1, 120), (2, 170), (80, 170), (100, 180), (109, 190), (120, 200), (121, 270),
                      (140, 280), (155, 400), (156, 600), (190, 790), (225, 1250), (226, 2400)):
        assert est({'tax_basis': NEDC, 'co2_gkm': co2}, year=2015) == rate, co2
    # "taxed on CO2" with no test cycle named is the older table
    assert est({'tax_basis': 'PRIVATE vehicle taxed on CO2', 'co2_gkm': 130}, year=2015) == 270


def test_engine_size_for_cars_before_2008():
    for engine, rate in (('999', 199), ('1.0', 199), ('1998cc', 710), ('2.0', 710), ('1.6', 514), ('2001', 906),
                         ('3630', 1809), ('3.0', 1494)):
        assert est(year=2007, engine=engine) == rate, engine
    assert (engine_cc('1,998'), engine_cc('1.6 TDI'), engine_cc(''), engine_cc(None), engine_cc('0')) == (
        1998, 1600, None, None, None)
    assert est(year=2007, engine='') is None and est(year=2007, engine=None) is None
    # The register says engine size, whatever the year
    assert est({'tax_basis': 'PRIVATE vehicle taxed on C.C.'}, year=2008, engine='1998cc') == 710
    assert est({'tax_basis': 'Vehicle taxed as GOODS'}, year=2007, engine='3630') is None


def test_electric_is_the_flat_rate():
    assert est(fuel='Electric', engine='') == 120
    assert est({'tax_basis': WLTP, 'co2_gkm': 0}, fuel='Electric') == 120


def test_says_nothing_when_unsure():
    assert est() is None                                               # 2022 car, no CO2 known
    assert est({'tax_basis': WLTP}) is None                            # basis but no figure
    assert est(year=2008) is None                                      # changeover year
    assert est({'tax_basis': 'GOODS vehicle', 'co2_gkm': 150}) is None  # not a private car
    assert est(year=1990, engine='1998cc') is None                     # vintage rate applies
    assert est({'first_registered': date(1995, 5, 1)}, year=2007, engine='1998cc') is None
    assert est(year=None, engine='1998cc') is None
    # A CO2-taxed import first registered abroad in 2007 is not put on the engine table
    assert est({'tax_basis': NEDC}, year=2007, engine='1998cc') is None


def test_estimate_shows_on_the_car_page(client, app):
    import json
    from garagesystem import db
    from garagesystem.models import Car as CarModel
    car = CarModel(garage_id=1, registration='251-D-9', make='Nissan', model='Juke', year=2025, fuel_type='Hybrid Petrol',
                   lookup_data=json.dumps({'success': True, 'result': {
                       'co2_gkm': 109, 'vehicle_tax_type': WLTP, 'first_registration_date': '2025-01-02'}}))
    old = CarModel(garage_id=1, registration='07-D-9', make='Ford', model='Focus', year=2007, engine_size='1998cc')
    new = CarModel(garage_id=1, registration='12-D-9', make='Kia', model='Ceed', year=2012, engine_size='1582cc')
    db.session.add_all([car, old, new])
    db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert '€180' in page and '109 g/km CO₂ (WLTP)' in page and 'estimate' in page
    assert '€710' in client.get(f'/cars/{old.id}').get_data(as_text=True)
    assert 'a year' not in client.get(f'/cars/{new.id}').get_data(as_text=True)
