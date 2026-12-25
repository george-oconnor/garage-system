"""Sharing a garage: its owner invites people by email, they join with the
link, and everyone in it works on the same cars, whiteboard and shelf.

A person keeps their own garage as well and switches between the two (the
menu under their name). Sharing comes with the top tier: when a garage's plan
stops including it, the people invited keep their place but can't open the
garage until it does again, and its owner always can.

Only the owner invites, removes people, renames the garage and pays for it."""
import secrets
from datetime import datetime, timedelta

from flask import url_for

from garagesystem import db
from garagesystem.models import GarageInvite, GarageMember

INVITE_DAYS = 14
MAX_WAITING = 10          # invitations a garage can have out at once
SESSION_KEY = 'invite_token'


def included(garage):
    """Whether this garage's plan lets other people into it."""
    from garagesystem import tiers
    return not tiers.enforced() or tiers.of(garage).members


def open_to(user):
    """The user's memberships of garages they can work in, their own first."""
    return [m for m in user.memberships if m.role == 'owner' or included(m.garage)]


def garage_of(user):
    """The garage the user is working in: the one they last switched to if
    it is still open to them, otherwise their own."""
    mine = open_to(user)
    return next((m.garage for m in mine if m.garage_id == user.current_garage_id), mine[0].garage if mine else None)


def membership(user, garage):
    return next((m for m in user.memberships if m.garage_id == garage.id), None)


def owns(user, garage):
    found = membership(user, garage)
    return found is not None and found.role == 'owner'


def can_invite(user, garage):
    from garagesystem import tiers
    return owns(user, garage) and tiers.limits_for(user, garage).members


def waiting(garage, now=None):
    """Invitations sent and not yet taken up."""
    since = (now or datetime.utcnow()) - timedelta(days=INVITE_DAYS)
    return [i for i in garage.invites if i.accepted_at is None and i.date_added >= since]


def invite(garage, email, by):
    """Invite an address to the garage and email the link. Returns
    (invite, problem): one of them is None."""
    from garagesystem.mail import send_email
    from garagesystem.models import User
    email = (email or '').strip().lower()
    if '@' not in email or ' ' in email or len(email) > 120:
        return None, "That doesn't look like an email address."
    if any(m.user.email == email for m in garage.members):
        return None, "They're already in this garage."
    out = waiting(garage)
    if any(i.email == email for i in out):
        return None, "They've already been invited. The link in their email lasts two weeks."
    if len(out) >= MAX_WAITING:
        return None, 'There are too many invitations waiting. Cancel one first.'
    made = GarageInvite(garage_id=garage.id, email=email, token=secrets.token_urlsafe(32), invited_by=by.id)
    db.session.add(made)
    name = by.full_name or by.display_name
    has_account = User.query.filter_by(email=email).first() is not None
    sent = send_email(email, f'{name} has invited you to their garage on Too Many Cars', (
        f'{name} has invited you to share "{garage.name}" on Too Many Cars: its cars, their service history '
        'and what is due.\n\n'
        f'To join, open the link below{"" if has_account else " and create a free account"}:\n'
        f'{url_for("people.join", token=made.token, _external=True)}\n\n'
        f'The link works for {INVITE_DAYS} days. If you do not know {name}, you can ignore this email.\n'
    ), link=('Join the garage', url_for('people.join', token=made.token, _external=True)))
    if not sent:
        db.session.rollback()
        return None, "The invitation couldn't be sent just now. Try again in a minute."
    db.session.commit()
    return made, None


def find(token, now=None):
    """The invitation this link is for, if it can still be used."""
    if not token:
        return None
    found = GarageInvite.query.filter_by(token=token).first()
    if found is None or found.accepted_at is not None:
        return None
    if found.date_added < (now or datetime.utcnow()) - timedelta(days=INVITE_DAYS):
        return None
    return found


def waiting_for(session):
    """The invitation someone opened before logging in or signing up."""
    return find(session.get(SESSION_KEY))


def accept(found, user):
    """Put the user in the garage and start them working in it."""
    garage = found.garage
    if membership(user, garage) is None:
        db.session.add(GarageMember(user=user, garage=garage, role='member'))
    found.accepted_at = datetime.utcnow()
    user.current_garage_id = garage.id
    db.session.commit()
    return garage


def remove(garage, user_id):
    """Take someone out of the garage. Never its owner. Returns their name."""
    found = next((m for m in garage.members if m.user_id == user_id and m.role != 'owner'), None)
    if found is None:
        return None
    name = found.user.full_name or found.user.display_name
    if found.user.current_garage_id == garage.id:
        found.user.current_garage_id = None
    db.session.delete(found)
    db.session.commit()
    return name


def switch(user, garage_id):
    """Start working in another of the user's garages. False if it isn't one."""
    if not any(m.garage_id == garage_id for m in open_to(user)):
        return False
    user.current_garage_id = garage_id
    db.session.commit()
    return True
