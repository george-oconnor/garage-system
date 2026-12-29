"""Card payments for reports, through Stripe Checkout.

The order of things, for every sale:

  1. The customer agrees to have the report delivered at once and is sent to
     Stripe's own payment page. A Purchase row records what they are buying.
  2. Stripe says the payment went through, twice over: the customer's browser
     comes back to the site, and Stripe calls the webhook. Whichever arrives
     first takes the purchase; the other finds it taken.
  3. Only then is the report ordered from the data provider.
  4. If the report cannot be had, the payment is refunded straight away.

A report ordered in the phone app can be paid for on the app's own card form
instead (Stripe's, drawn by its library): step 1 is then a PaymentIntent
rather than a page (open_intent), the app says when it is done in place of
the browser coming back, and the rest is the same. That is on once the side's
publishable key is set. The job that runs every two minutes looks at the ones
nobody came back about (sweep).

Nothing here handles card details: those never reach this site.

Keys, in instance/config.json (scripts/set_secret.py puts them there):
STRIPE_LIVE_SECRET_KEY and STRIPE_LIVE_WEBHOOK_SECRET, and for testing
STRIPE_TEST_SECRET_KEY and STRIPE_TEST_WEBHOOK_SECRET. The older pair
STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET still counts, as whichever of
the two its key says it is. STRIPE_LIVE_PUBLISHABLE_KEY and
STRIPE_TEST_PUBLISHABLE_KEY are for the app's card form and aren't secret.

With Stripe's test keys only administrators can pay, since a test card costs
nothing and the report it buys costs the site real money. With live keys,
administrators can pay at any time and everyone else once REPORT_SALES_OPEN
is switched on (Admin page). With both, the site is live for everyone and
STRIPE_TEST_MODE (Admin page) puts administrators alone on the test keys.
"""
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta

from contextlib import contextmanager

import requests
from flask import current_app, g, has_request_context
from flask_login import current_user

from garagesystem import db
from garagesystem.models import Car, Purchase, User

API = 'https://api.stripe.com/v1'
# A payment page is good for this long (Stripe's shortest is 30 minutes).
PAGE_LASTS = timedelta(minutes=40)
# A purchase taken but not finished after this long is taken to have been
# dropped (the server restarted mid-order) and may be picked up again.
STUCK_AFTER = timedelta(minutes=5)
# How far a webhook's timestamp may be from now.
WEBHOOK_TOLERANCE = 300


class PaymentError(Exception):
    """Stripe refused or could not be reached. The message is for the log;
    param is the request parameter Stripe objected to, if it named one, and
    status the HTTP status of its answer."""
    param = status = None


# ── Whether cards can be taken ──────────────────────────────

def _pairs():
    """The secret key and webhook secret for each side: {False: live, True: test}."""
    read = lambda name: (current_app.config.get(name) or '').strip()
    old = (read('STRIPE_SECRET_KEY'), read('STRIPE_WEBHOOK_SECRET'))
    pairs = {False: (read('STRIPE_LIVE_SECRET_KEY'), read('STRIPE_LIVE_WEBHOOK_SECRET')),
             True: (read('STRIPE_TEST_SECRET_KEY'), read('STRIPE_TEST_WEBHOOK_SECRET'))}
    side = '_test_' in old[0]
    if old[0] and not pairs[side][0]:
        pairs[side] = old
    return pairs


def has_live():
    return bool(_pairs()[False][0])


def has_both():
    pairs = _pairs()
    return bool(pairs[False][0] and pairs[True][0])


def test_mode():
    """Stripe's test keys: cards are pretend, but the reports are not.
    With both sets of keys the site is live, except for an administrator
    while the test switch is on, and for whatever Stripe's test side sends."""
    forced = g.get('stripe_test')
    if forced is not None:
        return forced
    pairs = _pairs()
    if not pairs[False][0]:
        return bool(pairs[True][0])
    if not pairs[True][0]:
        return False
    return bool(current_app.config.get('STRIPE_TEST_MODE')) and has_request_context() \
        and bool(getattr(current_user, 'is_admin', False))


@contextmanager
def side(test):
    """Talk to Stripe's test side (or its live one) whatever the switch says:
    a payment is looked up and refunded where it was made."""
    before = g.get('stripe_test')
    g.stripe_test = bool(test)
    try:
        yield
    finally:
        g.stripe_test = before


def _key():
    return _pairs()[test_mode()][0]


def configured():
    return bool(_key())


def publishable():
    """The key the app's own card form is opened with, for the side in use,
    or None: then the app is sent to Stripe's page."""
    side, start = ('TEST', 'pk_test_') if test_mode() else ('LIVE', 'pk_live_')
    key = (current_app.config.get(f'STRIPE_{side}_PUBLISHABLE_KEY') or '').strip()
    if not key.startswith(start):
        return None
    ours, theirs = _account_of(_key()), _account_of(key)
    if ours and theirs and ours != theirs:
        # A payment opened with one account's secret key can't be paid with another's form.
        current_app.logger.warning(f'STRIPE_{side}_PUBLISHABLE_KEY is from another Stripe account or sandbox than the secret key')
        return None
    return key


def _account_of(key):
    """The account a key belongs to, which today's keys carry after their
    prefix (sk_test_5 + 16 characters of acct_...), or None for any other."""
    found = re.match(r'[a-z]+_(?:live|test)_5(1[A-Za-z0-9]{15})[A-Za-z0-9]{20,}$', key or '')
    return found and found.group(1)


def open_to(user):
    """Whether this person may pay by card."""
    if not configured() or user is None or not getattr(user, 'is_authenticated', True):
        return False
    if getattr(user, 'is_admin', False):
        return True
    return not test_mode() and bool(current_app.config.get('REPORT_SALES_OPEN'))


def state():
    """One word for the Admin page, about everyone who isn't an
    administrator: 'off', 'test', 'closed' or 'open'."""
    if not configured():
        return 'off'
    if not has_live():
        return 'test'
    return 'open' if current_app.config.get('REPORT_SALES_OPEN') else 'closed'


# ── Talking to Stripe ───────────────────────────────────────

def _stripe(method, path, data=None, idempotency_key=None):
    headers = {'Idempotency-Key': idempotency_key} if idempotency_key else {}
    try:
        asking = method == 'GET'
        response = requests.request(method, f'{API}{path}', params=data if asking else None,
                                    data=None if asking else data, auth=(_key(), ''), headers=headers, timeout=20)
        answer = response.json()
    except (requests.RequestException, ValueError) as e:
        raise PaymentError(f'Stripe could not be reached: {type(e).__name__}')
    if response.status_code >= 400 or not isinstance(answer, dict):
        error = answer.get('error', {}) if isinstance(answer, dict) else {}
        refusal = PaymentError(f"Stripe said no ({response.status_code}): {error.get('code') or error.get('type')}: "
                               f"{str(error.get('message') or '')[:300]}")
        refusal.param, refusal.status = error.get('param'), response.status_code
        raise refusal
    return answer


def begin(car, kind, user, garage, amount_cents):
    """Record what is about to be paid for. Nothing has been charged yet."""
    purchase = Purchase(user_id=user.id, garage_id=garage.id, car_id=car.id, kind=kind.key,
                        amount_cents=amount_cents, live=not test_mode(), agreed_at=datetime.utcnow())
    db.session.add(purchase)
    db.session.commit()
    return purchase


def checkout(purchase, kind, car, user, return_url, cancel_url, about=None):
    """Open Stripe's payment page for this purchase and return its address.
    car and user are None for a check bought before there is an account
    (checks.py): Stripe then asks for the email itself. about: what it is
    for, when that isn't a car with a registration (quick.py)."""
    registration = about or (car.registration if car is not None else purchase.registration)
    where = ('Ready as soon as you pay.' if user is None or about else 'Delivered to your garage as soon as you pay.')
    data = {
        'mode': 'payment',
        'client_reference_id': str(purchase.id),
        'success_url': return_url,
        'cancel_url': cancel_url,
        'expires_at': int(time.time() + PAGE_LASTS.total_seconds()),
        'line_items[0][quantity]': 1,
        'line_items[0][price_data][currency]': purchase.currency,
        'line_items[0][price_data][unit_amount]': purchase.amount_cents,
        'line_items[0][price_data][product_data][name]': kind.name,
        'line_items[0][price_data][product_data][description]': f'For {registration}. {where}',
        'metadata[purchase_id]': str(purchase.id),
        'payment_intent_data[description]': f'{kind.name} ({current_app.config.get("APP_NAME", "Too Many Cars")})',
        'payment_intent_data[metadata][purchase_id]': str(purchase.id),
        'custom_text[submit][message]': "Your report is delivered as soon as you pay, so it can't be cancelled afterwards. "
                                        "If we can't fetch it, you are refunded automatically.",
    }
    if user is not None:
        data.update({'customer_email': user.email, 'payment_intent_data[receipt_email]': user.email})
    session = open_page(data, key=f'purchase-{purchase.id}-{purchase.live}')
    purchase.stripe_session_id = session['id']
    db.session.commit()
    return session['url']


def open_intent(purchase, kind, car, user):
    """Open a payment for the app's own card form, and return the secret that
    lets the form complete it: good for this one payment, at this amount."""
    registration = car.registration if car is not None else purchase.registration
    about = f'{kind.name} for {registration} ({current_app.config.get("APP_NAME", "Too Many Cars")})'
    intent = _stripe('POST', '/payment_intents', {
        'amount': purchase.amount_cents, 'currency': purchase.currency,
        # Whatever is switched on in Stripe that can be finished without leaving the app: cards, Apple Pay, Link.
        'automatic_payment_methods[enabled]': 'true', 'automatic_payment_methods[allow_redirects]': 'never',
        'description': about, 'metadata[purchase_id]': str(purchase.id), 'receipt_email': user.email,
    }, idempotency_key=f'purchase-{purchase.id}-{purchase.live}-app')
    if not intent.get('id') or not intent.get('client_secret'):
        raise PaymentError('Stripe opened no payment')
    purchase.stripe_payment_intent = intent['id']
    db.session.commit()
    return intent['client_secret']


def on_form(purchase):
    """Whether this one is paid for on the app's card form, not on a page."""
    return bool(purchase.stripe_payment_intent) and not purchase.stripe_session_id


def open_page(data, key=None):
    """Ask Stripe for a Checkout page and return its session. An ordinary
    payment, with this site as the seller: a Stripe account can have "Managed
    Payments" on by default, where Stripe becomes the seller, adds VAT and
    takes a further 3.5%. That is not what these prices were set for, and it
    refuses the receipt and the note by the pay button. An account that has
    never heard of the setting refuses the parameter instead, so go without."""
    try:
        session = _stripe('POST', '/checkout/sessions', {**data, 'managed_payments[enabled]': 'false'}, idempotency_key=key)
    except PaymentError as e:
        if not str(e.param or '').startswith('managed_payments'):
            raise
        session = _stripe('POST', '/checkout/sessions', data, idempotency_key=key + '-plain' if key else None)
    if not session.get('url') or not session.get('id'):
        raise PaymentError('Stripe opened no payment page')
    return session


def read_session(purchase):
    """Stripe's own account of this purchase's payment page, or None."""
    with side(not purchase.live):
        if not purchase.stripe_session_id or not configured():
            return None
        try:
            return _stripe('GET', f'/checkout/sessions/{purchase.stripe_session_id}')
        except PaymentError as e:
            current_app.logger.warning(f'purchase {purchase.id}: {e}')
            return None


def read_intent(purchase):
    """Stripe's own account of a payment on the app's card form, or None."""
    with side(not purchase.live):
        if not on_form(purchase) or not configured():
            return None
        try:
            return _stripe('GET', f'/payment_intents/{purchase.stripe_payment_intent}')
        except PaymentError as e:
            current_app.logger.warning(f'purchase {purchase.id}: {e}')
            return None


def bring_up_to_date(purchase, now=None):
    """Ask Stripe how a purchase stands, and act on it."""
    if purchase.status not in ('created', 'paid'):
        return
    if on_form(purchase):
        intent = read_intent(purchase)
        if intent is not None:
            settle_intent(purchase, intent, now)
        return
    paid_for = read_session(purchase)
    if paid_for is not None:
        settle(purchase, paid_for, now)


def give_up(purchase, now=None):
    """The app's card form was closed without paying: cancel the payment, so
    it can't be made later. If it was paid after all, it is delivered."""
    if purchase.status != 'created' or not on_form(purchase):
        return
    with side(not purchase.live):
        try:
            intent = _stripe('POST', f'/payment_intents/{purchase.stripe_payment_intent}/cancel')
        except PaymentError:            # too late to cancel, most likely
            intent = None
    if intent is None:
        bring_up_to_date(purchase, now)
    else:
        settle_intent(purchase, intent, now)


# The app says at once how its card form went. This long without a word and it is asked about here.
FORM_QUIET = timedelta(minutes=2)


def sweep(now=None):
    """Look at the payments on the app's card form that nobody came back
    about: the phone died, or the app was closed. One that was paid is
    delivered; one still unpaid after as long as a page lasts is cancelled.
    Returns how many were settled either way."""
    now, done = now or datetime.utcnow(), 0
    waiting = Purchase.query.filter(
        Purchase.status.in_(('created', 'paid')), Purchase.stripe_session_id.is_(None), Purchase.report_id.is_(None),
        Purchase.stripe_payment_intent.isnot(None), Purchase.date_added < now - FORM_QUIET, Purchase.date_added > now - timedelta(days=3))
    for (purchase_id,) in waiting.order_by(Purchase.id).limit(20).with_entities(Purchase.id).all():
        try:
            purchase = db.session.get(Purchase, purchase_id)
            before = purchase.status
            bring_up_to_date(purchase, now)
            if purchase.status == 'created' and purchase.date_added < now - PAGE_LASTS:
                give_up(purchase, now)
            done += purchase.status != before
        except Exception:
            db.session.rollback()
            current_app.logger.exception('sweep: purchase %s', purchase_id)
    return done


def _fee_of(charge):
    """What Stripe kept from a charge it describes, in cents, or None if it
    hasn't worked that out yet."""
    moved = charge.get('balance_transaction') if isinstance(charge, dict) else None
    fee = moved.get('fee') if isinstance(moved, dict) else None
    return fee if isinstance(fee, int) and not isinstance(fee, bool) else None


def read_fee(purchase):
    """What Stripe kept from this purchase's payment, or None."""
    with side(not purchase.live):
        if not purchase.stripe_payment_intent or not configured():
            return None
        try:
            intent = _stripe('GET', f'/payment_intents/{purchase.stripe_payment_intent}',
                             [('expand[]', 'latest_charge.balance_transaction')])
        except PaymentError as e:
            current_app.logger.warning(f'purchase {purchase.id}: fee not read: {e}')
            return None
    return _fee_of(intent.get('latest_charge'))


def record_fees(limit=25):
    """Read Stripe's fee for the payments that don't have one yet, newest
    first. A refunded payment has one too: Stripe keeps it. Returns how many
    were filled in."""
    filled = 0
    for purchase in (Purchase.query.filter(Purchase.fee_cents.is_(None), Purchase.amount_cents > 0,
                                           Purchase.stripe_payment_intent.isnot(None),
                                           # The app's card form has its payment before anything is paid.
                                           Purchase.status.notin_(('created', 'expired')))
                     .order_by(Purchase.id.desc()).limit(limit).all()):
        fee = read_fee(purchase)
        if fee is not None:
            purchase.fee_cents = fee
            filled += 1
    db.session.commit()
    return filled


# ── Once Stripe says it is paid ─────────────────────────────

def _paid_in_full(purchase, session):
    return (isinstance(session, dict) and session.get('id') == purchase.stripe_session_id
            and session.get('payment_status') == 'paid'
            and session.get('amount_total') == purchase.amount_cents
            and str(session.get('currency') or '').lower() == purchase.currency)


def settle(purchase, session, now=None):
    """Act on what Stripe says about a purchase's payment page: order the
    report if it is paid for and nobody has done so yet. Safe to call any
    number of times, from the customer's return and from the webhook at once.
    Returns the purchase as it now stands."""
    now = now or datetime.utcnow()
    if not isinstance(session, dict) or session.get('id') != purchase.stripe_session_id:
        return purchase
    if session.get('status') == 'expired' and purchase.status == 'created':
        purchase.status = 'expired'
        db.session.commit()
        return purchase
    if session.get('payment_status') != 'paid':
        return purchase
    if not _paid_in_full(purchase, session):
        current_app.logger.error(f'purchase {purchase.id}: Stripe session {session.get("id")} is paid but does not match '
                                 f'({session.get("amount_total")} {session.get("currency")})')
        return purchase
    return _take(purchase, session.get('payment_intent'), session, now)


def settle_intent(purchase, intent, now=None):
    """The same for a payment on the app's own card form."""
    now = now or datetime.utcnow()
    if not isinstance(intent, dict) or not on_form(purchase) or intent.get('id') != purchase.stripe_payment_intent:
        return purchase
    if intent.get('status') == 'canceled' and purchase.status == 'created':
        purchase.status = 'expired'
        db.session.commit()
        return purchase
    if intent.get('status') != 'succeeded':
        return purchase
    if intent.get('amount_received') != purchase.amount_cents or str(intent.get('currency') or '').lower() != purchase.currency:
        current_app.logger.error(f'purchase {purchase.id}: Stripe payment {intent.get("id")} is paid but does not match '
                                 f'({intent.get("amount_received")} {intent.get("currency")})')
        return purchase
    return _take(purchase, intent['id'], {'customer_email': intent.get('receipt_email')}, now)


def _take(purchase, payment_intent, session, now):
    """Order what has been paid for, once."""
    # Take it: only one of however many callers gets past this line.
    taken = Purchase.query.filter(
        Purchase.id == purchase.id,
        db.or_(Purchase.status == 'created',
               db.and_(Purchase.status == 'paid', Purchase.report_id.is_(None), Purchase.paid_at < now - STUCK_AFTER)),
    ).update({'status': 'paid', 'paid_at': now, 'stripe_payment_intent': payment_intent},
             synchronize_session=False)
    db.session.commit()
    db.session.refresh(purchase)
    if not taken:
        return purchase
    from garagesystem import quick
    if purchase.kind in quick.KINDS:
        quick.deliver(purchase, now, session)             # not about a car in a garage at all
    elif purchase.car_id is None and purchase.registration:
        from garagesystem import checks
        checks.paid(purchase, session, now)         # a car in nobody's garage yet
    else:
        _deliver(purchase, now)
    return purchase


def _deliver(purchase, now):
    """Order the report a taken purchase paid for, or give the money back."""
    from garagesystem.cars import reports
    from garagesystem.cars.utils import compute_car_insights
    car = db.session.get(Car, purchase.car_id) if purchase.car_id else None
    kind = reports.KINDS.get(purchase.kind)
    if car is None or kind is None:
        return refund(purchase, 'The car is no longer in the garage.')
    problem = reports.missing_for(car, kind)
    if problem:
        return refund(purchase, problem)
    user = db.session.get(User, purchase.user_id) if purchase.user_id else None

    def keep(report):
        # In the same commit as the report itself, so a paid-for report is
        # never left unattached to its payment.
        if report.status != 'failed':
            purchase.report_id, purchase.status, purchase.done_at = report.id, 'delivered', now

    try:
        from garagesystem import checks
        # A forecast bought before the car was in a garage says how far it is driven; otherwise the car's own record does.
        annual_km = checks.stated_annual_km(purchase) or compute_car_insights(car).get('annual_mileage')
        report, error = reports.order(car, kind, user, annual_km=annual_km, paid=True, before_commit=keep)
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f'purchase {purchase.id}: ordering the report broke')
        return refund(db.session.get(Purchase, purchase.id), 'Something went wrong on our side.')
    if report is None or report.status == 'failed':
        from garagesystem.cars import norecord
        return refund(purchase, error or 'The report could not be fetched.', kind.key in norecord.kinds_for(car))
    return purchase


def refund(purchase, reason, nothing=False):
    """Give the whole payment back. nothing: the provider has no such report
    for the car, so there is no use in their trying again. If Stripe won't, the purchase is marked as
    owed a refund and the error is logged for a person to deal with."""
    purchase.error, purchase.none_held = str(reason or '')[:300], nothing
    try:
        if not purchase.stripe_payment_intent:
            raise PaymentError('no payment to refund')
        with side(not purchase.live):
            _stripe('POST', '/refunds', {'payment_intent': purchase.stripe_payment_intent,
                                         'metadata[purchase_id]': str(purchase.id)},
                    idempotency_key=f'refund-{purchase.id}')
        purchase.status = 'refunded'
    except PaymentError as e:
        purchase.status = 'refund_due'
        current_app.logger.error(f'purchase {purchase.id}: REFUND NOT MADE, do it by hand in Stripe: {e}')
    purchase.done_at = datetime.utcnow()
    db.session.commit()
    return purchase


def report_failed(report):
    """A report that was still being prepared when it was paid for has come
    back failed: refund whoever bought it."""
    from garagesystem import vouchers
    vouchers.report_failed(report)          # had for nothing: the free one is theirs to use again
    purchase = Purchase.query.filter_by(report_id=report.id, status='delivered').first()
    if purchase is not None:
        from garagesystem.cars import norecord
        refund(purchase, report.error or 'The report could not be prepared.', report.kind in norecord.kinds_for(report.car))
    return purchase


# ── Stripe calling us ───────────────────────────────────────

def verify_event(payload, header, now=None):
    """The event in a webhook call, if Stripe really sent it; otherwise None.
    Stripe signs the time and the body with the webhook's secret. The test
    side and the live side each have their own, and whichever signed it says
    which side the rest of this call is about."""
    secrets = {test: secret for test, (_, secret) in _pairs().items() if secret}
    if not secrets or not header:
        return None
    parts = [p.split('=', 1) for p in header.split(',') if '=' in p]
    stamp = next((v for k, v in parts if k.strip() == 't'), '')
    given = [v for k, v in parts if k.strip() == 'v1']
    if not stamp.isdigit() or abs((now or time.time()) - int(stamp)) > WEBHOOK_TOLERANCE:
        return None
    signed = stamp.encode() + b'.' + payload
    by = [test for test, secret in secrets.items() if any(
        hmac.compare_digest(hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest(), v) for v in given)]
    if not by:
        return None
    g.stripe_test = by[0]
    try:
        event = json.loads(payload)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def handle_event(event):
    """Do what a webhook event calls for. Events about anything this site
    didn't start are ignored."""
    kind = event.get('type')
    thing = (event.get('data') or {}).get('object') or {}
    if str(kind).startswith('customer.subscription.') or thing.get('mode') == 'subscription':
        from garagesystem import memberships
        return memberships.handle_event(event)
    if kind in ('checkout.session.completed', 'checkout.session.async_payment_succeeded', 'checkout.session.expired'):
        purchase = Purchase.query.filter_by(stripe_session_id=thing.get('id')).first() if thing.get('id') else None
        if purchase is not None and purchase.live == bool(event.get('livemode')):
            settle(purchase, thing)
    elif kind == 'payment_intent.succeeded' and thing.get('id'):
        # Every payment sends this. Only one made on the app's card form is known by it: a page has its own event.
        purchase = Purchase.query.filter_by(stripe_payment_intent=thing['id'], stripe_session_id=None).first()
        if purchase is not None and purchase.live == bool(event.get('livemode')):
            settle_intent(purchase, thing)
    elif kind == 'charge.refunded' and thing.get('refunded') and thing.get('payment_intent'):
        # Refunded by hand in Stripe's dashboard.
        purchase = Purchase.query.filter_by(stripe_payment_intent=thing['payment_intent']).first()
        if purchase is not None and purchase.status in ('delivered', 'refund_due', 'paid'):
            purchase.status, purchase.done_at = 'refunded', datetime.utcnow()
            db.session.commit()


# ── For the pages ───────────────────────────────────────────

STATUS_WORDS = {'paid': 'Being fetched', 'delivered': 'Delivered', 'refunded': 'Refunded', 'refund_due': 'Refund on its way'}


def purchases_of(user):
    """What this person has paid for, newest first, for the Account page."""
    from flask import url_for
    from garagesystem import quick
    from garagesystem.cars import reports
    rows = []
    for p in (Purchase.query.filter(Purchase.user_id == user.id, Purchase.status.in_(tuple(STATUS_WORDS)))
              .order_by(Purchase.date_added.desc()).limit(50)):
        kind = reports.KINDS.get(p.kind) or quick.KINDS.get(p.kind)
        own_page = p.kind in quick.KINDS and p.token
        rows.append({'purchase': p, 'name': kind.name if kind else p.kind, 'status': STATUS_WORDS[p.status],
                     'car': db.session.get(Car, p.car_id) if p.car_id else None,
                     # Something not about a car in the garage is read on a page of its own.
                     'link': url_for('quick.bought', token=p.token) if own_page and p.status == 'delivered' else None,
                     'about': quick.about(p) if own_page else ''})
    return rows
