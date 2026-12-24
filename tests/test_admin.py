"""The Admin page: what it shows, and that saving a setting changes only that."""
import json
import os
from datetime import datetime

from garagesystem import settings as site
from garagesystem.models import CarReport, VehicleLookup
from tests.factories import make_car, make_event


def _settings_file(app, tmp_path, **already):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'SECRET_KEY': 'kept', 'VEHICLEDATAGLOBAL_API_KEY': 'vdg-secret', **already}))
    app.config['SETTINGS_FILE'] = str(path)
    site.watch(app)
    return path


FORM = {'registration_open': 'on', 'vehicle_lookup_provider': 'oneauto', 'lookups_per_month': '5',
        'car_reports_enabled': 'on', 'reports_daily_cap': '12.50', 'vehicle_lookup_username': '',
        'vehicledataglobal_api_key': '', 'vehicledataglobal_endpoint': '', 'vehicledataglobal_package': ''}


def test_admin_page_shows_how_the_site_is_doing(app, client, db, user):
    car = make_car()
    make_event(car, datetime(2026, 12, 1).date())
    db.session.add(CarReport(car_id=car.id, user_id=user.id, kind='valuation', status='ready', cost_cents=84))
    db.session.add(CarReport(car_id=car.id, user_id=user.id, kind='history_check', status='failed', cost_cents=0,
                             error='The provider has nothing on record for this car'))
    db.session.add(VehicleLookup(user_id=user.id, garage_id=1, registration='201D1', provider='oneauto', success=True, charged=True))
    db.session.commit()
    app.config.update(VEHICLEDATAGLOBAL_API_KEY='vdg-secret', ONEAUTOAPI_API_KEY='one-secret', SENTRY_DSN='https://dsn-secret')
    page = client.get('/settings').get_data(as_text=True)
    assert '<h1>Admin</h1>' in page and '<title>Admin' in page
    for heading in ('Settings', 'Accounts', 'Reports Bought', 'Sign-up', 'Connections', 'Site Details'):
        assert f'<h2>{heading}</h2>' in page
    assert 'tester@example.com' in page and 'class="cp-pill cp-pill-blue">Admin<' in page
    assert '€0.84' in page and 'Valuation' in page and '1 failed' in page and 'nothing on record for this car' in page
    assert '1 paid for' in page
    # Keys are never put on the page, only whether they are set.
    assert 'vdg-secret' not in page and 'one-secret' not in page and 'dsn-secret' not in page
    assert 'Set. Type a new one to replace it' in page
    # The menu calls it Admin.
    assert '</i>Admin</a>' in page


def test_saving_changes_only_the_settings_on_the_page(app, client, tmp_path):
    path = _settings_file(app, tmp_path, REGISTRATION_OPEN=False, MAIL_FROM='x@example.com')
    r = client.post('/settings', data=FORM, follow_redirects=True)
    assert 'Settings saved.' in r.get_data(as_text=True)
    saved = json.loads(path.read_text())
    assert saved['SECRET_KEY'] == 'kept' and saved['MAIL_FROM'] == 'x@example.com'
    assert saved['VEHICLEDATAGLOBAL_API_KEY'] == 'vdg-secret'          # blank leaves the key on file
    assert saved['REGISTRATION_OPEN'] is True and saved['REMINDER_EMAILS'] is False
    assert saved['VEHICLE_LOOKUPS_PER_MONTH'] == 5 and saved['CAR_REPORTS_DAILY_CAP_EUR'] == 12.5
    assert saved['VEHICLE_LOOKUP_PROVIDER'] == 'oneauto'
    assert app.config['VEHICLE_LOOKUPS_PER_MONTH'] == 5 and app.config['REMINDER_EMAILS'] is False

    # A number that makes no sense changes nothing.
    r = client.post('/settings', data={**FORM, 'lookups_per_month': 'lots'}, follow_redirects=True)
    assert 'Lookups per account must be a number from 0 to 1,000.' in r.get_data(as_text=True)
    assert json.loads(path.read_text())['VEHICLE_LOOKUPS_PER_MONTH'] == 5

    # A new key replaces the old one, and an unknown provider is ignored.
    client.post('/settings', data={**FORM, 'vehicledataglobal_api_key': 'fresh', 'vehicle_lookup_provider': 'nonsense'})
    saved = json.loads(path.read_text())
    assert saved['VEHICLEDATAGLOBAL_API_KEY'] == 'fresh' and saved['VEHICLE_LOOKUP_PROVIDER'] == 'oneauto'


def test_another_worker_picks_up_a_save(app, client, tmp_path):
    path = _settings_file(app, tmp_path, VEHICLE_LOOKUPS_PER_MONTH=3)
    app.config['VEHICLE_LOOKUPS_PER_MONTH'] = 3
    # As if a different worker had saved: the file changes underneath this one.
    path.write_text(json.dumps({'SECRET_KEY': 'changed', 'VEHICLE_LOOKUPS_PER_MONTH': 9, 'SENTRY_DSN': 'nope'}))
    os.utime(path, (2_000_000_000, 2_000_000_000))
    secret, dsn = app.config['SECRET_KEY'], app.config.get('SENTRY_DSN')
    client.get('/settings')
    assert app.config['VEHICLE_LOOKUPS_PER_MONTH'] == 9
    assert app.config['SECRET_KEY'] == secret and app.config.get('SENTRY_DSN') == dsn     # only the page's own settings


def test_a_settings_file_that_cannot_be_read_is_left_alone(app, client, tmp_path):
    path = _settings_file(app, tmp_path)
    path.write_text('{"SECRET_KEY": "kept", broken')
    r = client.post('/settings', data=FORM, follow_redirects=True)
    assert 'be read, so nothing was changed' in r.get_data(as_text=True) and 'Settings saved' not in r.get_data(as_text=True)
    assert path.read_text() == '{"SECRET_KEY": "kept", broken'
