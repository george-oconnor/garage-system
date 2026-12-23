"""The public front page and the name."""
from garagesystem import mail
from garagesystem.models import User
from garagesystem.users.utils import send_password_reset_email
from tests.factories import make_car


def test_front_page_is_public_and_leaks_nothing(app, client):
    make_car(registration='201D12345')
    anon = app.test_client()
    r = anon.get('/')
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert 'Too Many Cars' in page and 'Garage System' not in page
    assert '/login' in page and '/privacy' in page
    assert '201D12345' not in page and 'tester' not in page       # nothing of anyone's
    assert '/register' not in page and 'opening soon' in page     # sign-up is closed


def test_front_page_offers_signup_once_open(app):
    app.config['REGISTRATION_OPEN'] = True
    page = app.test_client().get('/').get_data(as_text=True)
    assert 'Create a free account' in page and '/register' in page and 'opening soon' not in page


def test_logged_in_front_page_is_the_dashboard(client):
    make_car(registration='201D12345')
    for url in ('/', '/home'):
        page = client.get(url).get_data(as_text=True)
        assert '<h1>Dashboard</h1>' in page and 'Add a car' in page and 'Create a free account' not in page
        # The same look as the garage: tiles with buttons, then cards.
        assert 'href="/attention"' in page and '<h2>Your cars</h2>' in page and 'stat-card' not in page
        tiles = page[page.index('class="cp-tiles"'):page.index('class="cp-cols"')]
        assert tiles.index('>Cars<') < tiles.index('>Needs attention<') < tiles.index('>Jobs to do<') < tiles.index('>Spent on them<')


def test_new_account_is_welcomed(client):
    page = client.get('/').get_data(as_text=True)
    assert 'Welcome to Too Many Cars' in page and 'Add your first car' in page and 'cp-tiles' not in page


def test_name_is_used_in_email_and_can_be_overridden(app, client):
    send_password_reset_email(User.query.first(), 'https://example.com/reset')
    assert mail.outbox[-1]['subject'].startswith('Too Many Cars:')
    app.config['APP_NAME'] = 'Something Else'
    assert 'Something Else' in app.test_client().get('/login').get_data(as_text=True)


def test_footer_credits_georgeoc_with_utm_tags(app, client):
    link = ('https://georgeoc.com/?utm_source=toomanycars.ie&amp;utm_medium=referral'
            '&amp;utm_campaign=powered-by&amp;utm_content=footer')
    for c, url in ((app.test_client(), '/'), (app.test_client(), '/login'), (client, '/cars')):
        page = c.get(url).get_data(as_text=True)
        assert 'Powered by' in page and link in page, url
