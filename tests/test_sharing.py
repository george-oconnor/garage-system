"""Sharing a garage: invitations, joining, switching, leaving, and what only
its owner can do."""
import re
from datetime import datetime, timedelta

import pytest

from garagesystem import db as _db, mail, sharing
from garagesystem.models import Car, Garage, GarageInvite, GarageMember, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login


def _person(name, email, verified=True):
    user = create_user_with_garage(name, email, 'x', verified=verified, last_name='Murphy')
    _db.session.commit()
    return user


@pytest.fixture
def mary(app):
    return _person('Mary', 'mary@example.com')


@pytest.fixture
def car(app):
    car = Car(garage_id=1, registration='201-D-1', make='Saab', model='900', year=2020)
    _db.session.add(car)
    _db.session.commit()
    return car


def _link():
    return re.search(r'https?://[^/]+(/garage/join/\S+)', mail.outbox[-1]['body']).group(1)


def _invite(client, email='mary@example.com'):
    return client.post('/garage/invite', data={'email': email}, follow_redirects=True).get_data(as_text=True)


def test_invite_join_and_work_in_the_garage(app, client, user, mary, car):
    assert 'Invitation sent to mary@example.com' in _invite(client, ' Mary@Example.com ')
    sent = mail.outbox[-1]
    assert sent['to'] == 'mary@example.com' and 'has invited you' in sent['subject'] and 'create a free account' not in sent['body']
    page = client.get('/account').get_data(as_text=True)
    assert 'mary@example.com' in page and 'Invited ' in page
    # Opening the link joins nothing: it is a button
    hers = login(app.test_client(), mary)
    shown = hers.get(_link()).get_data(as_text=True)
    assert 'has invited you to share this garage' in shown and GarageMember.query.filter_by(user_id=mary.id).count() == 1
    assert hers.get(f'/cars/{car.id}').status_code == 404
    assert "You&#39;re in" in hers.post(_link(), follow_redirects=True).get_data(as_text=True)
    # She is working in the shared garage now, and has both in her menu
    assert hers.get(f'/cars/{car.id}').status_code == 200
    menu = hers.get('/cars').get_data(as_text=True)
    assert f'/garage/switch/{mary.own_garage.id}' in menu and '/garage/switch/1' in menu
    # The link works once
    other = login(app.test_client(), _person('Ann', 'ann@example.com'))
    assert 'has been used' in other.get(_link(), follow_redirects=True).get_data(as_text=True)
    # Back to her own garage, where the shared car isn't
    assert hers.post(f'/garage/switch/{mary.own_garage.id}').status_code == 302
    assert hers.get(f'/cars/{car.id}').status_code == 404
    assert hers.post('/garage/switch/999').status_code == 404


def test_only_the_owner_manages_the_garage(app, client, user, mary):
    _invite(client)
    hers = login(app.test_client(), mary)
    hers.post(_link())
    page = hers.get('/account').get_data(as_text=True)
    assert '/garage/leave' in page and 'name="email"' not in page and '/garage/name' not in page
    assert 'Manage membership' not in page
    for path, data in (('/garage/name', {'name': 'Mine now'}), ('/garage/invite', {'email': 'x@example.com'}),
                       (f'/garage/people/{user.id}/remove', {})):
        assert hers.post(path, data=data).status_code == 403, path
    assert _db.session.get(Garage, 1).name != 'Mine now'
    # The owner can rename, and can't be removed or leave
    client.post('/garage/name', data={'name': '  The   Shed '})
    assert _db.session.get(Garage, 1).name == 'The Shed'
    assert client.post(f'/garage/people/{user.id}/remove').status_code == 404
    assert client.post('/garage/leave').status_code == 404


def test_leaving_and_being_removed(app, client, user, mary, car):
    _invite(client)
    hers = login(app.test_client(), mary)
    hers.post(_link())
    assert 'You have left' in hers.post('/garage/leave', follow_redirects=True).get_data(as_text=True)
    assert hers.get(f'/cars/{car.id}').status_code == 404 and len(_db.session.get(Garage, 1).members) == 1
    # Invited again, joined again, then removed by the owner
    _invite(client)
    hers.post(_link())
    assert hers.get(f'/cars/{car.id}').status_code == 200
    assert 'Mary Murphy is no longer in this garage' in client.post(
        f'/garage/people/{mary.id}/remove', follow_redirects=True).get_data(as_text=True)
    assert hers.get(f'/cars/{car.id}').status_code == 404 and hers.get('/cars').status_code == 200


def test_someone_without_an_account_signs_up_then_joins(app, client, user):
    _invite(client, 'new@example.com')
    assert 'create a free account' in mail.outbox[-1]['body']
    link = _link()
    anon = app.test_client()
    page = anon.get(link).get_data(as_text=True)
    assert 'Create a free account to join' in page
    # They sign up elsewhere in the same browser, confirm, and land on the invitation
    from garagesystem import bcrypt
    new = create_user_with_garage('Niamh', 'new@example.com', bcrypt.generate_password_hash('correct horse 9').decode(),
                                  verified=True)
    _db.session.commit()
    back = anon.post('/login', data={'email': 'new@example.com', 'password': 'correct horse 9'})
    assert back.status_code == 302 and back.headers['Location'].endswith(link)
    assert 'Join ' in anon.get(link).get_data(as_text=True)
    anon.post(link)
    assert sharing.garage_of(_db.session.get(User, new.id)).id == 1


def test_invitations_have_limits(app, client, user, mary):
    assert "doesn&#39;t look like an email" in _invite(client, 'nonsense')
    assert 'already in this garage' in _invite(client, user.email)
    _invite(client)
    count = len(mail.outbox)
    assert 'already been invited' in _invite(client)
    assert len(mail.outbox) == count
    # Cancelled: the link stops working
    link = _link()
    client.post(f'/garage/invite/{GarageInvite.query.one().id}/cancel')
    assert 'has been used, cancelled' in login(app.test_client(), mary).get(link, follow_redirects=True).get_data(as_text=True)
    # And it runs out after two weeks
    _invite(client)
    GarageInvite.query.one().date_added = datetime.utcnow() - timedelta(days=15)
    _db.session.commit()
    assert sharing.find(GarageInvite.query.one().token) is None
    with app.test_request_context():
        for n in range(sharing.MAX_WAITING):
            sharing.invite(_db.session.get(Garage, 1), f'p{n}@example.com', user)
    assert 'too many invitations' in _invite(client, 'onemore@example.com')


def test_sharing_goes_with_the_plan(app, client, user, mary, car):
    _invite(client)
    hers = login(app.test_client(), mary)
    hers.post(_link())
    app.config['TIERS_ENFORCED'] = True
    garage = _db.session.get(Garage, 1)
    garage.tier = 'few'
    _db.session.commit()
    # The plan no longer includes sharing: she is back in her own garage, the owner is unaffected
    assert hers.get(f'/cars/{car.id}').status_code == 404 and hers.get('/cars').status_code == 200
    assert '/garage/switch/' not in hers.get('/cars').get_data(as_text=True)
    assert client.get(f'/cars/{car.id}').status_code == 200
    user.is_admin = False
    _db.session.commit()
    page = client.get('/account').get_data(as_text=True)
    assert 'Share this garage' in page and 'name="email"' not in page
    assert client.post('/garage/invite', data={'email': 'x@example.com'}).headers['Location'].endswith('/pricing')
    # On Too Many she is back in
    garage.tier = 'many'
    _db.session.commit()
    assert hers.get(f'/cars/{car.id}').status_code == 200
    assert 'name="email"' in client.get('/account').get_data(as_text=True)


def test_export_and_deletion_are_about_your_own_garage(app, client, user, mary, car):
    from garagesystem.account import delete_account, export_data
    _invite(client)
    hers = login(app.test_client(), mary)
    hers.post(_link())
    mary = _db.session.get(User, mary.id)
    assert mary.garage.id == 1 and export_data(mary)['garage']['id'] == mary.own_garage.id
    assert export_data(mary)['cars'] == []
    own = mary.own_garage.id
    delete_account(mary)
    assert _db.session.get(Garage, 1) is not None and _db.session.get(Garage, own) is None
    assert len(_db.session.get(Garage, 1).members) == 1 and Car.query.count() == 1
