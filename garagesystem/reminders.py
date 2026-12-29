"""Reminder emails.

The nightly job emails each member of a garage about what has newly become
due soon or overdue on its cars: servicing, NCT, motor tax, insurance and
maintenance schedule items. It uses the same rules as the whiteboard's
automatic cards (garagesystem.board.utils.car_due_specs), so the email and
the board never disagree.

One email per person per night, listing everything new. A person hears about
each thing at most twice: once when it comes due soon, and once when it goes
overdue. What has been sent is recorded in ReminderSent, keyed like the
whiteboard cards ("<subject>|<cycle>"), so renewing the tax or logging the
service starts a new cycle and a new reminder next time round.

A reminder the person dismissed or finished on the whiteboard isn't emailed.
Low shelf stock is left to the whiteboard.
"""
from datetime import date as _date, datetime, timedelta

from flask import current_app, url_for
from itsdangerous import BadSignature, URLSafeSerializer

from garagesystem import db, tiers, units
from garagesystem.board.utils import car_due_specs
from garagesystem.mail import _backend, send_email
from garagesystem.models import Garage, ReminderSent, Task, User

# Records older than this are dropped by the nightly job.
KEEP_SENT_DAYS = 730

_SALT = 'reminder-unsubscribe'


def site_url():
    """Where links in an email point. There is no request to take the
    hostname from, so it has to be configured."""
    cfg = current_app.config
    if cfg.get('SITE_URL'):
        return cfg['SITE_URL'].rstrip('/')
    if cfg.get('CANONICAL_HOST'):
        return f"https://{cfg['CANONICAL_HOST']}"
    return None


def reminders_ready():
    """Why reminders can't be sent right now, or None if they can."""
    cfg = current_app.config
    if not cfg.get('REMINDER_EMAILS', True):
        return 'switched off (REMINDER_EMAILS)'
    if not current_app.testing and _backend() not in ('smtp', 'graph'):
        return 'no email provider is configured'
    if not site_url():
        return 'no site address is configured (CANONICAL_HOST or SITE_URL)'
    return None


# ── Unsubscribe links ───────────────────────────────────────

def unsubscribe_token(user):
    return URLSafeSerializer(current_app.config['SECRET_KEY'], salt=_SALT).dumps(user.id)


def user_from_unsubscribe_token(token):
    try:
        user_id = URLSafeSerializer(current_app.config['SECRET_KEY'], salt=_SALT).loads(token)
    except BadSignature:
        return None
    return db.session.get(User, user_id) if isinstance(user_id, int) else None


# ── Working out what to say ─────────────────────────────────

def garage_due_items(garage, today=None):
    """What's due soon or overdue on this garage's cars right now: a list of
    dicts (key, stage, car, title, due_date, due_mileage, first, notes), most
    urgent first. Leaves out anything dismissed or finished on the whiteboard."""
    today = today or _date.today()
    closed = {
        key for (key,) in db.session.query(Task.source_key).filter(
            Task.garage_id == garage.id, Task.source_key.isnot(None),
            Task.status.in_(('done', 'dismissed')))
    }
    items = []
    shut = tiers.locked_ids(garage)
    for car in garage.cars:
        if car.watching or car.id in shut:        # not theirs, or not on their plan: nothing of it is due
            continue
        for spec in car_due_specs(car, today):
            if not (spec['due_soon'] or spec['overdue']) or spec['key'] in closed:
                continue
            items.append({
                'key': spec['key'],
                'stage': 'overdue' if spec['overdue'] else 'soon',
                'car': car,
                'title': spec['title'],
                'due_date': spec['due_date'],
                'due_mileage': spec['due_mileage'],
                'first': spec['first'],
                'notes': spec['notes'] if spec['due_date'] is None and spec['due_mileage'] is None else None,
            })
    items.sort(key=lambda i: (i['stage'] != 'overdue', i['due_date'] or _date.max, i['car'].id))
    return items


def _when(item, today):
    parts = []
    d = item['due_date']
    if d is not None:
        days = (d - today).days
        if days < 0:
            parts.append(f"was due {d:%d/%m/%Y} ({-days} day{'' if days == -1 else 's'} ago)")
        elif days == 0:
            parts.append('due today')
        else:
            parts.append(f"due {d:%d/%m/%Y} (in {days} day{'' if days == 1 else 's'})")
    if item['due_mileage'] is not None:
        latest = item['car'].latest_mileage
        text = f"at {units.dist(item['due_mileage'])}"
        if latest is not None:
            left = item['due_mileage'] - latest
            text += f" ({units.dist(-left)} over)" if left < 0 else f" ({units.dist(left)} to go)"
        parts.append(text if d is not None else f'due {text}')
    if not parts:
        return 'needs attention'
    return ' or '.join(parts)


def _when_for(user, item, today):
    """In this person's units: the nightly job has nobody signed in."""
    with units.using(user):
        return _when(item, today)


def _car_name(car):
    return f'{car.make} {car.model} ({car.registration})'


def build_email(user, garage, items, today, base_url):
    """(subject, body) for one person's reminder."""
    app_name = current_app.config.get('APP_NAME', 'Garage')
    overdue = [i for i in items if i['stage'] == 'overdue']
    soon = [i for i in items if i['stage'] == 'soon']

    if len(items) == 1:
        i = items[0]
        subject = f"{i['title']}: {_car_name(i['car'])}"
        if i['stage'] == 'overdue':
            subject = f'Overdue: {subject}'
    elif overdue:
        subject = f"{len(overdue)} overdue and {len(soon)} due soon" if soon else f'{len(overdue)} things overdue'
    else:
        subject = f'{len(soon)} things due soon'
    subject = f'{subject} | {app_name}'

    def section(heading, rows):
        out = [heading, '']
        for i in rows:
            out.append(f"- {_car_name(i['car'])}: {i['title']}, {_when_for(user, i, today)}")
            if i['notes']:
                out.append(f"  {i['notes']}")
        out.append('')
        return out

    with current_app.test_request_context(base_url=base_url):
        board_url = url_for('board.view_board', _external=True)
        account_url = url_for('users.account', _external=True)
        off_url = url_for('users.unsubscribe_reminders', token=unsubscribe_token(user), _external=True)

    lines = [f'Hi {user.display_name},', '']
    if overdue:
        lines += section('Overdue:', overdue)
    if soon:
        lines += section('Coming up:', soon)
    lines += [
        f'Your whiteboard has the full list: {board_url}',
        '',
        "You'll hear about each of these once when it's coming up and once if it goes overdue.",
        '',
        '--',
        f'You get these because reminder emails are on for your {app_name} account.',
        f'Turn them off: {off_url}',
        f'Or change it on your account page: {account_url}',
    ]
    return subject, '\n'.join(lines)


def build_html(user, garage, items, today, base_url):
    """The same reminder laid out: each thing a block with a coloured edge,
    red if it is overdue and amber if it is coming up, its name a link to
    the car, and a button to the whiteboard."""
    from html import escape
    from garagesystem import mail
    with current_app.test_request_context(base_url=base_url):
        board_url = url_for('board.view_board', _external=True)
        account_url = url_for('users.account', _external=True)
        off_url = url_for('users.unsubscribe_reminders', token=unsubscribe_token(user), _external=True)
        car_urls = {i['car'].id: url_for('cars.view_car', car_id=i['car'].id, _external=True) for i in items}

    def block(i, edge, tint, word):
        car = i['car']
        when = i['notes'] or _when_for(user, i, today)
        when = when[:1].upper() + when[1:]
        return (
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin: 0 0 12px;"><tr>'
            f'<td bgcolor="{tint}" style="border-left: 4px solid {edge}; border-radius: 8px; padding: 14px 16px; font-family: {mail.FONT};">'
            f'<div style="font-size: 12px; line-height: 16px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: {edge};">{word}</div>'
            f'<div style="font-size: 17px; line-height: 24px; font-weight: 700; margin-top: 2px;">'
            f'<a href="{escape(car_urls[car.id], quote=True)}" style="color: {mail.INK}; text-decoration: none;">{escape(i["title"])}</a></div>'
            f'<div style="font-size: 14px; line-height: 21px; color: {mail.MUTE};">{escape(car.make)} {escape(car.model)} &middot; {escape(car.registration)}</div>'
            f'<div style="font-size: 15px; line-height: 22px; color: {mail.INK}; margin-top: 6px;">{escape(when)}</div>'
            '</td></tr></table>')

    inside = [mail.paragraph(f'Hi {escape(user.display_name)},')]
    inside += [block(i, '#b42318', '#fdf3f2', 'Overdue') for i in items if i['stage'] == 'overdue']
    inside += [block(i, '#b25e09', '#fdf6ea', 'Coming up') for i in items if i['stage'] == 'soon']
    inside.append('<div style="height: 8px; line-height: 8px; font-size: 8px;">&nbsp;</div>')
    inside.append(mail.button('Open your whiteboard', board_url))
    link = 'color: #56677a; text-decoration: underline;'
    foot = (f'Each of these is sent once when it is coming up and once if it goes overdue. '
            f'<a href="{escape(off_url, quote=True)}" style="{link}">Turn reminder emails off</a> or change them on your '
            f'<a href="{escape(account_url, quote=True)}" style="{link}">account page</a>.')
    return mail.shell(''.join(inside), foot)


# ── Sending ─────────────────────────────────────────────────

def send_reminders(today=None):
    """Email everyone what's newly due. Returns a dict of counts:
    emails, items, failed, and skipped (the reason, if nothing could be sent).
    Commits after each person, so a failure part-way loses nothing."""
    today = today or _date.today()
    result = {'emails': 0, 'items': 0, 'failed': 0, 'skipped': reminders_ready()}
    if result['skipped']:
        return result
    base_url = site_url()

    from garagesystem import sharing
    for garage in Garage.query.order_by(Garage.id).all():
        recipients = [
            m.user for m in garage.members
            if m.user is not None and m.user.is_verified and m.user.reminder_emails
            # Someone invited to a garage whose plan no longer shares it can't open what the email is about.
            and (m.role == 'owner' or sharing.included(garage))
        ]
        if not recipients:
            continue
        try:
            items = garage_due_items(garage, today)
        except Exception:
            db.session.rollback()
            result['failed'] += 1
            current_app.logger.exception('reminders: could not work out what is due for garage %s', garage.id)
            continue
        if not items:
            continue

        for user in recipients:
            already = {
                (r.source_key, r.stage) for r in ReminderSent.query.filter(
                    ReminderSent.user_id == user.id,
                    ReminderSent.source_key.in_([i['key'] for i in items]))
            }
            fresh = [i for i in items if (i['key'], i['stage']) not in already]
            if not fresh:
                continue
            subject, body = build_email(user, garage, fresh, today, base_url)
            if not send_email(user.email, subject, body, html=build_html(user, garage, fresh, today, base_url)):
                result['failed'] += 1
                continue   # nothing recorded, so it's tried again tomorrow
            for i in fresh:
                db.session.add(ReminderSent(user_id=user.id, source_key=i['key'], stage=i['stage']))
            db.session.commit()
            result['emails'] += 1
            result['items'] += len(fresh)

    ReminderSent.query.filter(
        ReminderSent.sent_at < datetime.utcnow() - timedelta(days=KEEP_SENT_DAYS)).delete()
    db.session.commit()
    return result
