"""Paid registration lookups: a monthly allowance per account, and a cache."""
from datetime import datetime, timedelta

import pytest

from garagesystem import db as _db
from garagesystem.cars.lookup import lookups_remaining
from garagesystem.models import User, VehicleLookup
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login

FOUND = {'make': 'Skoda', 'model': 'Octavia', 'variant': '1.6 TDI', 'colour': 'Grey', 'fuel_type': 'Diesel',
         'engine_size': '1.6', 'transmission': 'Manual', 'year': 2020, 'description': 'Skoda Octavia 1.6 TDI'}


@pytest.fixture
def provider(app, monkeypatch):
    """A stand-in for the paid provider that counts its calls. Registrations
    starting 00 aren't found; TIMEOUT never answers; HTTP500 is an outage."""
    app.config.update(VEHICLE_LOOKUP_PROVIDER='regcheck', VEHICLE_LOOKUP_USERNAME='someone')
    calls = []

    def fake(reg):
        calls.append(reg)
        if reg == 'TIMEOUT':
            return None, 'regcheck timed out', None
        if reg == 'HTTP500':
            return None, 'API returned HTTP 500', '<html>oops</html>'
        if reg.startswith('00'):
            return None, 'Vehicle not found in regcheck database (check your API key in Settings)', '<xml/>'
        return dict(FOUND), None, '<xml>raw</xml>'

    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', fake)
    return calls


@pytest.fixture
def member(app):
    """An ordinary (non-admin) account, logged in."""
    user = create_user_with_garage('mary', 'mary@example.com', 'x', verified=True)
    _db.session.commit()
    return login(app.test_client(), user)


def _mary():
    return User.query.filter_by(email='mary@example.com').one()


def _look_up(client, reg):
    """Step 1 of add-car; returns the step 2 page."""
    r = client.post('/cars/new', data={'registration': reg}, follow_redirects=True)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_allowance_runs_out_then_manual_entry(member, provider):
    assert '3 of 3' in member.get('/cars/new').get_data(as_text=True)
    for i, reg in enumerate(('201D1', '201D2', '201D3')):
        page = _look_up(member, reg)
        assert 'Vehicle found' in page and 'value="Skoda"' in page
        assert lookups_remaining(_mary()) == 2 - i
    assert 'used your 3 automatic lookups' in member.get('/cars/new').get_data(as_text=True)

    page = _look_up(member, '201-D-4')
    assert provider == ['201D1', '201D2', '201D3']                 # the fourth never reached the provider
    assert 'Vehicle found' not in page and 'used your 3 automatic lookups' in page
    assert '2020 (Jan' in page and 'Dublin' in page        # the free plate parser still ran
    # The car can still be added by hand
    r = member.post('/cars/new/details', data={'registration': '201D4', 'make': 'Ford', 'model': 'Focus',
                                               'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km'})
    assert r.status_code == 302


def test_allowance_comes_back_after_30_days(member, provider):
    for reg in ('201D1', '201D2', '201D3'):
        _look_up(member, reg)
    assert lookups_remaining(_mary()) == 0
    oldest = VehicleLookup.query.order_by(VehicleLookup.id).first()
    oldest.date_added = datetime.utcnow() - timedelta(days=31)
    _db.session.commit()
    assert lookups_remaining(_mary()) == 1
    assert 'Vehicle found' in _look_up(member, '201D5') and len(provider) == 4


def test_allowance_is_per_account(app, member, provider):
    for reg in ('201D1', '201D2', '201D3'):
        _look_up(member, reg)
    other = create_user_with_garage('pat', 'pat@example.com', 'x', verified=True)
    _db.session.commit()
    assert lookups_remaining(other) == 3
    assert 'Vehicle found' in _look_up(login(app.test_client(), other), '201D9')


def test_admin_is_not_limited(client, provider):
    for i in range(5):
        assert 'Vehicle found' in _look_up(client, f'201D{i}')
    assert len(provider) == 5 and lookups_remaining(User.query.filter_by(email='tester@example.com').one()) is None
    page = client.get('/cars/new').get_data(as_text=True)
    assert 'left this month' not in page


def test_repeat_registration_is_free(app, member, provider):
    assert 'Vehicle found' in _look_up(member, '201-D-1')
    assert 'Vehicle found' in _look_up(member, '201 d 1')          # same plate, written differently
    assert provider == ['201D1'] and lookups_remaining(_mary()) == 2

    # Someone else, with nothing left, still gets it from the cache
    other = create_user_with_garage('pat', 'pat@example.com', 'x', verified=True)
    _db.session.commit()
    app.config['VEHICLE_LOOKUPS_PER_MONTH'] = 0
    page = _look_up(login(app.test_client(), other), '201D1')
    assert 'Vehicle found' in page and provider == ['201D1']

    # ...until the record is too old to trust
    app.config['VEHICLE_LOOKUPS_PER_MONTH'] = 3
    VehicleLookup.query.one().date_added = datetime.utcnow() - timedelta(days=200)
    _db.session.commit()
    _look_up(member, '201D1')
    assert provider == ['201D1', '201D1']


def test_not_found_counts_but_outages_do_not(member, provider):
    page = _look_up(member, '00D1')
    assert "couldn&#39;t find details" in page or "couldn't find details" in page
    assert 'API key' not in page and 'regcheck' not in page       # the provider's own wording stays private
    assert lookups_remaining(_mary()) == 2

    _look_up(member, 'TIMEOUT')
    _look_up(member, 'HTTP500')
    assert lookups_remaining(_mary()) == 2 and len(provider) == 3
    # A miss isn't cached: asking again asks the provider again
    _look_up(member, '00D1')
    assert len(provider) == 4 and lookups_remaining(_mary()) == 1


def test_no_provider_configured(app, member, monkeypatch):
    app.config.update(VEHICLE_LOOKUP_PROVIDER='regcheck', VEHICLE_LOOKUP_USERNAME='')
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api',
                        lambda reg: pytest.fail('provider called with none configured'))
    page = member.get('/cars/new').get_data(as_text=True)
    assert 'worked out from the plate' in page and 'config.json' not in page
    assert '2020 (Jan' in _look_up(member, '201D1')
    assert VehicleLookup.query.count() == 0


def test_old_lookup_endpoint_is_gone(client):
    assert client.get('/cars/lookup?plate=201D1').status_code == 404


def test_fuel_type_from_lookup_wording():
    from garagesystem.cars.utils import normalize_fuel_type
    cases = {
        'PETROL/ELECTRIC': 'Hybrid Petrol', 'Diesel/Electric': 'Hybrid Diesel', 'Petrol Hybrid': 'Hybrid Petrol',
        'PETROL / PLUG-IN ELECTRIC HYBRID': 'Hybrid Petrol', 'Hybrid Electric': 'Hybrid Petrol',
        'ELECTRIC': 'Electric', 'Electricity': 'Electric', 'e': 'Electric',
        'PETROL': 'Petrol', 'Diesel': 'Diesel', 'LPG': 'Other', '': '', None: '',
    }
    for raw, expected in cases.items():
        assert normalize_fuel_type(raw) == expected, raw


def test_regcheck_response_is_read_in_full(app, monkeypatch):
    """The shape RegCheck really returns for an Irish plate (values made up)."""
    import json
    from xml.sax.saxutils import escape
    from garagesystem.cars import utils
    vehicle = {
        'Description': 'NISSAN JUKE 1.6 HYB SV', 'RegistrationYear': '2025',
        'MakeDescription': {'CurrentTextValue': 'NISSAN'}, 'ModelDescription': {'CurrentTextValue': 'JUKE'},
        'Transmission': {'CurrentTextValue': ''}, 'FuelType': {'CurrentTextValue': 'PETROL/ELECTRIC'},
        'EngineSize': {'CurrentTextValue': '1598'}, 'VIN': 'sjnfcaf16u2000000 ', 'County': 'Dublin',
    }
    body = ('<?xml version="1.0"?><Vehicle xmlns="http://regcheck.org.uk"><vehicleJson>'
            + escape(json.dumps(vehicle)) + '</vehicleJson></Vehicle>')

    class Reply:
        status_code, text = 200, body
    monkeypatch.setattr(utils.requests, 'get', lambda *a, **k: Reply())
    app.config.update(VEHICLE_LOOKUP_USERNAME='someone')
    with app.app_context():
        data, error, _ = utils._lookup_regcheck('251-D-1')
    assert error is None
    assert data['vin'] == 'SJNFCAF16U2000000' and data['make'] == 'NISSAN' and data['colour'] == ''
    assert utils.normalize_fuel_type(data['fuel_type']) == 'Hybrid Petrol'
