"""Google Analytics, behind cookie consent.

Off unless GA_MEASUREMENT_ID is set. When it is, every page carries the
consent banner and static/consent.js, which loads Analytics only after the
visitor agrees.

Pages whose address contains a secret (a password reset, email confirmation
or unsubscribe link) are never measured: the banner still works there, but
the script isn't given the measurement id. Everywhere else Google is told the
route's pattern, not the real address, so ids and tokens stay out of it.

Buying is measured too, as Analytics' own ecommerce events, for a report or
check (view_item, begin_checkout, purchase, refund) and for a membership
(view_item_list, begin_checkout, purchase, then membership_change,
membership_cancel and membership_resume). An event says what kind of thing
and its price, never the car, the person or anything of Stripe's.

  on the page      the route records the event (record, viewed) and the page
                   it is rendering hands it to consent.js
  leaving for      the order form carries the event (checkout_event) and
  Stripe           consent.js sends it as the form is submitted, so someone
                   who never comes back is still counted as having started
  back from        the route records it; it is kept in the session until the
  Stripe           next page is shown, since the route itself only redirects

Like page views, none of it reaches Google without the visitor's yes. An
administrator's own orders are left out.
"""
from datetime import date

from flask import current_app, request, session
from flask_login import current_user

EVENTS_KEY = 'ga_events'        # waiting for the next page shown
SENT_KEY = 'ga_sent'            # purchases already reported from this browser
CURRENCY = 'EUR'

# Endpoints reached by a secret link.
UNMEASURED_ENDPOINTS = frozenset({
    'users.reset_token', 'users.verify_email', 'users.unsubscribe_reminders',
})


def measurement_id():
    return (current_app.config.get('GA_MEASUREMENT_ID') or '').strip()


def analytics_context():
    """Template values for the consent banner and script; {} when Analytics
    isn't configured."""
    ga_id = measurement_id()
    if not ga_id:
        return {'analytics': None}
    rule = request.url_rule
    return {'analytics': {
        'id': '' if request.endpoint in UNMEASURED_ENDPOINTS else ga_id,
        'page_path': rule.rule if rule is not None else '/(not found)',
        'page_name': request.endpoint or 'not-found',
        'events': take_events,
    }}


# ── Events ──────────────────────────────────────────────────

def _measured():
    """Whether to note what this person does: Analytics is on, and they
    aren't an administrator trying the site out."""
    return bool(measurement_id()) and not getattr(current_user, 'is_admin', False)


def record(name, **params):
    """Note an event for the next page this browser is shown."""
    if not _measured():
        return
    waiting = list(session.get(EVENTS_KEY) or [])
    waiting.append({'name': name, 'params': params})
    session[EVENTS_KEY] = waiting[-20:]


def take_events():
    """The events waiting for this page, handed over once. The layout calls
    this; a page that must not be measured leaves them for the next one."""
    if request.endpoint in UNMEASURED_ENDPOINTS:
        return []
    return session.pop(EVENTS_KEY, None) or []


def _euros(cents):
    return round((cents or 0) / 100, 2)


def report_item(kind, cents):
    """A report or check, as Analytics lists a thing for sale."""
    return {'item_id': kind.key, 'item_name': kind.name, 'item_category': 'Report', 'price': _euros(cents), 'quantity': 1}


def tier_item(tier, interval):
    from garagesystem import memberships
    return {'item_id': tier.key, 'item_name': tier.name, 'item_category': 'Membership', 'item_variant': interval,
            'price': _euros(memberships.cents(tier, interval)), 'quantity': 1}


def _of(item, **more):
    return dict(currency=CURRENCY, value=item['price'], items=[item], **more)


def viewed(item):
    """Someone is looking at the page that sells this."""
    record('view_item', **_of(item))


def viewed_list(items, name):
    record('view_item_list', item_list_id=name.lower().replace(' ', '_'), item_list_name=name, items=items)


def checkout_event(item):
    """The event an order form carries, sent as the form goes off to Stripe.
    None when this person's orders aren't measured."""
    return {'name': 'begin_checkout', 'params': _of(item)} if _measured() else None


def _once(key):
    """True the first time this browser reports this thing. Analytics also
    drops a purchase it has had before, by its transaction id."""
    sent = list(session.get(SENT_KEY) or [])
    if key in sent:
        return False
    session[SENT_KEY] = (sent + [key])[-50:]
    return True


def _purchase_item(purchase):
    from garagesystem.cars import reports
    kind = reports.KINDS.get(purchase.kind)
    if kind is None:
        return None
    return report_item(kind, purchase.amount_cents)


def bought(purchase):
    """A report or check has been paid for."""
    item = _purchase_item(purchase)
    if item is None or not _measured() or not _once(f'p{purchase.id}'):
        return
    record('purchase', **_of(item, transaction_id=f'p{purchase.id}'))


def refunded(purchase):
    """Its money has gone back, or is going to. Analytics is told of the
    purchase first if it never was, so the two cancel out."""
    item = _purchase_item(purchase)
    if item is None or not _measured():
        return
    bought(purchase)
    if _once(f'r{purchase.id}'):
        record('refund', **_of(item, transaction_id=f'p{purchase.id}'))


def joined(garage):
    """A membership has been paid for. The transaction is named for the
    garage and the day, so coming back to the page twice counts once."""
    from garagesystem import memberships, tiers
    tier = tiers.of(garage)
    interval = garage.sub_interval if garage.sub_interval in memberships.INTERVALS else 'month'
    reference = f'm{garage.id}-{date.today():%Y%m%d}'
    if not tier.month_cents or not _measured() or not _once(reference):
        return
    record('purchase', **_of(tier_item(tier, interval), transaction_id=reference))


def membership_standing(garage):
    """What membership_moved compares: the tier, and whether it is ending."""
    from garagesystem import memberships, tiers
    return (tiers.of(garage).key if memberships.has_membership(garage) else None, bool(garage.sub_ending))


def membership_moved(before, garage):
    """Back from Stripe's manage pages: say what changed there, if anything."""
    after = membership_standing(garage)
    (was, was_ending), (now, ending) = before, after
    if was and now and was != now:
        record('membership_change', from_tier=was, to_tier=now)
    if was and (not now or (ending and not was_ending)):
        record('membership_cancel', tier=was)
    elif now and was_ending and not ending:
        record('membership_resume', tier=now)
