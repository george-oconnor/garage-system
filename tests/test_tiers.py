"""Membership tiers: One Car, A Few, Too Many. What each allows, the pricing
page, and an administrator putting a garage on a tier by hand."""
import io

import pytest

from garagesystem import db as _db, tiers
from garagesystem.account import purge_stale_data
from garagesystem.models import Garage, User, VehicleLookup
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.factories import make_car


@pytest.fixture
def mary(app):
    """An ordinary account with its own garage, logged in."""
    user = create_user_with_garage('mary', 'mary@example.com', 'x', verified=True)
    _db.session.commit()
    return login(app.test_client(), user)


@pytest.fixture
def enforced(app):
    app.config['TIERS_ENFORCED'] = True


def _garage():
    return User.query.filter_by(email='mary@example.com').one().garage


def _cars(n, start=0):
    for i in range(start, start + n):
        make_car(registration=f'201D{i}', garage_id=_garage().id)
    _db.session.commit()


def _on(tier):
    _garage().tier = tier
    _db.session.commit()


def test_nothing_changes_until_tiers_are_switched_on(app, mary, client):
    _cars(3)
    assert mary.get('/cars/new').status_code == 200
    car = _garage().cars[0]
    assert 'data-bs-target="#historyPdfModal"' in mary.get(f'/cars/{car.id}').get_data(as_text=True)
    assert mary.get(f'/cars/{car.id}/history.pdf').mimetype == 'application/pdf'
    # The pricing page is the administrator's to preview, nobody else's yet
    assert mary.get('/pricing').status_code == 404 and app.test_client().get('/pricing').status_code == 404
    assert client.get('/pricing').status_code == 200
    assert '/pricing' not in mary.get('/account').get_data(as_text=True)
    assert '/pricing' not in app.test_client().get('/sitemap.xml').get_data(as_text=True)


def test_car_limits(mary, client, enforced):
    assert mary.get('/cars/new').status_code == 200           # room for the one car
    _cars(1)
    r = mary.get('/cars/new')
    assert r.status_code == 302 and r.headers['Location'].endswith('/pricing')
    page = mary.get('/pricing').get_data(as_text=True)
    assert 'One Car covers one car. A Few is the next step up.' in page
    # ...and not by going straight to the second step
    with mary.session_transaction() as sess:
        sess['new_car_prefill'] = {'registration': '201D99', 'year': 2020}
    assert mary.post('/cars/new/details', data={'registration': '201D99', 'make': 'Skoda', 'model': 'Fabia'}
                     ).headers['Location'].endswith('/pricing')
    assert len(_garage().cars) == 1

    _on('few')
    _cars(3, start=1)
    assert mary.get('/cars/new').status_code == 200           # four of five
    _cars(1, start=4)
    mary.get('/cars/new')
    assert 'A Few covers 5 cars. Too Many is the next step up.' in mary.get('/pricing').get_data(as_text=True)

    _on('many')
    _cars(5, start=5)
    assert mary.get('/cars/new').status_code == 200
    # Administrators are never limited, whatever their garage says
    for i in range(3):
        make_car(registration=f'191G{i}')
    _db.session.get(Garage, 1).tier = 'free'
    _db.session.commit()
    assert client.get('/cars/new').status_code == 200


def test_history_pdf_is_for_paid_tiers(mary, enforced):
    _cars(1)
    car = _garage().cars[0]
    page = mary.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'data-bs-target="#historyPdfModal"' not in page and 'bi-lock-fill' in page and 'href="/pricing"' in page
    r = mary.get(f'/cars/{car.id}/history.pdf')
    assert r.status_code == 302 and r.headers['Location'].endswith('/pricing')
    assert "The History PDF isn&#39;t part of One Car. A Few is the next step up." in mary.get('/pricing').get_data(as_text=True)
    _on('few')
    assert 'data-bs-target="#historyPdfModal"' in mary.get(f'/cars/{car.id}').get_data(as_text=True)
    assert mary.get(f'/cars/{car.id}/history.pdf').mimetype == 'application/pdf'


def test_free_lookups_are_for_life_and_paid_ones_monthly(app, mary, enforced, monkeypatch):
    app.config.update(VEHICLE_LOOKUP_PROVIDER='regcheck', VEHICLE_LOOKUP_USERNAME='someone')
    calls = []
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api',
                        lambda reg: (calls.append(reg), ({'make': 'Skoda', 'model': 'Octavia', 'year': 2020}, None, '<x/>'))[1])
    assert '3 of 3' in mary.get('/cars/new').get_data(as_text=True)
    assert 'this month' not in mary.get('/cars/new').get_data(as_text=True)
    for i in range(3):
        mary.post('/cars/new', data={'registration': f'201D{i}'})
    assert len(calls) == 3 and User.query.filter_by(email='mary@example.com').one().lookups_made == 3
    page = mary.post('/cars/new', data={'registration': '201D9'}, follow_redirects=True).get_data(as_text=True)
    assert len(calls) == 3 and 'automatic lookups that come with One Car' in page
    # Still used up when the records themselves have been cleared away
    VehicleLookup.query.delete()
    _db.session.commit()
    mary.post('/cars/new', data={'registration': '201D10'})
    assert len(calls) == 3
    # A paid tier's allowance is counted over 30 days instead
    _on('few')
    page = mary.get('/cars/new').get_data(as_text=True)
    assert '10 of 10' in page and 'this month' in page
    mary.post('/cars/new', data={'registration': '201D11'})
    assert len(calls) == 4
    purge_stale_data()


def test_uploads_stop_at_the_tiers_size(mary, enforced, monkeypatch):
    _cars(1)
    car = _garage().cars[0]
    monkeypatch.setattr(tiers, 'storage_used', lambda garage_id: 200 * tiers.MB)
    r = mary.post(f'/cars/{car.id}/edit', data={'image': (io.BytesIO(b'not really a picture'), 'car.jpg')},
                  content_type='multipart/form-data', headers={'Referer': f'http://localhost/cars/{car.id}/edit'})
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/cars/{car.id}/edit')
    page = mary.get(f'/cars/{car.id}').get_data(as_text=True)
    assert "reached the 200 MB that comes with One Car, so that file wasn&#39;t saved" in page
    # A form with no file in it is not stopped
    monkeypatch.setattr(tiers, 'storage_used', lambda garage_id: 10 ** 12)
    assert mary.post(f'/cars/{car.id}/mileage/add', data={'mileage': '1000'}).status_code in (200, 302)
    assert "wasn&#39;t saved" not in mary.get(f'/cars/{car.id}').get_data(as_text=True)
    # Somewhere else's address in the Referer is never followed
    r = mary.post(f'/cars/{car.id}/edit', data={'image': (io.BytesIO(b'x'), 'car.jpg')},
                  content_type='multipart/form-data', headers={'Referer': 'https://evil.example/x'})
    assert r.headers['Location'].endswith('/pricing')


def test_pricing_page(app, mary, enforced):
    app.config['SYSTEM'] = 'PRODUCTION'    # development is noindex throughout
    anon = app.test_client()
    page = anon.get('/pricing').get_data(as_text=True)
    for text in ('One Car', 'A Few', 'Too Many', '€3.99', '€35 a year, renewing until you cancel', '€7.99', '€69 a year', 'Up to five cars',
                 'History Check', '€19.99', '€2.99', 'Opening soon', 'Look up my car'):
        assert text in page, text
    assert 'Your plan' not in page and 'Register Details' not in page
    # Nothing is promised as there before it is built
    assert page.count('>Soon<') == sum(1 for t in tiers.TIERS.values() for _, built in t.includes if not tiers.built(built)) == 5
    assert 'History PDF to hand to a buyer</span>' in page
    assert 'name="robots"' not in page                                   # public, and findable
    assert '/pricing' in anon.get('/sitemap.xml').get_data(as_text=True)
    assert 'href="/pricing"' in anon.get('/').get_data(as_text=True)      # in the footer
    page = mary.get('/pricing').get_data(as_text=True)
    assert page.count('Your plan') == 1 and page.count('Opening soon') == 2 and 'Look up my car' not in page
    account = mary.get('/account').get_data(as_text=True)
    assert 'One Car' in account and 'href="/pricing"' in account


def test_admin_puts_a_garage_on_a_tier(app, mary, client):
    garage_id = _garage().id
    page = client.get('/settings').get_data(as_text=True)
    assert f'action="/settings/tier/{garage_id}"' in page and 'name="tiers_enforced"' in page
    assert mary.post(f'/settings/tier/{garage_id}', data={'tier': 'many'}).status_code == 403
    assert client.post(f'/settings/tier/{garage_id}', data={'tier': 'gold'}).status_code == 400
    assert client.post('/settings/tier/999', data={'tier': 'few'}).status_code == 404
    assert _garage().tier == 'free'
    r = client.post(f'/settings/tier/{garage_id}', data={'tier': 'few'}, follow_redirects=True)
    assert 'is now on A Few' in r.get_data(as_text=True) and _garage().tier == 'few'
