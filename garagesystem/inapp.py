"""What is bought inside the phone app.

The app sells nothing of its own. It opens the site's own order and pricing
pages in its in-app browser, signed in through a one-time link (web_link),
and whatever is bought in that browser session is marked as bought in the
app: Purchase.channel, MembershipPayment.channel and Garage.sub_channel are
'ios'. Apple is owed a commission on those sales and is told of each one
against the buyer's external purchase token (AppleToken), which the app
hands over when it asks for the link.
"""
import base64
import json
import re
import secrets
from datetime import datetime
from urllib.parse import urlsplit

from flask import current_app, has_request_context, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from garagesystem import db
from garagesystem.models import AppleToken, Device

IOS = 'ios'
# How long a link from the app is good for, in seconds. It is opened at once.
LINK_LASTS = 60
_SALT = 'app-open'


# ── Whether this request is the app's browser ───────────────

def in_app():
    return bool(has_request_context() and session.get('via_app'))


def channel():
    """Where something being bought right now is being bought: 'ios' or None (the website)."""
    return IOS if in_app() else None


def token_id():
    """The buyer's AppleToken for a purchase being made in the app, if the app gave one."""
    return session.get('app_token') if in_app() else None


# ── Asking someone on an iPhone to get the app ──────────────

_STORES = ('apps.apple.com', 'testflight.apple.com')
# Browsers on an iPhone other than Safari, which has a banner of its own (below).
_NOT_SAFARI = re.compile(r'CriOS|FxiOS|EdgiOS|OPiOS|OPT/|GSA/|DuckDuckGo|FBA[NV]|Instagram|LinkedInApp', re.I)
# Somebody part-way through paying, or reading what they paid for, isn't interrupted.
_PAYING = ('cars.order_report', 'shop.', 'quick.')
_SHOP_FRONT = ('shop.services', 'shop.check', 'shop.valuation', 'quick.vin', 'quick.value')     # but these are where people arrive


def download_link(link):
    """This link if it is one to Apple's own store or TestFlight, or None."""
    parts = urlsplit((link or '').strip())
    return parts.geturl() if parts.scheme == 'https' and parts.hostname in _STORES and len(parts.path) > 1 else None


def prompt():
    """What to ask the person looking at this page, or None: only on an
    iPhone, only once there is somewhere to send them, and never in the app
    itself. {'url', 'store_id'}: with a store_id Safari shows Apple's own
    banner, which opens the app for someone who already has it."""
    link = download_link(current_app.config.get('APP_DOWNLOAD_URL'))
    agent = request.headers.get('User-Agent', '') if has_request_context() else ''
    if not link or 'iPhone' not in agent or in_app():
        return None
    where = request.endpoint or ''
    if where.startswith(_PAYING) and where not in _SHOP_FRONT:
        return None
    number = re.search(r'/id(\d+)', link)
    safari = 'Safari/' in agent and 'Version/' in agent and not _NOT_SAFARI.search(agent)
    return {'url': link, 'store_id': number.group(1) if number and safari else None}


# ── Apple's token ───────────────────────────────────────────

def _moment(ms):
    try:
        return datetime.utcfromtimestamp(int(ms) / 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def read_token(value):
    """The fields of an external purchase token (Base64URL-encoded JSON), or None."""
    try:
        text = str(value or '').strip()
        found = json.loads(base64.urlsafe_b64decode(text + '=' * (-len(text) % 4)))
    except (ValueError, TypeError):
        return None
    purchase_id = found.get('externalPurchaseId') if isinstance(found, dict) else None
    if not isinstance(purchase_id, str) or not 8 <= len(purchase_id) <= 80:
        return None
    return found


def keep_token(user, value):
    """Remember the token the app was given for this person, or for someone
    who has no account yet (user is None). Returns the AppleToken, or None
    when what was sent isn't one (or is another app's)."""
    found = read_token(value)
    if found is None:
        return None
    ours = current_app.config.get('APPLE_BUNDLE_ID')
    if ours and found.get('bundleId') and found.get('bundleId') != ours:
        return None
    token = AppleToken.query.filter_by(external_purchase_id=found['externalPurchaseId']).first()
    if token is None:
        token = AppleToken(external_purchase_id=found['externalPurchaseId'], user_id=user.id if user is not None else None,
                           token_type=str(found.get('tokenType') or '')[:20] or None,
                           sandbox=found['externalPurchaseId'].startswith('SANDBOX'),
                           created_at=_moment(found.get('tokenCreationDate')),
                           expires_at=_moment(found.get('tokenExpirationDate')))
        db.session.add(token)
        db.session.commit()
    return token


# ── The one-time link ───────────────────────────────────────

def _signer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=_SALT)


def web_link(device, path, token=None):
    """An address that signs the app's browser in as this phone's owner,
    once, and goes on to `path`."""
    device.web_nonce = secrets.token_urlsafe(16)
    db.session.commit()
    signed = _signer().dumps({'d': device.id, 'n': device.web_nonce, 'p': path, 't': token.id if token else None})
    return url_for('app_pages.open_link', token=signed, _external=True)


def take_link(signed):
    """(device, path, AppleToken id) for a link that is still good, using it
    up; None for one that is stale, spent or made up."""
    try:
        found = _signer().loads(signed, max_age=LINK_LASTS)
    except BadData:
        return None
    device = db.session.get(Device, found.get('d') or 0)
    if device is None or not device.web_nonce or not secrets.compare_digest(device.web_nonce, str(found.get('n') or '')):
        return None
    device.web_nonce = None
    db.session.commit()
    return device, found.get('p') or '/', found.get('t')


# ── The link for someone with no account ────────────────────

_VISITOR_SALT = 'app-visitor'
WANTS = ('history_check', 'valuation', 'forecast')


def visitor_link(registration, image, want, token=None):
    """An address that opens a report's order page in the app's browser for
    someone with no account, for the car they looked up in the app. It signs
    nobody in: it only tells that browser which car was looked up, as the
    front page's own plate box would have. Good for a minute."""
    signed = URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=_VISITOR_SALT).dumps(
        {'r': registration, 'i': image, 'w': want, 't': token.id if token else None})
    return url_for('app_pages.open_visitor_link', token=signed, _external=True)


def take_visitor_link(signed):
    """(registration, picture, what is wanted, AppleToken id) for a link
    that is still good; None for one that is stale or made up."""
    try:
        found = URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=_VISITOR_SALT).loads(signed, max_age=LINK_LASTS)
    except BadData:
        return None
    if not isinstance(found, dict) or not found.get('r') or found.get('w') not in WANTS:
        return None
    return found['r'], found.get('i'), found['w'], found.get('t')
