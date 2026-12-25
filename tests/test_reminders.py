from datetime import date, timedelta

import pytest

from garagesystem import mail
from garagesystem.account import delete_account, export_data
from garagesystem.board.utils import sync_auto_tasks
from garagesystem.models import ReminderSent, Task
from garagesystem.reminders import send_reminders, unsubscribe_token
from garagesystem.tenancy import create_user_with_garage
from tests.factories import make_car, make_event

TODAY = date(2026, 6, 1)


@pytest.fixture(autouse=True)
def site(app):
    app.config['CANONICAL_HOST'] = 'cars.example'


def new_car(**kw):
    """Too new to need an NCT, so only what the test sets up is due."""
    kw.setdefault('year', TODAY.year)
    return make_car(**kw)


def tax(car, expires_in, paid_days_ago=340):
    return make_event(car, TODAY - timedelta(days=paid_days_ago), 'Tax',
                      expiry_date=TODAY + timedelta(days=expires_in))


def test_due_soon_item_is_emailed_once(db, user):
    car = new_car()
    tax(car, 10)
    db.session.commit()

    result = send_reminders(TODAY)
    assert (result['emails'], result['items'], result['failed']) == (1, 1, 0)
    msg = mail.outbox[0]
    assert msg['to'] == user.email
    assert 'Motor tax renewal' in msg['subject'] and car.registration in msg['subject']
    assert 'in 10 days' in msg['body']
    assert 'https://cars.example/board' in msg['body']
    assert 'https://cars.example/reminders/off/' in msg['body']

    # The next night says nothing new
    assert send_reminders(TODAY + timedelta(days=1))['emails'] == 0
    assert len(mail.outbox) == 1


def test_second_email_when_it_goes_overdue_then_silence(db):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    send_reminders(TODAY)

    later = TODAY + timedelta(days=11)
    assert send_reminders(later)['emails'] == 1
    assert mail.outbox[1]['subject'].startswith('Overdue: Motor tax renewal')
    assert '1 day ago' in mail.outbox[1]['body']
    assert send_reminders(later + timedelta(days=30))['emails'] == 0
    assert {r.stage for r in ReminderSent.query.all()} == {'soon', 'overdue'}


def test_renewing_starts_a_new_cycle(db):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    send_reminders(TODAY)

    make_event(car, TODAY, 'Tax', expiry_date=TODAY + timedelta(days=365))
    db.session.commit()
    assert send_reminders(TODAY + timedelta(days=1))['emails'] == 0
    # ...until the new one comes round
    assert send_reminders(TODAY + timedelta(days=340))['emails'] == 1
    assert len(mail.outbox) == 2


def test_nothing_due_sends_nothing(db):
    car = new_car()
    tax(car, 200, paid_days_ago=100)
    db.session.commit()
    result = send_reminders(TODAY)
    assert result['emails'] == 0 and not mail.outbox


def test_several_items_go_in_one_email(db):
    car = new_car()
    other = new_car(registration='191D999')
    tax(car, 10)
    make_event(other, TODAY - timedelta(days=400), 'Insurance', expiry_date=TODAY - timedelta(days=5))
    db.session.commit()

    result = send_reminders(TODAY)
    assert (result['emails'], result['items']) == (1, 2)
    body = mail.outbox[0]['body']
    assert 'Overdue:' in body and 'Coming up:' in body
    assert body.index('Insurance renewal') < body.index('Motor tax renewal')
    assert mail.outbox[0]['subject'].startswith('1 overdue and 1 due soon')


def test_switched_off_account_gets_nothing_and_nothing_is_recorded(db, user):
    car = new_car()
    tax(car, 10)
    user.reminder_emails = False
    db.session.commit()
    assert send_reminders(TODAY)['emails'] == 0
    assert not mail.outbox and ReminderSent.query.count() == 0


def test_unverified_account_gets_nothing(db, user):
    car = new_car()
    tax(car, 10)
    user.email_verified_at = None
    db.session.commit()
    assert send_reminders(TODAY)['emails'] == 0


def test_dismissed_whiteboard_card_is_not_emailed(db):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    sync_auto_tasks(TODAY, garage_id=1)
    card = Task.query.filter_by(source='tax').one()
    card.status = 'dismissed'
    db.session.commit()
    assert send_reminders(TODAY)['emails'] == 0


def test_each_garage_only_hears_about_its_own_cars(db, user):
    stranger = create_user_with_garage('other', 'other@example.com', 'x', verified=True)
    db.session.commit()
    mine = new_car()
    theirs = new_car(registration='181D777', garage_id=stranger.garage.id)
    tax(mine, 10)
    make_event(theirs, TODAY - timedelta(days=300), 'Insurance', expiry_date=TODAY + timedelta(days=3))
    db.session.commit()

    assert send_reminders(TODAY)['emails'] == 2
    by_to = {m['to']: m for m in mail.outbox}
    assert mine.registration in by_to[user.email]['body'] and theirs.registration not in by_to[user.email]['body']
    assert theirs.registration in by_to['other@example.com']['body']
    assert mine.registration not in by_to['other@example.com']['body']


def test_failed_send_is_retried_next_time(db, monkeypatch):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    monkeypatch.setattr('garagesystem.reminders.send_email', lambda *a, **k: False)
    result = send_reminders(TODAY)
    assert (result['emails'], result['failed']) == (0, 1)
    assert ReminderSent.query.count() == 0
    monkeypatch.undo()
    assert send_reminders(TODAY)['emails'] == 1


def test_not_sent_without_a_site_address_or_when_switched_off(app, db):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    app.config['CANONICAL_HOST'] = ''
    assert 'site address' in send_reminders(TODAY)['skipped']
    app.config['CANONICAL_HOST'] = 'cars.example'
    app.config['REMINDER_EMAILS'] = False
    assert 'switched off' in send_reminders(TODAY)['skipped']
    assert not mail.outbox


def test_unsubscribe_link_asks_then_turns_off(app, db, user):
    with app.test_request_context():
        token = unsubscribe_token(user)
    anon = app.test_client()
    page = anon.get(f'/reminders/off/{token}')
    assert page.status_code == 200 and b'Turn off reminder emails' in page.data
    db.session.refresh(user)
    assert user.reminder_emails is True     # opening the link alone changes nothing

    done = anon.post(f'/reminders/off/{token}')
    assert done.status_code == 200 and b'Reminder emails are off' in done.data
    db.session.refresh(user)
    assert user.reminder_emails is False
    assert anon.get('/reminders/off/not-a-token').status_code == 404


def test_account_page_switch(client, db, user):
    assert b'Reminder emails' in client.get('/account').data
    client.post('/account/reminders', data={})
    db.session.refresh(user)
    assert user.reminder_emails is False
    client.post('/account/reminders', data={'reminder_emails': 'on'})
    db.session.refresh(user)
    assert user.reminder_emails is True


def test_export_lists_reminders_and_deleting_account_removes_them(db, user):
    car = new_car()
    tax(car, 10)
    db.session.commit()
    send_reminders(TODAY)
    sent = export_data(user)['reminder_emails_sent']
    assert len(sent) == 1 and sent[0]['stage'] == 'soon'

    other = create_user_with_garage('goer', 'goer@example.com', 'x', verified=True)
    db.session.commit()
    db.session.add(ReminderSent(user_id=other.id, source_key='tax:9|x', stage='soon'))
    db.session.commit()
    delete_account(other)
    assert ReminderSent.query.filter_by(source_key='tax:9|x').count() == 0


def test_nightly_command_sends_reminders(app, db):
    car = make_car(year=date.today().year)
    make_event(car, date.today() - timedelta(days=340), 'Tax', expiry_date=date.today() + timedelta(days=10))
    db.session.commit()
    result = app.test_cli_runner().invoke(args=['nightly'])
    assert result.exit_code == 0, result.output
    assert 'Reminder emails: 1 sent covering 1 item(s), 0 failed' in result.output
    assert len(mail.outbox) == 1


# ── How the emails look ─────────────────────────────────────

def test_the_reminder_is_laid_out_as_well_as_written(db, user):
    car = new_car()
    tax(car, -5)
    db.session.commit()
    assert send_reminders(TODAY)['emails'] == 1
    msg = mail.outbox[-1]
    html = msg['html']
    assert html.startswith('<!DOCTYPE html>') and 'Too Many Cars' in html
    assert '>Overdue<' in html and f'{car.make} {car.model} &middot; {car.registration}' in html
    assert f'href="https://cars.example/cars/{car.id}"' in html              # each thing opens its car
    assert '>Open your whiteboard</a>' in html and 'href="https://cars.example/board"' in html
    assert '>Turn reminder emails off</a>' in html and '/reminders/off/' in html
    assert 'https://cars.example/board' in msg['body']                      # the plain text is still whole


def test_any_other_email_is_dressed_with_its_link_as_a_button(app):
    with app.test_request_context():
        mail.send_email('a@example.com', 'Reset', 'Hi Ann,\n\nTo reset it, open the link below:\nhttps://cars.example/r/abc\n\n'
                        'Ignore this <if> it was not you. Help: https://cars.example/help.\n', link=('Reset your password', 'https://cars.example/r/abc'))
    html = mail.outbox[-1]['html']
    assert '>Reset your password</a>' in html and html.count('https://cars.example/r/abc') == 1     # the button, not the bare address
    assert 'To reset it, open the link below:</p>' in html
    assert '&lt;if&gt;' in html                                                                     # what was written is never markup
    assert '<a href="https://cars.example/help" style="color: #0f5f93;">cars.example/help</a>.' in html


def test_a_real_send_carries_both_versions(app, monkeypatch):
    sent = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, msg): sent.append(msg)
    monkeypatch.setattr(mail.smtplib, 'SMTP', Smtp)
    app.config.update(SMTP_HOST='smtp.example', MAIL_FROM='site@example.com', SMTP_USERNAME='')
    with app.test_request_context():
        assert mail._send_smtp('a@example.com', 'Hello', 'Plain words', mail.dress('Plain words'))
    kinds = [part.get_content_type() for part in sent[0].iter_parts()]
    assert kinds == ['text/plain', 'text/html']
