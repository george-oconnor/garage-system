from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from flask import current_app, g, request, url_for

from garagesystem.mail import mail_configured, send_email

# Don't send the same person another verification link sooner than this.
VERIFICATION_RESEND_AFTER = timedelta(minutes=5)

TURNSTILE_VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'


def _app_name():
    return current_app.config.get('APP_NAME', 'Too Many Cars')


def send_password_reset_email(user, reset_url):
    return send_email(user.email, f'{_app_name()}: reset your password', (
        f'Hi {user.display_name},\n\n'
        f'To reset your password, open the link below:\n{reset_url}\n\n'
        'This link expires in 30 minutes. If you did not ask for it, you can '
        'safely ignore this email.\n'
    ), link=('Reset your password', reset_url))


def send_password_changed_email(user):
    """Tell the account's owner their password was just changed, so a change
    they didn't make doesn't go unnoticed. Sent after a reset by emailed link
    and after a change on the Account page."""
    return send_email(user.email, f'{_app_name()}: your password was changed', (
        f'Hi {user.display_name},\n\n'
        f'The password for your {_app_name()} account was just changed.\n\n'
        'If that was you, there is nothing more to do.\n\n'
        'If it was not you, someone else may have access to your account or your email. '
        f'Set a new password straight away:\n{url_for("users.reset_request", _external=True)}\n'
    ), link=('Set a new password', url_for('users.reset_request', _external=True)))


def send_verification_email(user, from_app=False):
    """Send the link that confirms the account's email address, unless one
    went out in the last few minutes. Sets user.verification_sent_at; the
    caller commits. from_app marks a link asked for from the phone app, so
    confirming ends by handing them back to it (users.routes.verify_email)."""
    now = datetime.utcnow()
    if user.verification_sent_at and now - user.verification_sent_at < VERIFICATION_RESEND_AFTER:
        return False
    link = url_for('users.verify_email', token=user.get_verification_token(), _external=True,
                   **({'via': 'app'} if from_app else {}))
    sent = send_email(user.email, f'{_app_name()}: confirm your email address', (
        f'Hi {user.display_name},\n\n'
        f'To finish creating your {_app_name()} account, confirm your email address '
        f'by opening the link below:\n{link}\n\n'
        'This link expires in 2 days. If you did not create an account, you can '
        'safely ignore this email.\n'
    ), link=('Confirm your email address', link))
    if sent:
        user.verification_sent_at = now
    return sent


def send_already_registered_email(user):
    """Someone tried to sign up with an address that already has an account.
    The sign-up page says the same thing either way, so it can't be used to
    find out who has an account; the owner of the address is told here."""
    return send_email(user.email, f'{_app_name()}: you already have an account', (
        f'Hi {user.display_name},\n\n'
        f'Someone (probably you) tried to create a {_app_name()} account with this email '
        'address, but it already has one.\n\n'
        f'Log in here:\n{url_for("users.login", _external=True)}\n\n'
        f'Forgotten your password? {url_for("users.reset_request", _external=True)}\n\n'
        'If this was not you, there is nothing you need to do.\n'
    ), link=('Log in', url_for('users.login', _external=True)))


# ── Sign-up availability and bot check ──────────────────────

def turnstile_enabled():
    cfg = current_app.config
    return bool(cfg.get('TURNSTILE_SITE_KEY') and cfg.get('TURNSTILE_SECRET_KEY'))


def registration_open():
    """Public sign-up is on only when REGISTRATION_OPEN is set AND the things
    it depends on are in place: a way to send the verification email, and
    (outside development) the Turnstile bot check."""
    cfg = current_app.config
    if not cfg.get('REGISTRATION_OPEN'):
        return False
    if current_app.testing:
        return True
    if not mail_configured():
        current_app.logger.warning('REGISTRATION_OPEN is set but no email backend is configured; sign-up stays closed.')
        return False
    if not (cfg.get('LEGAL_OPERATOR') and cfg.get('LEGAL_CONTACT_EMAIL')):
        current_app.logger.warning('REGISTRATION_OPEN is set but LEGAL_OPERATOR / LEGAL_CONTACT_EMAIL are missing '
                                   '(the privacy policy must say who runs the site); sign-up stays closed.')
        return False
    if not turnstile_enabled() and cfg.get('SYSTEM') != 'DEVELOPMENT':
        current_app.logger.warning('REGISTRATION_OPEN is set but Turnstile keys are missing; sign-up stays closed.')
        return False
    return True


def turnstile_passed(token=None):
    """Check the Cloudflare Turnstile response posted with the form, or the
    one handed in (the phone app sends its own as JSON). True when Turnstile
    isn't configured (development); False if Cloudflare says no or can't be
    reached."""
    if not turnstile_enabled():
        return True
    if token is None:
        token = request.form.get('cf-turnstile-response', '')
    token = token if isinstance(token, str) else ''
    if not token:
        g.robot_said = 'no answer sent'
        return False
    try:
        response = requests.post(TURNSTILE_VERIFY_URL, data={
            'secret': current_app.config['TURNSTILE_SECRET_KEY'],
            'response': token,
            'remoteip': client_ip(),
        }, timeout=10)
        said = response.json()
        if said.get('success'):
            return True
        # Cloudflare's own words for it: 'timeout-or-duplicate', 'invalid-input-response'...
        codes = said.get('error-codes')
        g.robot_said = ', '.join(str(c)[:40] for c in codes[:5]) if isinstance(codes, list) and codes else 'refused'
        return False
    except (requests.exceptions.RequestException, ValueError, AttributeError) as exc:
        current_app.logger.warning(f'Turnstile check failed: {exc}')
        g.robot_said = 'Cloudflare out of reach'
        return False


# ── Requests ────────────────────────────────────────────────

def client_ip():
    """The visitor's address. In production every request comes through
    Cloudflare (nginx only accepts Cloudflare's client certificate), so
    remote_addr is a Cloudflare server and CF-Connecting-IP is the visitor."""
    return request.headers.get('CF-Connecting-IP') or request.remote_addr or 'unknown'


def safe_next(target, default):
    """A redirect target taken from the request, if it's a path on this site;
    otherwise the default. Stops ?next=https://evil.example sending someone
    off-site after they log in."""
    if not target:
        return default
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith('/') or target.startswith(('//', '/\\')):
        return default
    return target
