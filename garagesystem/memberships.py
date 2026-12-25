"""Paid memberships: a garage's tier, paid for monthly or yearly through Stripe.

Stripe keeps the subscription; the garage keeps a copy of what matters
(Garage.stripe_* and sub_*) and its tier follows it. The copy is brought up
to date four ways, any one of which is enough: the customer coming back from
paying, Stripe's webhook, the customer coming back from Stripe's own
"manage" pages, and the nightly job.

  start()   a Stripe payment page for a tier, monthly or yearly
  finish()  they came back from it
  portal()  Stripe's own pages to change plan, change card, see invoices, cancel
  sync()    ask Stripe how a garage's subscription stands

A garage can also be put on a tier by hand (Admin page) with no subscription
at all; nothing here touches that until the garage buys one.

Who can buy: administrators whenever Stripe is set up (to try it); everyone
else with live keys once MEMBERSHIPS_OPEN is on and each plan's limits are
applied (TIERS_ENFORCED): until they are, everyone has everything and there
is nothing to sell. Never with test keys, when a pretend card would buy real
allowances.
"""
import hashlib
from datetime import datetime

from flask import current_app

from garagesystem import db, tiers
from garagesystem.models import Garage, MembershipPayment
from garagesystem.payments import PaymentError, _fee_of, _stripe, configured, has_live, open_page, side, test_mode

INTERVALS = {'year': 'a year', 'month': 'a month'}
# Stripe's statuses under which the garage keeps what it pays for. past_due
# is a failed renewal Stripe is still retrying: they keep it meanwhile.
PAID = ('active', 'trialing', 'past_due')
OVER = ('canceled', 'unpaid', 'incomplete_expired', 'paused')


def open_to(user):
    """Whether this person may buy a membership."""
    if not configured() or user is None or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_admin', False):
        return True
    return state() == 'open'


def state():
    """One word for the Admin page: 'off' (no keys), 'test' (test keys),
    'closed' (the switch is off), 'limits' (the switch is on but the plans'
    limits aren't applied) or 'open'."""
    if not configured():
        return 'off'
    if not has_live():
        return 'test'
    if not current_app.config.get('MEMBERSHIPS_OPEN'):
        return 'closed'
    return 'open' if tiers.enforced() else 'limits'


def cents(tier, interval):
    return tier.year_cents if interval == 'year' else tier.month_cents


def has_membership(garage):
    """A subscription that is paid up (or being retried), made with the keys
    in use now."""
    return bool(garage is not None and garage.stripe_subscription_id and garage.sub_status in PAID
                and bool(garage.stripe_live) == (not test_mode()))


# ── What Stripe sells ───────────────────────────────────────
# One product per tier and one price per tier and interval, made the first
# time they are needed and found again by their lookup key. The amount is in
# the key, so changing a price in tiers.py makes a new one for new members
# and leaves existing members on what they agreed to.

_found = {}


def _lookup_key(tier, interval):
    return f'tmc-{tier.key}-{interval}-{cents(tier, interval)}'


def _tier_of(price):
    """The tier a Stripe price is for, from its lookup key."""
    parts = str((price or {}).get('lookup_key') or '').split('-')
    return parts[1] if len(parts) == 4 and parts[0] == 'tmc' and parts[1] in tiers.TIERS else None


def _product_id(tier):
    product = f'tmc-{tier.key}'
    try:
        _stripe('GET', f'/products/{product}')
    except PaymentError as e:
        if e.status != 404:
            raise
        _stripe('POST', '/products', {'id': product, 'name': f'{tier.name} membership',
                                      'description': f'{current_app.config.get("APP_NAME", "Too Many Cars")}: {tier.name}'})
    return product


def price_id(tier, interval):
    key = _lookup_key(tier, interval)
    mine = (key, test_mode())
    if mine not in _found:
        listed = _stripe('GET', '/prices', [('lookup_keys[]', key), ('active', 'true'), ('limit', 1)]).get('data') or []
        if listed:
            _found[mine] = listed[0]['id']
        else:
            _found[mine] = _stripe('POST', '/prices', {
                'currency': 'eur', 'unit_amount': cents(tier, interval), 'recurring[interval]': interval,
                'product': _product_id(tier), 'lookup_key': key, 'nickname': f'{tier.name}, {INTERVALS[interval]}',
            }, idempotency_key=f'price-{key}')['id']
    return _found[mine]


# ── Starting one ────────────────────────────────────────────

def _forget_other_mode(garage):
    """Ids made with test keys mean nothing to the live account, and the
    other way round: drop them rather than ask Stripe about strangers."""
    if garage.stripe_customer_id and bool(garage.stripe_live) != (not test_mode()):
        if garage.stripe_live and garage.stripe_subscription_id and garage.sub_status in PAID:
            # Dropping it would leave a real subscription charging with
            # nothing on the site to show for it: leave it be.
            return
        if garage.stripe_subscription_id:
            garage.tier = 'free'
        garage.stripe_customer_id = garage.stripe_subscription_id = None
        garage.sub_status = garage.sub_interval = garage.sub_renews_at = garage.sub_ending = None
        garage.sub_channel = garage.sub_apple_token_id = None
        db.session.commit()


def _customer(garage, user):
    _forget_other_mode(garage)
    if garage.stripe_customer_id and bool(garage.stripe_live) != (not test_mode()):
        raise PaymentError('this garage has a live membership, so it cannot take a test one')
    if not garage.stripe_customer_id:
        garage.stripe_customer_id = _stripe('POST', '/customers', {
            'email': user.email, 'name': user.full_name or user.display_name, 'metadata[garage_id]': str(garage.id)},
            idempotency_key=f'customer-{garage.id}-{user.id}-{test_mode()}')['id']
        garage.stripe_live = not test_mode()
        db.session.commit()
    return garage.stripe_customer_id


def start(garage, user, tier, interval, return_url, cancel_url):
    """The address of a Stripe payment page for this tier. return_url gets
    ?session_id=... added by Stripe."""
    customer = _customer(garage, user)
    from garagesystem import inapp
    # Started in the phone app: the subscription says so, and so does every payment it takes.
    from_app = {'subscription_data[metadata][channel]': inapp.IOS,
                'subscription_data[metadata][apple_token]': str(inapp.token_id() or '')} if inapp.in_app() else {}
    session = open_page({
        **from_app,
        'mode': 'subscription',
        'customer': customer,
        'client_reference_id': f'garage-{garage.id}',
        'success_url': return_url + '?session_id={CHECKOUT_SESSION_ID}',
        'cancel_url': cancel_url,
        'line_items[0][price]': price_id(tier, interval),
        'line_items[0][quantity]': 1,
        'metadata[garage_id]': str(garage.id),
        'subscription_data[metadata][garage_id]': str(garage.id),
        # They ticked "Start straight away... no refund once anything is fetched" just before this.
        'subscription_data[metadata][agreed_no_refund_once_fetched]': datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
        'custom_text[submit][message]': f'Renews every {interval} until you cancel, which you can do at any time '
                                        f'from your Account page.',
    })
    return session['url']


def finish(garage, session_id):
    """Back from the payment page: take up the subscription it made. Returns
    whether the garage now has a membership."""
    session = _stripe('GET', f'/checkout/sessions/{session_id}', [('expand[]', 'subscription')])
    if (session.get('mode') != 'subscription' or session.get('status') != 'complete'
            or not garage.stripe_customer_id or session.get('customer') != garage.stripe_customer_id):
        return False
    subscription = session.get('subscription')
    if not isinstance(subscription, dict):
        return False
    apply(garage, subscription)
    note_payments(garage)
    return has_membership(garage)


# ── Keeping in step ─────────────────────────────────────────

def apply(garage, subscription):
    """Make the garage match a subscription as Stripe describes it."""
    status = subscription.get('status')
    item = ((subscription.get('items') or {}).get('data') or [{}])[0]
    price = item.get('price') or {}
    tier = _tier_of(price)
    if status in PAID and tier:
        ends = item.get('current_period_end') or subscription.get('current_period_end')
        garage.tier = tier
        garage.stripe_subscription_id = subscription.get('id')
        garage.stripe_customer_id = subscription.get('customer') or garage.stripe_customer_id
        garage.stripe_live = not test_mode()
        garage.sub_status = status
        garage.sub_interval = (price.get('recurring') or {}).get('interval')
        garage.sub_renews_at = datetime.utcfromtimestamp(ends) if ends else None
        garage.sub_ending = bool(subscription.get('cancel_at_period_end') or subscription.get('cancel_at'))
        about = subscription.get('metadata') or {}
        garage.sub_channel = about.get('channel') or None
        garage.sub_apple_token_id = int(about['apple_token']) if str(about.get('apple_token') or '').isdigit() else None
    elif status in OVER and garage.stripe_subscription_id == subscription.get('id'):
        # Only the subscription the garage is on can end its membership: a
        # late word about an old one changes nothing.
        garage.tier = 'free'
        garage.stripe_subscription_id = None
        garage.sub_status = garage.sub_interval = garage.sub_renews_at = garage.sub_ending = None
        garage.sub_channel = garage.sub_apple_token_id = None
    db.session.commit()
    return garage


def sync(garage):
    """Ask Stripe how the garage's subscription stands and match it."""
    _forget_other_mode(garage)
    if not garage.stripe_subscription_id or not configured() or bool(garage.stripe_live) != (not test_mode()):
        return garage
    try:
        return apply(garage, _stripe('GET', f'/subscriptions/{garage.stripe_subscription_id}'))
    except PaymentError as e:
        if e.status == 404:
            return apply(garage, {'id': garage.stripe_subscription_id, 'status': 'canceled'})
        raise


def record_payments(garage):
    """Note every payment Stripe has taken from this garage's customer, with
    Stripe's fee, on whichever side it was made. Only memberships are paid
    through a garage's customer; a report is paid for as a guest. Returns
    how many were new."""
    if not garage.stripe_customer_id or garage.stripe_live is None:
        return 0
    with side(not garage.stripe_live):
        if not configured():
            return 0
        charges = _stripe('GET', '/charges', [('customer', garage.stripe_customer_id), ('limit', '100'),
                                              ('expand[]', 'data.balance_transaction')])
    new = 0
    for charge in charges.get('data') or []:
        if not isinstance(charge, dict) or charge.get('status') != 'succeeded' or not charge.get('id') or not charge.get('created'):
            continue
        payment = MembershipPayment.query.filter_by(stripe_charge_id=charge['id']).first()
        if payment is None:
            payment = MembershipPayment(stripe_charge_id=charge['id'], garage_id=garage.id, tier=garage.tier,
                                        live=bool(garage.stripe_live), paid_at=datetime.utcfromtimestamp(charge['created']),
                                        channel=garage.sub_channel, apple_token_id=garage.sub_apple_token_id,
                                        subscription_id=garage.stripe_subscription_id)
            db.session.add(payment)
            new += 1
        payment.amount_cents = int(charge.get('amount') or 0) - int(charge.get('amount_refunded') or 0)
        fee = _fee_of(charge)
        payment.fee_cents = fee if fee is not None else payment.fee_cents
    db.session.commit()
    return new


def note_payments(garage):
    """record_payments, for where a failure must not get in the way."""
    try:
        return record_payments(garage)
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f'garage {garage.id}: membership payments not read')
        return 0


def record_all_payments():
    """The nightly job: every garage that has ever had a Stripe customer."""
    return sum(note_payments(g) for g in Garage.query.filter(Garage.stripe_customer_id.isnot(None)).all())


def sync_all():
    """The nightly job: every garage with a subscription. Returns (checked, failed)."""
    checked = failed = 0
    for garage in Garage.query.filter(Garage.stripe_subscription_id.isnot(None)).all():
        try:
            sync(garage)
            checked += 1
        except Exception:
            db.session.rollback()
            failed += 1
            current_app.logger.exception(f'membership sync failed for garage {garage.id}')
    return checked, failed


def _garage_of(subscription):
    garage = Garage.query.filter_by(stripe_subscription_id=subscription.get('id')).first() if subscription.get('id') else None
    if garage is None and subscription.get('customer'):
        garage = Garage.query.filter_by(stripe_customer_id=subscription['customer']).first()
    return garage


def handle_event(event):
    """A webhook event about a subscription, or a subscription payment page
    being completed. What the event carries can be stale by the time it
    arrives (they come out of order), so Stripe is asked for the latest."""
    if bool(event.get('livemode')) != (not test_mode()):
        return
    thing = (event.get('data') or {}).get('object') or {}
    if thing.get('object') == 'checkout.session':
        if event.get('type') != 'checkout.session.completed' or not thing.get('subscription'):
            return
        thing = {'id': thing['subscription'], 'customer': thing.get('customer')}
    garage = _garage_of(thing)
    if garage is None or bool(garage.stripe_live) != (not test_mode()):
        return
    try:
        apply(garage, _stripe('GET', f'/subscriptions/{thing["id"]}'))
    except PaymentError as e:
        current_app.logger.warning(f'garage {garage.id}: could not re-read subscription: {e}')
        if thing.get('status'):
            apply(garage, thing)
    note_payments(garage)


# ── Managing one ────────────────────────────────────────────

def _portal_configuration():
    """Stripe's manage pages set up for these tiers: cancel at the end of the
    period, change card, see invoices, switch between the tiers and between
    monthly and yearly. Made once and found again by a mark in its metadata,
    which changes when the prices do."""
    plans = [(tier, [price_id(tier, interval) for interval in INTERVALS])
             for tier in (tiers.TIERS[k] for k in tiers.ORDER) if tier.month_cents]
    mark = hashlib.sha1('|'.join(p for _, prices in plans for p in prices).encode()).hexdigest()[:20]
    mine = ('portal', mark, test_mode())
    if mine in _found:
        return _found[mine]
    for existing in _stripe('GET', '/billing_portal/configurations', [('active', 'true'), ('limit', 100)]).get('data') or []:
        if (existing.get('metadata') or {}).get('tmc') == mark:
            _found[mine] = existing['id']
            return existing['id']
    data = {
        'business_profile[headline]': f'{current_app.config.get("APP_NAME", "Too Many Cars")} membership',
        'features[invoice_history][enabled]': 'true',
        'features[payment_method_update][enabled]': 'true',
        'features[subscription_cancel][enabled]': 'true',
        'features[subscription_cancel][mode]': 'at_period_end',
        'features[subscription_update][enabled]': 'true',
        'features[subscription_update][default_allowed_updates][0]': 'price',
        # Charged (or credited) for the difference there and then.
        'features[subscription_update][proration_behavior]': 'always_invoice',
        'metadata[tmc]': mark,
    }
    for i, (tier, prices) in enumerate(plans):
        data[f'features[subscription_update][products][{i}][product]'] = _product_id(tier)
        for j, price in enumerate(prices):
            data[f'features[subscription_update][products][{i}][prices][{j}]'] = price
    _found[mine] = _stripe('POST', '/billing_portal/configurations', data)['id']
    return _found[mine]


def portal(garage, return_url):
    """The address of Stripe's manage pages for this garage."""
    data = {'customer': garage.stripe_customer_id, 'return_url': return_url}
    try:
        data['configuration'] = _portal_configuration()
    except PaymentError as e:
        # Fall back on whatever is set as the default in Stripe's dashboard.
        current_app.logger.error(f'membership portal could not be set up, using the default: {e}')
    return _stripe('POST', '/billing_portal/sessions', data)['url']


def cancel_now(garage):
    """End the subscription at once, with no refund: for a garage that is
    being deleted. Raises PaymentError if Stripe can't be told."""
    _forget_other_mode(garage)
    if not garage.stripe_subscription_id:
        return
    try:
        _stripe('DELETE', f'/subscriptions/{garage.stripe_subscription_id}')
    except PaymentError as e:
        if e.status != 404:
            raise
    apply(garage, {'id': garage.stripe_subscription_id, 'status': 'canceled'})


def summary(garage):
    """What the Account page says about a garage's membership, or None."""
    if not has_membership(garage):
        return None
    tier = tiers.of(garage)
    interval = garage.sub_interval if garage.sub_interval in INTERVALS else 'month'
    return {'tier': tier, 'cents': cents(tier, interval), 'per': INTERVALS[interval], 'on': garage.sub_renews_at,
            'ending': bool(garage.sub_ending), 'late': garage.sub_status == 'past_due'}
