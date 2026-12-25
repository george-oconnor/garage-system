"""Asking someone on an iPhone to get the app (inapp.prompt)."""
import pytest

from garagesystem import inapp

STORE = 'https://apps.apple.com/ie/app/too-many-cars/id1234567890'
FLIGHT = 'https://testflight.apple.com/join/AbCd1234'
SAFARI = ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
          'Version/18.1 Mobile/15E148 Safari/604.1')
CHROME = SAFARI.replace('Version/18.1', 'CriOS/131.0.0.0')
ANDROID = 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36'
MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'


def page(app, agent, path='/login', client=None):
    return (client or app.test_client()).get(path, headers={'User-Agent': agent}).get_data(as_text=True)


def asked(html):
    return 'id="appPrompt"' in html, 'name="apple-itunes-app" content="app-id=1234567890"' in html


def test_nobody_is_asked_until_there_is_a_link(app):
    app.config['APP_DOWNLOAD_URL'] = ''
    assert asked(page(app, SAFARI)) == asked(page(app, CHROME)) == (False, False)


def test_iphones_are_asked_and_nothing_else_is(app):
    app.config['APP_DOWNLOAD_URL'] = STORE
    assert asked(page(app, SAFARI)) == (False, True)           # Apple's own banner, which knows if the app is there
    assert asked(page(app, CHROME)) == (True, False) and f'href="{STORE}"' in page(app, CHROME)
    for agent in (ANDROID, MAC, ''):
        assert asked(page(app, agent)) == (False, False), agent
    # TestFlight has no banner of Apple's, so Safari gets ours too
    app.config['APP_DOWNLOAD_URL'] = FLIGHT
    assert asked(page(app, SAFARI)) == (True, False)


def test_never_in_the_app_itself_nor_while_paying(app):
    app.config['APP_DOWNLOAD_URL'] = STORE
    client = app.test_client()
    with client.session_transaction() as s:
        s['via_app'] = True
    assert asked(page(app, CHROME, client=client)) == (False, False)
    for path, shown in (('/cars/1/reports/order/valuation', False), ('/bought/abc', False), ('/collect/abc', False),
                        ('/services', True), ('/vin', True), ('/login', True)):
        with app.test_request_context(path, headers={'User-Agent': CHROME}):
            assert bool(inapp.prompt()) is shown, path


@pytest.mark.parametrize('link', ['http://apps.apple.com/ie/app/id1', 'https://example.com/id1', 'javascript:alert(1)',
                                  'https://apps.apple.com.example.com/id1', 'https://testflight.apple.com/', 'nonsense'])
def test_only_a_link_to_apple_is_taken(app, link):
    from garagesystem import settings
    assert inapp.download_link(link) is None
    with app.test_request_context():
        assert any('app link' in p for p in settings.from_form({'app_download_url': link})[1])
        assert settings.from_form({'app_download_url': f' {FLIGHT} '})[0]['APP_DOWNLOAD_URL'] == FLIGHT
        assert not any('app link' in p for p in settings.from_form({'app_download_url': ''})[1])
