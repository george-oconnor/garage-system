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


def test_front_page_and_dashboard_have_their_own_addresses(app, client, db):
    from datetime import date
    from garagesystem.models import ServiceEvent
    car = make_car(registration='201D12345')
    db.session.add(ServiceEvent(car_id=car.id, title='NCT', event_type='NCT', date=date(2024, 1, 5), nct_result='Fail'))
    db.session.commit()
    # "/" is the public page for everyone; someone logged in is shown the way to their dashboard, not asked to sign up
    front = client.get('/').get_data(as_text=True)
    assert 'Too many cars?' in front and '<h1>Dashboard</h1>' not in front
    assert 'href="/dashboard"' in front and 'Go to your dashboard' in front
    assert 'Create a free account' not in front and 'action="/lookup"' not in front
    # The logo leads to the front page from anywhere, logged in or not: "Dashboard" in the menu is the way back in
    for page in (front, client.get('/dashboard').get_data(as_text=True), app.test_client().get('/').get_data(as_text=True)):
        assert 'class="navbar-brand d-flex align-items-center" href="/"' in page
    # The dashboard's old address still arrives, and a visitor is sent to log in
    old = client.get('/home')
    assert old.status_code == 301 and old.headers['Location'].endswith('/dashboard')
    assert '/login' in app.test_client().get('/dashboard').headers['Location']
    for url in ('/dashboard',):
        page = client.get(url, follow_redirects=True).get_data(as_text=True)
        assert '<h1>Dashboard</h1>' in page and 'Add a car' in page and 'Create a free account' not in page
        # The same look as the garage: tiles with buttons, then cards.
        assert 'href="/attention"' in page and '<h2>Your cars</h2>' in page and 'stat-card' not in page
        tiles = page[page.index('class="cp-tiles"'):page.index('class="cp-cols"')]
        assert tiles.index('>Cars<') < tiles.index('>Needs attention<') < tiles.index('>Jobs to do<') < tiles.index('>Spent on them<')


def test_new_account_is_welcomed(client):
    page = client.get('/dashboard').get_data(as_text=True)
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


def test_footer_has_columns_of_links(app, client):
    """Reports while they are sold, the garage's own links for whoever is looking, and the site's."""
    footer = lambda page: page[page.index('<footer'):page.index('</footer>')]
    out = footer(app.test_client().get('/').get_data(as_text=True))
    for heading in ('<h2>Your garage</h2>', '<h2>Too Many Cars</h2>'):
        assert heading in out, heading
    for link in ('href="/login"', 'href="/privacy"', 'href="/terms"', 'href="/"'):
        assert link in out, link
    assert 'href="/dashboard"' not in out and '<h2>Reports</h2>' not in out          # nothing is sold in this test
    mine = footer(client.get('/cars').get_data(as_text=True))
    for link in ('href="/dashboard"', 'href="/cars"', 'href="/account"'):
        assert link in mine, link
    assert 'href="/register"' not in mine and 'href="/login"' not in mine
