"""The people in a garage and its name, on the app's own screens
(api.routes). The rules are sharing.py's, tested in test_sharing.py."""
import pytest

from garagesystem import db as _db, mail, sharing
from garagesystem.api import sign_in
from garagesystem.models import Car, Garage, GarageInvite, User
from garagesystem.tenancy import create_user_with_garage


@pytest.fixture
def phones(app):
    """Sam, who owns a shared garage, and Mary, who hasn't joined it yet."""
    def phone(first, last):
        user = create_user_with_garage(first, f'{first.lower()}@example.com', 'x', verified=True, last_name=last)
        _db.session.commit()
        _, key = sign_in(user, 'iPhone')
        client = app.test_client()

        def call(method, where, **sent):
            return client.open('/api/v1' + where, method=method, json=sent or None,
                               headers={'Authorization': f'Bearer {key}'})
        call.id, call.garage = user.id, user.garage.id
        return call
    return phone('Sam', 'Byrne'), phone('Mary', 'Murphy')


def _join(sam, mary):
    assert sam('POST', '/garage/invites', email='mary@example.com').status_code == 201
    invite = GarageInvite.query.filter_by(accepted_at=None).one()
    sharing.accept(invite, _db.session.get(User, mary.id))


def test_the_owner_sees_and_runs_the_garage(phones):
    sam, mary = phones
    assert 'people' in sam('GET', '/garage').json['can']
    body = sam('GET', '/garage/people').json
    assert body['people'] == [{'id': sam.id, 'name': 'Sam Byrne', 'role': 'owner', 'you': True}]
    assert body['can_invite'] and body['invites'] == [] and [g['here'] for g in body['garages']] == [True]
    assert sam('PUT', '/garage', name='  The   Shed ').json['garage']['name'] == 'The Shed'
    assert sam('PUT', '/garage', name='  ').status_code == 400
    # Inviting emails the link, and the answer has it waiting
    invited = sam('POST', '/garage/invites', email=' New@Example.com ')
    assert invited.status_code == 201 and [i['email'] for i in invited.json['invites']] == ['new@example.com']
    assert mail.outbox[-1]['to'] == 'new@example.com' and '/garage/join/' in mail.outbox[-1]['body']
    again = sam('POST', '/garage/invites', email='new@example.com')
    assert again.status_code == 409 and 'already been invited' in again.json['error']['message']
    assert sam('POST', '/garage/invites', email='nonsense').status_code == 409
    assert sam('DELETE', f"/garage/invites/{invited.json['invites'][0]['id']}").json['invites'] == []
    # They join, then are removed. The owner can't be, and can't leave
    _join(sam, mary)
    assert [p['name'] for p in sam('GET', '/garage/people').json['people']] == ['Sam Byrne', 'Mary Murphy']
    assert sam('DELETE', f'/garage/people/{sam.id}').status_code == 404
    assert sam('POST', '/garage/leave').status_code == 409
    assert len(sam('DELETE', f'/garage/people/{mary.id}').json['people']) == 1
    assert mary('GET', '/garage').json['garage']['id'] == mary.garage


def test_a_member_switches_and_leaves_and_changes_nothing(phones):
    sam, mary = phones
    _db.session.add(Car(garage_id=sam.garage, registration='201D1', make='Saab', model='900'))
    _db.session.commit()
    _join(sam, mary)
    sam('POST', '/garage/invites', email='other@example.com')
    body = mary('GET', '/garage/people').json
    assert body['garage']['role'] == 'member' and body['invites'] == [] and not body['can_invite']
    assert 'sam@example.com' not in str(body) and 'other@example.com' not in str(body)
    waiting = GarageInvite.query.filter_by(accepted_at=None).one().id
    for method, path, sent in (('PUT', '/garage', {'name': 'Mine'}), ('POST', '/garage/invites', {'email': 'x@example.com'}),
                               ('DELETE', f'/garage/invites/{waiting}', {}), ('DELETE', f'/garage/people/{sam.id}', {})):
        refused = mary(method, path, **sent)
        assert refused.status_code == 403 and refused.json['error']['code'] == 'not_allowed', path
    assert _db.session.get(Garage, sam.garage).name != 'Mine'
    # Her own garage and back
    first = mary('GET', '/garage').json
    assert len(first['cars']) == 1
    assert [(g['id'], g['here']) for g in first['garages']] == [(mary.garage, False), (sam.garage, True)]
    assert mary('POST', '/garage/switch', id=mary.garage).json['garage']['id'] == mary.garage
    assert mary('GET', '/garage').json['cars'] == []
    # From her own garage, Sam's invitations and people aren't hers to touch
    assert mary('DELETE', f'/garage/invites/{waiting}').status_code == 404
    assert mary('DELETE', f'/garage/people/{sam.id}').status_code == 404
    assert mary('POST', '/garage/switch', id=1).status_code == 404
    assert mary('POST', '/garage/switch', id=sam.garage).status_code == 200
    left = mary('POST', '/garage/leave').json
    assert left['garage']['id'] == mary.garage and len(left['garages']) == 1
    assert mary('POST', '/garage/switch', id=sam.garage).status_code == 404


def test_sharing_needs_the_plan_for_it(app, phones):
    sam, _ = phones
    app.config['TIERS_ENFORCED'] = True
    assert not sam('GET', '/garage/people').json['can_invite']
    refused = sam('POST', '/garage/invites', email='mary@example.com')
    assert refused.status_code == 403 and refused.json['error']['code'] == 'plan' and GarageInvite.query.count() == 0


def test_reminder_emails(phones):
    sam, _ = phones
    assert sam('GET', '/me').json['user']['reminder_emails'] is True
    assert sam('PUT', '/account/reminders', emails=False).json['user']['reminder_emails'] is False
    assert _db.session.get(User, sam.id).reminder_emails is False
    assert sam('PUT', '/account/reminders', emails='no').status_code == 400


def test_an_older_app_is_taken_to_the_account_page(app, phones, user):
    sam, _ = phones
    def lands(url):
        return app.test_client().get(url.replace('http://localhost', '')).headers['Location']
    assert lands(sam('POST', '/web-link', path='/settings').json['url']).endswith('/account')
    # The site's administrator still gets the site's settings
    _, key = sign_in(user, 'iPhone')
    link = app.test_client().post('/api/v1/web-link', json={'path': '/settings'}, headers={'Authorization': f'Bearer {key}'})
    assert lands(link.json['url']).endswith('/settings')


# ── Notifications, name and password ────────────────────────

def test_a_switch_for_each_kind_of_notice(phones):
    sam, _ = phones
    everything = {'push': {'reminders': True, 'reports': True, 'gifts': True}, 'email': {'reminders': True, 'reports': True}}
    assert sam('GET', '/me').json['user']['notifications'] == everything
    now = sam('PUT', '/account/notifications', push={'gifts': False}, email={'reminders': False}).json['user']
    assert now['notifications'] == {'push': {'reminders': True, 'reports': True, 'gifts': False}, 'email': {'reminders': False, 'reports': True}}
    assert now['reminder_emails'] is False                          # the same switch as the site's own
    for wrong in ({'push': {'gifts': 'no'}}, {'push': {'adverts': True}}, {'email': {'gifts': True}}, {'email': True}):
        assert sam('PUT', '/account/notifications', **wrong).status_code == 400
    # One bad switch changes none of them
    assert sam('PUT', '/account/notifications', push={'reports': False}, email={'gifts': True}).status_code == 400
    assert sam('GET', '/me').json['user']['notifications']['push']['reports'] is True


def test_changing_the_name(phones):
    sam, _ = phones
    assert 'account' in sam('GET', '/garage').json['can']
    user = sam('PUT', '/account/name', first_name=' Samantha ', last_name="O'Byrne").json['user']
    assert (user['first_name'], user['last_name']) == ('Samantha', "O'Byrne")
    for wrong, field in (({'first_name': 'Sam'}, 'last_name'), ({'first_name': '<b>', 'last_name': 'Byrne'}, 'first_name')):
        answer = sam('PUT', '/account/name', **wrong)
        assert answer.status_code == 400 and answer.json['error']['field'] == field
    assert _db.session.get(User, sam.id).first_name == 'Samantha'


def test_changing_the_password(app, phones):
    from garagesystem import bcrypt
    sam, mary = phones
    user = _db.session.get(User, sam.id)
    user.password = bcrypt.generate_password_hash('old password').decode()
    _db.session.commit()
    _, other = sign_in(user, 'Old iPhone')
    refused = sam('PUT', '/account/password', current='a guess', password='new password')
    assert refused.status_code == 403 and refused.json['error']['code'] == 'wrong_password'
    short = sam('PUT', '/account/password', current='old password', password='short')
    assert short.status_code == 400 and short.json['error']['field'] == 'password'
    assert sam('PUT', '/account/password', password='new password').status_code == 400 and mail.outbox == []
    assert sam('PUT', '/account/password', current='old password', password='new password').status_code == 200
    assert bcrypt.check_password_hash(_db.session.get(User, sam.id).password, 'new password')
    assert [m['to'] for m in mail.outbox] == ['sam@example.com'] and 'password was changed' in mail.outbox[0]['subject']
    # This phone stays signed in, the other doesn't, and nobody else's is touched
    assert sam('GET', '/me').status_code == 200 and mary('GET', '/me').status_code == 200
    assert app.test_client().get('/api/v1/me', headers={'Authorization': f'Bearer {other}'}).status_code == 401
