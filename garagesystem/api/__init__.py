"""The data interface the phone app talks to: JSON under /api/v1.

A phone signs in once with the account's email and password and is given a
key of its own (models.Device), which it sends with every request after that:

    Authorization: Bearer tmc_...

Nothing here trusts the browser's session cookie, so the pages' CSRF check
doesn't apply. Every answer is JSON; a failure is
{"error": {"code": ..., "message": ..., "field": ...}} with a matching status.
The app's side of this is described in docs/ios-app.md.
"""
import hashlib
import secrets
from datetime import datetime, timedelta

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException

from garagesystem import csrf, db
from garagesystem.models import Device
from garagesystem.tenancy import CarLocked

api = Blueprint('api', __name__, url_prefix='/api/v1')
csrf.exempt(api)

VERSION = 1
KEY_PREFIX = 'tmc_'
# Routes that answer without a key: signing in, and what the app's welcome
# offers someone who has no account yet.
OPEN = ('api.status', 'api.login', 'api.start', 'api.robot_check', 'api.robot_check_trouble', 'api.lookup',
        'api.lookup_order', 'api.register')
# last_seen is for the Account page's list, so it needn't be written every request.
SEEN_EVERY = timedelta(minutes=30)
# Someone with no account can also say the stock photo of the car they looked up is the wrong car.
OPEN += ('api.lookup_wrong_picture',)


class ApiError(Exception):
    def __init__(self, status, code, message, field=None):
        super().__init__(message)
        self.status, self.code, self.message, self.field = status, code, message, field


def fail(status, code, message, field=None):
    body = {'code': code, 'message': message}
    if field:
        body['field'] = field
    return jsonify(error=body), status


# ── Keys ────────────────────────────────────────────────────

def _hash(key):
    return hashlib.sha256(key.encode('utf-8')).hexdigest()


def sign_in(user, name='', model=None, app_version=None):
    """A new Device for this user. Returns (device, key); the key is shown
    this once and can't be read back."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    device = Device(user_id=user.id, key_hash=_hash(key), name=(name or '')[:100],
                    model=(model or None) and model[:50], app_version=(app_version or None) and app_version[:20])
    db.session.add(device)
    db.session.commit()
    return device, key


def device_for(key):
    if not key or not key.startswith(KEY_PREFIX):
        return None
    return Device.query.filter_by(key_hash=_hash(key)).first()


def sign_out_everywhere(user, but=None):
    """Every phone signed in to this account loses its key: after a password
    change, since whoever knew the old one may have signed a phone in. but is
    the phone it was changed on, which stays."""
    phones = Device.query.filter_by(user_id=user.id)
    (phones.filter(Device.id != but.id) if but else phones).delete()


def _bearer():
    header = request.headers.get('Authorization', '')
    scheme, _, key = header.partition(' ')
    return key.strip() if scheme.lower() == 'bearer' else None


@api.before_request
def _who():
    """The request's user is whoever the key belongs to, and nobody else:
    a browser's session cookie counts for nothing here."""
    current_app.login_manager._update_request_context_with_user(None)
    g.pop('garage', None)
    g.device = None
    if request.endpoint in OPEN or request.method == 'OPTIONS':
        return None
    device = device_for(_bearer())
    if device is None or device.user is None:
        return fail(401, 'signed_out', 'Sign in again.')
    now = datetime.utcnow()
    if now - device.last_seen > SEEN_EVERY:
        device.last_seen = now
        db.session.commit()
    g.device = device
    current_app.login_manager._update_request_context_with_user(device.user)
    return None


@api.after_request
def _private(response):
    response.headers.setdefault('Cache-Control', 'private, no-store')
    return response


# ── Failures, as JSON ───────────────────────────────────────

@api.errorhandler(ApiError)
def _api_error(e):
    return fail(e.status, e.code, e.message, e.field)


_CODES = {400: 'invalid', 401: 'signed_out', 403: 'not_allowed', 404: 'not_found', 405: 'not_allowed',
          413: 'too_big', 429: 'slow_down'}
_MESSAGES = {403: "That isn't yours to see.", 404: "That isn't here.", 413: 'That upload is too big.',
             429: 'Too many tries. Wait a minute.'}


@api.errorhandler(CarLocked)
def _car_locked(e):
    return fail(403, 'car_locked', str(e))


@api.errorhandler(HTTPException)
def _http_error(e):
    code = e.code or 500
    if code >= 500:
        return fail(code, 'error', 'Something went wrong.')
    return fail(code, _CODES.get(code, 'error'), _MESSAGES.get(code) or e.description or 'Something went wrong.')


# The pages' own handlers are registered by status code, which outranks a
# handler for the class, so each code is claimed here too.
for _code in (400, 401, 403, 404, 405, 413, 429, 500):
    api.register_error_handler(_code, _http_error)


from garagesystem.api import routes  # noqa: E402,F401  (registers the routes)
