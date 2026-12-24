import json
import re

import pytest

from tests.factories import make_car


@pytest.fixture
def anon(app):
    app.config['CANONICAL_HOST'] = ''      # tests talk to localhost; no redirect
    app.config['SITE_URL'] = 'https://cars.example'
    app.config['SYSTEM'] = 'PRODUCTION'    # development is noindex throughout
    return app.test_client()


def _head(html):
    return html.split('</head>')[0]


def test_front_page_has_what_a_search_result_needs(anon):
    head = _head(anon.get('/').get_data(as_text=True))
    assert '<title>Too Many Cars: look up your car and track its NCT, tax and servicing</title>' in head
    assert '<link rel="canonical" href="https://cars.example/">' in head
    assert head.count('name="description"') == 1 and head.count('property="og:title"') == 1
    assert 'property="og:image" content="https://cars.example/static/share.png"' in head
    assert 'name="robots"' not in head
    data = json.loads(re.search(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', head, re.S).group(1))
    kinds = {node['@type']: node for node in data['@graph']}
    assert kinds['WebApplication']['offers']['price'] == '0' and kinds['WebSite']['url'] == 'https://cars.example/'


def test_policies_and_login_are_indexable_with_their_own_address(anon):
    for path in ('/privacy', '/terms', '/login'):
        head = _head(anon.get(path).get_data(as_text=True))
        assert f'<link rel="canonical" href="https://cars.example{path}">' in head, path
        assert 'name="description"' in head and 'name="robots"' not in head, path


def test_private_and_secret_pages_are_noindex(app, anon, client, db):
    car = make_car()
    db.session.commit()
    for response in (client.get('/dashboard'), client.get(f'/cars/{car.id}'), client.get('/account'),
                     anon.get('/reset_password'), anon.get('/reminders/off/nope')):
        head = _head(response.get_data(as_text=True))
        assert '<meta name="robots" content="noindex">' in head
        assert 'rel="canonical"' not in head and 'og:image' not in head
    # The front page is the same page whoever asks, so it reads the same to a search engine
    assert 'noindex' not in _head(client.get('/').get_data(as_text=True))


def test_sitemap_lists_public_pages_and_follows_sign_up(app, anon):
    xml = anon.get('/sitemap.xml')
    assert xml.mimetype == 'application/xml'
    locs = re.findall(r'<loc>([^<]+)</loc>', xml.get_data(as_text=True))
    assert locs == ['https://cars.example/', 'https://cars.example/login',
                    'https://cars.example/privacy', 'https://cars.example/terms']
    app.config['REGISTRATION_OPEN'] = True
    locs = re.findall(r'<loc>([^<]+)</loc>', anon.get('/sitemap.xml').get_data(as_text=True))
    assert 'https://cars.example/register' in locs
    assert 'rel="canonical" href="https://cars.example/register"' in anon.get('/register').get_data(as_text=True)


def test_robots_allows_only_public_pages_and_names_the_sitemap(app, anon):
    body = anon.get('/robots.txt').get_data(as_text=True)
    assert 'Allow: /$' in body and 'Allow: /privacy' in body and 'Allow: /login' in body
    assert 'Allow: /register' not in body and 'Disallow: /\n' in body
    assert 'Sitemap: https://cars.example/sitemap.xml' in body
    assert anon.get('/robots.txt').headers['Cache-Control'] == 'public, max-age=300'
    app.config['REGISTRATION_OPEN'] = True
    assert 'Allow: /register' in anon.get('/robots.txt').get_data(as_text=True)
    app.config['SYSTEM'] = 'DEVELOPMENT'
    assert anon.get('/robots.txt').get_data(as_text=True) == 'User-agent: *\nDisallow: /\n'


def test_google_verification_tag_only_when_configured(app, anon):
    assert 'google-site-verification' not in anon.get('/').get_data(as_text=True)
    app.config['GOOGLE_SITE_VERIFICATION'] = 'abc123'
    assert '<meta name="google-site-verification" content="abc123">' in anon.get('/').get_data(as_text=True)


def test_share_image_is_served(anon):
    image = anon.get('/static/share.png')
    assert image.status_code == 200 and image.mimetype == 'image/png'


def test_public_pages_answer_head_requests(app):
    """Uptime monitors and link checkers ask with HEAD. The front page builds
    its search-engine data from the same values, and used to fall over."""
    anon = app.test_client()
    for url in ('/', '/login', '/privacy', '/terms'):
        assert anon.head(url).status_code == 200, url
