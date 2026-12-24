import re

import pytest

from garagesystem.models import User
from garagesystem.reminders import unsubscribe_token
from tests.factories import make_car

GA = 'G-TEST123456'


@pytest.fixture
def anon(app):
    return app.test_client()


@pytest.fixture
def with_ga(app):
    app.config['GA_MEASUREMENT_ID'] = GA


def _script_tag(html):
    return re.search(r'<script src="[^"]*consent\.js[^"]*"[^>]*>', html)


def test_nothing_is_added_without_a_measurement_id(anon, client):
    for page in (anon.get('/'), anon.get('/privacy'), client.get('/dashboard')):
        html = page.get_data(as_text=True)
        assert 'consent.js' not in html and 'cookieBanner' not in html and 'Cookie settings' not in html
        assert 'googletagmanager' not in html
    policy = anon.get('/privacy').get_data(as_text=True)
    assert 'Google Analytics' not in policy and 'no cookie banner' in policy


def test_banner_and_script_appear_once_configured(anon, with_ga):
    html = anon.get('/').get_data(as_text=True)
    assert 'id="cookieBanner"' in html and 'hidden>' in html     # hidden until the script decides
    assert 'Allow analytics' in html and 'No thanks' in html
    assert 'data-cookie-settings' in html
    tag = _script_tag(html).group(0)
    assert f'data-ga-id="{GA}"' in tag and 'data-page-path="/"' in tag and 'data-page-name="main.index"' in tag
    # Google's own script is never in the page: consent.js adds it after a yes
    assert 'googletagmanager' not in html


def test_google_is_told_the_kind_of_page_not_its_address(client, db, with_ga):
    car = make_car()
    db.session.commit()
    tag = _script_tag(client.get(f'/cars/{car.id}?tab=history').get_data(as_text=True)).group(0)
    path = re.search(r'data-page-path="([^"]*)"', tag).group(1)
    assert str(car.id) not in path.replace('car_id', '') and 'tab' not in path
    assert 'car_id' in path
    assert car.registration not in tag


def test_secret_link_pages_are_never_measured(app, anon, user, with_ga):
    with app.test_request_context():
        pages = [
            f'/reset_password/{user.get_reset_token()}',
            f'/reminders/off/{unsubscribe_token(user)}',
        ]
    for url in pages:
        response = anon.get(url)
        assert response.status_code == 200, url
        tag = _script_tag(response.get_data(as_text=True)).group(0)
        assert 'data-ga-id=""' in tag, url
        assert GA not in response.get_data(as_text=True), url


def test_not_found_page_has_a_generic_path(anon, with_ga):
    response = anon.get('/no/such/page-secret-123')
    tag = _script_tag(response.get_data(as_text=True))
    if tag:   # the error page uses the site layout
        assert 'page-secret-123' not in tag.group(0)


def test_policy_describes_analytics_when_on(anon, with_ga):
    policy = anon.get('/privacy').get_data(as_text=True)
    assert 'Google Analytics' in policy and 'Only if you allow them' in policy
    assert 'id="cookies"' in policy
    assert 'no cookie banner' not in policy and 'or analytics trackers' not in policy
    assert User.query.count() == 1   # reading the policy needs no account
