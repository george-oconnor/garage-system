"""Public sign-up: closed by default, email verification, no account leaks, limits."""
import re

import pytest

from garagesystem import bcrypt, db as _db, limiter, mail
from garagesystem.models import Garage, User
from garagesystem.tenancy import create_user_with_garage
from garagesystem.users.utils import safe_next
from tests.conftest import login

FORM = {'first_name': 'Mary', 'last_name': "O'Brien", 'email': 'Mary@Example.com', 'password': 'correct horse', 'confirm_password': 'correct horse',
        'accept_terms': 'y'}


@pytest.fixture
def anon(app):
    return app.test_client()


@pytest.fixture
def open_signup(app):
    app.config['REGISTRATION_OPEN'] = True


def _link(path_start):
    """The link from the last email sent, as a path."""
    return re.search(r'https?://[^/]+(%s\S+)' % path_start, mail.outbox[-1]['body']).group(1)


def _log_in(client, email='mary@example.com', password='correct horse', **kw):
    return client.post('/login', data={'email': email, 'password': password}, **kw)


def test_signup_is_closed_by_default(anon):
    assert 'Create an account' not in anon.get('/login').get_data(as_text=True)
    r = anon.post('/register', data=FORM)
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    assert User.query.count() == 1 and mail.outbox == []


def test_signup_verify_login(anon, open_signup):
    assert 'Create an account' in anon.get('/login').get_data(as_text=True)
    r = anon.post('/register', data=FORM)
    assert r.status_code == 200 and 'Check your email' in r.get_data(as_text=True)

    user = User.query.filter_by(email='mary@example.com').one()
    assert user.email == 'mary@example.com' and not user.is_verified and not user.is_admin
    assert user.garage is not None and user.garage.id != 1          # their own garage
    assert user.memberships[0].role == 'owner'
    assert mail.outbox[-1]['to'] == 'mary@example.com'

    # Can't log in until the address is confirmed
    r = _log_in(anon, follow_redirects=True)
    assert 'confirm your email address first' in r.get_data(as_text=True)
    assert anon.get('/cars').status_code == 302

    # Opening the link (as a mail scanner does) only asks; the button confirms
    r = anon.get(_link('/verify/'))
    assert r.status_code == 200 and 'Confirm my email' in r.get_data(as_text=True)
    assert 'mary@example.com' in r.get_data(as_text=True)
    assert not _db.session.get(User, user.id).is_verified
    assert 'confirm your email address first' in _log_in(anon, follow_redirects=True).get_data(as_text=True)

    r = anon.post(_link('/verify/'), follow_redirects=True)
    assert 'Email confirmed' in r.get_data(as_text=True)
    assert _db.session.get(User, user.id).is_verified

    # By email, in any case
    assert _log_in(anon).headers['Location'].endswith('/dashboard')
    assert anon.get('/cars').status_code == 200
    again = anon.application.test_client()
    assert _log_in(again, email='MARY@example.com').headers['Location'].endswith('/dashboard')
    # A new account sees an empty garage, not the first user's
    assert anon.get('/').status_code == 200 and anon.get('/settings').status_code == 403


def test_unverified_login_resends_link_but_not_repeatedly(anon, open_signup):
    anon.post('/register', data=FORM)
    assert len(mail.outbox) == 1
    _log_in(anon)                       # too soon after the first: no second email
    assert len(mail.outbox) == 1
    user = User.query.filter_by(email='mary@example.com').one()
    user.verification_sent_at = None
    _db.session.commit()
    _log_in(anon)
    assert len(mail.outbox) == 2
    # A wrong password never sends anything
    _log_in(anon, password='wrong wrong')
    assert len(mail.outbox) == 2


def test_signup_does_not_reveal_existing_emails(anon, open_signup):
    """Signing up with a registered address looks exactly like a new sign-up."""
    r = anon.post('/register', data={**FORM, 'first_name': 'Someone', 'email': 'TESTER@example.com'})
    assert r.status_code == 200 and 'Check your email' in r.get_data(as_text=True)
    assert User.query.count() == 1 and Garage.query.count() == 1
    assert mail.outbox[-1]['to'] == 'tester@example.com' and 'already has one' in mail.outbox[-1]['body']
    # The existing account's password is untouched
    assert User.query.one().password == 'x'


def test_signup_validation(anon, open_signup):
    for change in ({'first_name': ''}, {'last_name': '  '}, {'first_name': '<b>Mary'}, {'last_name': 'x' * 61},
                   {'first_name': 'see http://spam.example'}, {'email': 'nope'},
                   {'password': 'short', 'confirm_password': 'short'}, {'confirm_password': 'different one'},
                   {'password': 'x' * 73, 'confirm_password': 'x' * 73}):
        r = anon.post('/register', data={**FORM, **change})
        assert 'Check your email' not in r.get_data(as_text=True), change
    assert User.query.count() == 1 and mail.outbox == []


def test_bad_or_reused_verification_links(anon, open_signup):
    anon.post('/register', data=FORM)
    link = _link('/verify/')
    assert 'invalid or has expired' in anon.get('/verify/not-a-token', follow_redirects=True).get_data(as_text=True)
    assert 'invalid or has expired' in anon.get(link[:-3] + 'abc', follow_redirects=True).get_data(as_text=True)
    assert not User.query.filter_by(email='mary@example.com').one().is_verified
    assert 'invalid or has expired' in anon.post('/verify/not-a-token', follow_redirects=True).get_data(as_text=True)
    anon.post(link)
    assert User.query.filter_by(email='mary@example.com').one().is_verified
    assert 'Email confirmed' in anon.get(link, follow_redirects=True).get_data(as_text=True)   # harmless twice
    # A password-reset token is not a verification token, or the other way round
    user = User.query.filter_by(email='mary@example.com').one()
    assert User.verify_verification_token(user.get_reset_token()) is None
    assert User.verify_reset_token(user.get_verification_token()) is None


def test_password_reset_confirms_the_address(anon, open_signup):
    anon.post('/register', data=FORM)
    anon.post('/reset_password', data={'email': 'mary@example.com'})
    anon.post(_link('/reset_password/'), data={'password': 'brand new pass', 'confirm_password': 'brand new pass'})
    assert User.query.filter_by(email='mary@example.com').one().is_verified
    assert _log_in(anon, password='brand new pass').headers['Location'].endswith('/dashboard')


def test_password_reset_is_followed_by_a_notice(anon, open_signup):
    anon.post('/register', data=FORM)
    anon.post('/reset_password', data={'email': 'mary@example.com'})
    link = _link('/reset_password/')
    before = len(mail.outbox)
    # A failed attempt (passwords don't match) changes nothing and sends nothing
    anon.post(link, data={'password': 'brand new pass', 'confirm_password': 'different'})
    assert len(mail.outbox) == before
    anon.post(link, data={'password': 'brand new pass', 'confirm_password': 'brand new pass'})
    assert len(mail.outbox) == before + 1
    notice = mail.outbox[-1]
    assert notice['to'] == 'mary@example.com'
    assert 'your password was changed' in notice['subject']
    assert '/reset_password' in notice['body'] and 'brand new pass' not in notice['body']


def test_turnstile_is_required_when_configured(app, anon, open_signup, monkeypatch):
    app.config.update(TURNSTILE_SITE_KEY='site', TURNSTILE_SECRET_KEY='secret')
    assert 'cf-turnstile' in anon.get('/register').get_data(as_text=True)

    calls = []

    class Reply:
        def __init__(self, ok): self.ok = ok
        def json(self): return {'success': self.ok}

    def fake_post(url, data=None, timeout=None):
        calls.append(data)
        return Reply(data['response'] == 'good')

    monkeypatch.setattr('garagesystem.users.utils.requests.post', fake_post)
    anon.post('/register', data=FORM)                                         # no token: not even asked
    anon.post('/register', data={**FORM, 'cf-turnstile-response': 'bad'})
    assert User.query.count() == 1 and len(calls) == 1
    anon.post('/register', data={**FORM, 'cf-turnstile-response': 'good'})
    assert User.query.count() == 2 and calls[-1]['secret'] == 'secret'


def test_signup_stays_closed_without_its_prerequisites(app, anon, open_signup):
    """Outside tests, REGISTRATION_OPEN alone isn't enough."""
    from garagesystem.users.utils import registration_open
    app.config.update(TESTING=False, SYSTEM='PRODUCTION', MSGRAPH_SENDER='', SMTP_HOST='', MAIL_BACKEND='')
    with app.test_request_context():
        assert not registration_open()                       # no way to send email
        app.config['SMTP_HOST'] = 'smtp.example.com'
        assert not registration_open()                       # the policy can't say who runs the site
        app.config.update(LEGAL_OPERATOR='Someone', LEGAL_CONTACT_EMAIL='privacy@example.com')
        assert not registration_open()                       # no Turnstile
        app.config.update(TURNSTILE_SITE_KEY='a', TURNSTILE_SECRET_KEY='b')
        assert registration_open()
    app.config['TESTING'] = True


def test_first_account_is_admin_and_verified(app, anon):
    """First-time setup on an empty site still works with sign-up closed."""
    for user in User.query.all():
        _db.session.delete(user)
    _db.session.commit()
    assert anon.get('/login').headers['Location'].endswith('/register')
    r = anon.post('/register', data=FORM)
    assert r.status_code == 302
    user = User.query.one()
    assert user.is_admin and user.is_verified and mail.outbox == []


def test_redirect_after_login_stays_on_site(app, anon):
    user = User.query.one()
    user.password = bcrypt.generate_password_hash('correct horse').decode()
    _db.session.commit()
    r = anon.post('/login?next=https://evil.example/x', data={'email': 'tester@example.com', 'password': 'correct horse'})
    assert r.headers['Location'].endswith('/dashboard') and 'evil' not in r.headers['Location']
    anon.get('/logout')
    r = anon.post('/login?next=/board', data={'email': 'tester@example.com', 'password': 'correct horse'})
    assert r.headers['Location'].endswith('/board')
    for bad in ('//evil.example', '/\\evil.example', 'https://evil.example', 'javascript:alert(1)', 'board'):
        assert safe_next(bad, '/dashboard') == '/dashboard', bad
    assert safe_next('/cars/3?tab=fuel', '/dashboard') == '/cars/3?tab=fuel'


def test_board_next_field_stays_on_site(client):
    r = client.post('/board/tasks/new', data={'title': 'x', 'car_id': 0, 'status': 'todo', 'priority': 'normal',
                                              'due_mileage_unit': 'km', 'next': 'https://evil.example/'})
    assert r.headers['Location'].endswith('/board')


def test_login_is_rate_limited(app, anon):
    limiter.enabled = True
    limiter.reset()
    try:
        codes = [_log_in(anon, email='tester@example.com', password='wrong').status_code for _ in range(12)]
        assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]
        # Per account as well as per address: a different visitor is locked out of that account too
        assert _log_in(anon, email='tester@example.com', password='wrong',
                       headers={'CF-Connecting-IP': '203.0.113.9'}).status_code == 429
        # ...but can still try their own
        assert _log_in(anon, email='someone@example.com', password='wrong',
                       headers={'CF-Connecting-IP': '203.0.113.9'}).status_code == 200
        assert 'Too many attempts' in _log_in(anon, email='tester@example.com').get_data(as_text=True)
    finally:
        limiter.enabled = False
        limiter.reset()


def test_signup_is_rate_limited(app, anon, open_signup):
    limiter.enabled = True
    limiter.reset()
    try:
        codes = [anon.post('/register', data={**FORM, 'email': f'u{i}@example.com'}).status_code
                 for i in range(6)]
        assert codes == [200] * 5 + [429]
        assert User.query.count() == 6
    finally:
        limiter.enabled = False
        limiter.reset()


def test_signup_takes_a_name_and_the_email_is_the_login(anon, open_signup):
    page = anon.get('/register').get_data(as_text=True)
    assert 'name="first_name"' in page and 'name="last_name"' in page and 'name="username"' not in page
    assert 'name="username"' not in anon.get('/login').get_data(as_text=True)

    anon.post('/register', data={**FORM, 'first_name': '  Mary ', 'last_name': " O'Brien "})
    user = User.query.filter_by(email='mary@example.com').one()
    assert (user.first_name, user.last_name, user.full_name, user.display_name) == ('Mary', "O'Brien", "Mary O'Brien", 'Mary')
    assert user.memberships[0].garage.name == "Mary's garage"
    assert mail.outbox[-1]['body'].startswith('Hi Mary,')

    # Two people can share a name
    anon.post('/register', data={**FORM, 'email': 'mary2@example.com'})
    assert User.query.filter_by(first_name='Mary').count() == 2

    # The old username no longer logs anyone in
    assert 'Invalid email or password' in _log_in(anon, email='tester').get_data(as_text=True)
