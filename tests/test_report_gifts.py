"""A free report set aside for an address with no account yet (vouchers.set_aside)."""
import re

import pytest

from garagesystem import db as _db, mail, vouchers
from garagesystem.models import ReportGift, ReportVoucher, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.test_signup import FORM


@pytest.fixture
def anon(app):
    app.config['REGISTRATION_OPEN'] = True
    return app.test_client()


@pytest.fixture
def admin(app, client, user):
    user.is_admin = True
    _db.session.commit()
    return client


def give(who, email='Mary@Example.com', kind='history_check'):
    return who.post('/settings/free-report', data={'email': email, 'kind': kind}, follow_redirects=True).get_data(as_text=True)


def link(start):
    return re.search(r'https?://[^/]+(%s\S+)' % start, mail.outbox[-1]['body']).group(1)


def test_it_is_theirs_once_they_sign_up_and_confirm(app, admin, anon):
    for _ in range(2):                                      # twice is once
        assert 'mary@example.com gets a free History Check once they sign up' in give(admin)
    give(admin, kind='valuation')
    give(admin, 'pat@example.com')
    assert ReportGift.query.count() == 3 and not mail.outbox        # nobody is written to
    page = admin.get('/settings').get_data(as_text=True)
    assert 'pat@example.com' in page and page.count('/take-back"') == 3

    anon.post('/register', data=FORM)
    mary = User.query.filter_by(email='mary@example.com').one()
    assert not ReportVoucher.query.count()                  # not before the address is shown to be theirs
    anon.get(link('/verify/'))
    assert not ReportVoucher.query.count()
    page = anon.post(link('/verify/'), follow_redirects=True).get_data(as_text=True)
    assert 'You have a free History Check and a free Valuation.' in page
    assert {v.kind for v in vouchers.waiting(mary)} == {'history_check', 'valuation'}
    assert [g.email for g in ReportGift.query] == ['pat@example.com']
    anon.post(link('/verify/'))                             # the link again gives nothing more
    assert ReportVoucher.query.count() == 2


def test_a_password_reset_confirms_the_address_too(app, admin, anon):
    give(admin)
    anon.post('/register', data=FORM)
    anon.post('/reset_password', data={'email': 'mary@example.com'})
    anon.post(link('/reset_password/'), data={'password': 'another horse', 'confirm_password': 'another horse'})
    mary = User.query.filter_by(email='mary@example.com').one()
    assert mary.is_verified and vouchers.held(mary, 'history_check') and not ReportGift.query.count()


def test_someone_with_an_account_gets_it_at_once(app, admin, user):
    pat = create_user_with_garage('Pat', 'pat@example.com', 'x', verified=True)
    _db.session.commit()
    assert 'already has an account, and has a free History Check' in give(admin, 'PAT@example.com')
    assert vouchers.held(pat, 'history_check') and not ReportGift.query.count()
    # One who hasn't confirmed waits like anyone else; an administrator has no use for one
    create_user_with_garage('Sam', 'sam@example.com', 'x')
    _db.session.commit()
    assert 'once they sign up and confirm' in give(admin, 'sam@example.com')
    assert "doesn&#39;t need one" in give(admin, user.email) and ReportVoucher.query.count() == 1


def test_it_can_be_taken_back_and_only_an_administrator_may(app, admin):
    give(admin)
    gift = ReportGift.query.one()
    create_user_with_garage('Pat', 'pat@example.com', 'x', verified=True)
    _db.session.commit()
    pat = login(app.test_client(), User.query.filter_by(email='pat@example.com').one())
    assert pat.post('/settings/free-report', data={'email': 'a@example.com', 'kind': 'valuation'}).status_code == 403
    assert pat.post(f'/settings/free-report/{gift.id}/take-back').status_code == 403 and ReportGift.query.count() == 1
    assert 'no longer has a free report' in admin.post(f'/settings/free-report/{gift.id}/take-back', follow_redirects=True).get_data(as_text=True)
    assert not ReportGift.query.count()
    assert "doesn&#39;t look right" in give(admin, 'nonsense') and not ReportGift.query.count()
    assert admin.post('/settings/free-report', data={'email': 'a@example.com', 'kind': 'schedule'}).status_code == 400
