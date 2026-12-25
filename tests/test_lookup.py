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


ONEAUTO_RESULT = {
    'vehicle_registration_mark': '171XX3', 'manufacturer_desc': 'NISSAN', 'model_desc': 'LEAF',
    'derivative_desc': 'E TEKNA 5DR AUTO', 'first_registration_date': '2017-01-27', 'fuel_type_desc': 'ELECTRIC',
    'engine_capacity_cc': 0, 'vehicle_identification_number': 'abcde123456f78910', 'transmission_desc': 'Automatic',
    'colour': 'RED', 'manufactured_year': 2017, 'nct_due_date': '2025-01-01',
}


def _oneauto(app, monkeypatch, status, body):
    from garagesystem.cars import utils
    calls = []

    class Reply:
        status_code = status
        text = __import__('json').dumps(body)

        def json(self):
            return body

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, params, headers))
        return Reply()
    monkeypatch.setattr(utils.requests, 'get', fake_get)
    app.config.update(VEHICLE_LOOKUP_PROVIDER='oneauto', ONEAUTOAPI_API_KEY='k' * 40,
                      ONEAUTOAPI_BASE_URL='https://sandbox.oneautoapi.com')
    return calls


def test_oneauto_lookup_fills_colour_vin_and_transmission(app, monkeypatch):
    from garagesystem.cars import utils
    from garagesystem.cars.lookup import provider_configured
    calls = _oneauto(app, monkeypatch, 200, {'success': True, 'result': ONEAUTO_RESULT})
    with app.app_context():
        assert provider_configured()
        data, error, raw = utils.lookup_vehicle_api('171-XX-3')
    assert calls == [('https://sandbox.oneautoapi.com/cartell/vehicleidentity/',
                      {'vehicle_registration_mark': '171XX3'}, {'x-api-key': 'k' * 40})]
    assert error is None and raw
    assert (data['make'], data['model'], data['colour'], data['year']) == ('NISSAN', 'LEAF', 'Red', '2017')
    assert data['vin'] == 'ABCDE123456F78910' and data['engine_size'] == '' and data['nct_due_date'] == '2025-01-01'
    assert utils.normalize_fuel_type(data['fuel_type']) == 'Electric'
    assert utils.normalize_transmission(data['transmission']) == 'Automatic'


def test_a_model_known_by_a_letter_keeps_its_whole_name(app, monkeypatch):
    """The register cuts 'A SERIES 180 ...' into model and version at either space."""
    from garagesystem.cars import utils
    assert utils.whole_model('A', 'SERIES 180 PROGRESSIVE LIN') == ('A SERIES', '180 PROGRESSIVE LIN')
    assert utils.whole_model('A SERIES', '180 PROGRESSIVE LIN') == ('A SERIES', '180 PROGRESSIVE LIN')
    assert utils.whole_model('3', 'Series 320D M SPORT') == ('3 Series', '320D M SPORT')
    assert utils.whole_model('E', 'CLASS') == ('E CLASS', '') and utils.whole_model('CLA', 'CLASS 200') == ('CLA CLASS', '200')
    # A model with a name of its own keeps its version as it came
    assert utils.whole_model('DISCOVERY', 'SERIES 2 TD5') == ('DISCOVERY', 'SERIES 2 TD5')
    assert utils.whole_model('LEAF', 'E TEKNA') == ('LEAF', 'E TEKNA') and utils.whole_model('', 'SERIES') == ('', 'SERIES')
    assert utils.whole_model('A', None) == ('A', '') and utils.whole_model(None, None) == ('', '')
    split = dict(ONEAUTO_RESULT, manufacturer_desc='MERCEDES BENZ', model_desc='A', derivative_desc='SERIES 180 PROGRESSIVE LIN')
    _oneauto(app, monkeypatch, 200, {'success': True, 'result': split})
    with app.app_context():
        data, error, raw = utils.lookup_vehicle_api('241-D-561')
        assert (data['make'], data['model'], data['variant']) == ('MERCEDES BENZ', 'A SERIES', '180 PROGRESSIVE LIN')
        assert data['description'] == 'MERCEDES BENZ A SERIES 180 PROGRESSIVE LIN'
        # A lookup kept before this reads the same when it is used again
        import json
        from garagesystem import db
        from garagesystem.cars.lookup import known
        from garagesystem.models import VehicleLookup
        db.session.add(VehicleLookup(registration='241D561', provider='oneauto', success=True, charged=True, raw_response=raw,
                                     data_json=json.dumps(dict(data, model='A', variant='SERIES 180 PROGRESSIVE LIN'))))
        db.session.commit()
        kept = known('241-D-561')[0]
        assert (kept['model'], kept['variant']) == ('A SERIES', '180 PROGRESSIVE LIN')


def test_oneauto_failures(app, monkeypatch):
    from garagesystem.cars import utils
    with app.app_context():
        _oneauto(app, monkeypatch, 403, {'success': False, 'error': 'Forbidden'})
        assert utils.lookup_vehicle_api('171XX3')[:2] == (None, 'API returned HTTP 403')      # not the person's fault
        _oneauto(app, monkeypatch, 404, {'success': False, 'error': 'Vehicle not found'})
        assert utils.lookup_vehicle_api('171XX3')[1] == 'Vehicle not found by One Auto API'
        _oneauto(app, monkeypatch, 200, {'success': True, 'result': {}})
        assert utils.lookup_vehicle_api('171XX3')[1] == 'Vehicle not found by One Auto API'
        app.config['ONEAUTOAPI_API_KEY'] = ''
        assert utils.lookup_vehicle_api('171XX3') == (None, None, None)


def test_cache_is_kept_per_provider(app, client, provider):
    from garagesystem.cars.lookup import lookup_vehicle
    user = User.query.filter_by(email='tester@example.com').one()
    lookup_vehicle('191-C-999', user, 1)
    lookup_vehicle('191-C-999', user, 1)
    assert len(provider) == 1                       # second answer came from the cache
    app.config.update(VEHICLE_LOOKUP_PROVIDER='oneauto', ONEAUTOAPI_API_KEY='k')
    lookup_vehicle('191-C-999', user, 1)
    assert len(provider) == 2                       # a different provider asks again


# ── By VIN ──────────────────────────────────────────────────

VIN = 'WMWXR31080TL12345'
DECODED = {'success': True, 'result': {
    'manufacturer_desc': 'MINI', 'model_range_desc': 'HATCH', 'model_desc': 'COOPER CLASSIC',
    'derivative_desc': '1.5 COOPER CLASSIC HATCHBACK 3dr PETROL MANUAL', 'body_type_desc': 'HATCHBACK',
    'fuel_type_desc': 'PETROL', 'transmission_desc': 'MANUAL', 'manufactured_year': 2020}}


class _Answer:
    def __init__(self, body, status=200):
        self.status_code, self.text, self._body = status, '', body

    def json(self):
        return self._body


@pytest.fixture
def oneauto(app, monkeypatch):
    """Stands in for One Auto: answers come from a queue, calls are recorded."""
    from garagesystem import oneauto as module
    app.config.update(ONEAUTOAPI_API_KEY='k', ONEAUTOAPI_BASE_URL='https://sandbox.example')
    state = {'answers': [], 'calls': []}

    def get(url, params=None, headers=None, timeout=None):
        if not url.startswith('https://sandbox.example'):
            return _Answer({})                   # the picture search, which shares the library
        state['calls'].append((url.replace('https://sandbox.example', ''), params))
        return state['answers'].pop(0)
    monkeypatch.setattr(module.requests, 'get', get)
    monkeypatch.setattr(module.time, 'sleep', lambda s: None)
    return state


def test_a_car_is_added_by_its_vin_and_the_plate_is_typed(member, provider, oneauto):
    assert 'Registration Number or VIN' in member.get('/cars/new').get_data(as_text=True)
    oneauto['answers'] = [_Answer(DECODED)]
    page = _look_up(member, 'wmwxr31080tl12345')
    assert provider == [] and oneauto['calls'] == [('/cartell/vindecoder/', {'vehicle_identification_number': VIN})]
    assert 'Vehicle found' in page and 'MINI HATCH 1.5 COOPER CLASSIC' in page
    assert 'placeholder="The plate on the car"' in page and 'class="reg-plate"' not in page     # no plate yet: it is asked for
    assert f'value="{VIN}"' in page and 'value="MINI"' in page and 'value="HATCH"' in page
    assert lookups_remaining(_mary()) == 2                       # it comes off the same allowance
    r = member.post('/cars/new/details', data={'registration': 'ab12 cde', 'make': 'MINI', 'model': 'HATCH', 'year': 2020,
                                               'vin': VIN, 'fuel_type': 'Petrol', 'transmission': 'Manual'}, follow_redirects=True)
    assert r.status_code == 200
    from garagesystem.models import Car
    car = Car.query.one()
    assert (car.vin, car.make, car.year) == (VIN, 'MINI', 2020) and car.registration.replace(' ', '') == 'AB12CDE'
    assert car.lookup_data is None                               # the decoder's answer isn't the register's record
    # The same VIN again is answered from the record
    _look_up(member, VIN)
    assert len(oneauto['calls']) == 1 and lookups_remaining(_mary()) == 2


def test_a_vin_nobody_knows_costs_a_lookup_but_an_outage_does_not(member, provider, oneauto):
    oneauto['answers'] = [_Answer({}, 204)]
    page = _look_up(member, VIN)
    assert "find a car with that VIN" in page and f'value="{VIN}"' in page and lookups_remaining(_mary()) == 2
    oneauto['answers'] = [_Answer({'success': False, 'error': 'boom'}, 500)]
    _look_up(member, 'WMWXR31080TL99999')
    assert lookups_remaining(_mary()) == 2


def test_without_one_auto_a_vin_is_just_an_odd_plate(member, provider):
    page = member.get('/cars/new').get_data(as_text=True)
    assert 'or VIN' not in page
    _look_up(member, VIN)
    assert provider == [VIN]
