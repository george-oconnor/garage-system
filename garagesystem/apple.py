"""Telling Apple what was sold in the phone app.

Sales made in the app's browser (garagesystem/inapp.py) are owed Apple a
commission, and Apple asks to be told of each one, of each refund, and of
every purchase token it handed out, sold on or not, through its External
Purchase Server API. Apple then invoices the commission monthly.

    collect()   makes a line (AppleLine) for every in-app sale, refund and
                membership payment that doesn't have one yet
    reports()   the reports that are due: one per token, holding its lines
                not yet accepted, or saying a token has bought nothing
    run()       sends them (the nightly job), and notes what Apple said

Nothing is sent until the site is given its Apple key:

    APPLE_ISSUER_ID   the issuer id, from App Store Connect > Users and Access > Integrations
    APPLE_KEY_ID      the id of an In-App Purchase key made there
    APPLE_KEY_FILE    where that key's .p8 file is on the server
    APPLE_BUNDLE_ID   the app's bundle identifier

Amounts go in thousandths of a euro. No tax is charged, so the figure with
tax and the figure without are the same.
"""
import json
import os
import time
import uuid
from datetime import datetime, timedelta

import requests
from flask import current_app

from garagesystem import db
from garagesystem.models import AppleLine, AppleToken, Garage, MembershipPayment, Purchase

LIVE = 'https://api.storekit.apple.com/externalPurchase/v1/reports'
SANDBOX = 'https://api.storekit-sandbox.apple.com/externalPurchase/v1/reports'
IOS = 'ios'
TAX_COUNTRY = 'IRL'
# A token that has bought nothing is reported as such once it is this old.
QUIET_AFTER = timedelta(days=10)
TIMEOUT = 20


class AppleError(Exception):
    pass


# ── The key ─────────────────────────────────────────────────

def _setting(name):
    return (current_app.config.get(name) or '').strip()


def configured():
    return all(_setting(n) for n in ('APPLE_ISSUER_ID', 'APPLE_KEY_ID', 'APPLE_KEY_FILE', 'APPLE_BUNDLE_ID'))


def read_key(path):
    """A .p8 key's text. A path that isn't absolute is inside instance/."""
    if not os.path.isabs(path):
        path = os.path.join(current_app.instance_path, path)
    try:
        with open(path) as f:
            return f.read()
    except OSError as e:
        raise AppleError(f"Apple's key file can't be read: {e.strerror}")


def signed(now=None):
    """The token Apple wants on each request: ours for a few minutes."""
    import jwt
    now = int(now or time.time())
    try:
        return jwt.encode(
            {'iss': _setting('APPLE_ISSUER_ID'), 'iat': now, 'exp': now + 600, 'aud': 'appstoreconnect-v1',
             'bid': _setting('APPLE_BUNDLE_ID')},
            read_key(_setting('APPLE_KEY_FILE')), algorithm='ES256',
            headers={'kid': _setting('APPLE_KEY_ID'), 'typ': 'JWT'})
    except (ValueError, TypeError, jwt.PyJWTError) as e:
        raise AppleError(f"Apple's key isn't one that can sign: {e}")


# ── Lines ───────────────────────────────────────────────────

def _ms(when):
    return int((when - datetime(1970, 1, 1)).total_seconds() * 1000)


def _milli(cents):
    return int(cents) * 10


def _money(cents, net):
    return {'amountTaxInclusive': _milli(cents), 'amountTaxExclusive': _milli(cents), 'taxAmount': 0,
            'netAmountTaxExclusive': _milli(net), 'reportingCurrency': 'EUR', 'pricingCurrency': 'EUR',
            'taxCountry': TAX_COUNTRY}


def _token_for(token_id, user_id, real):
    """The token a sale is reported against: the one the app sent with it,
    else that buyer's newest. A sale paid with Stripe's test keys is only
    ever reported against one of Apple's sandbox tokens, and a real sale
    never against one."""
    token = db.session.get(AppleToken, token_id) if token_id else None
    if token is None and user_id:
        token = (AppleToken.query.filter_by(user_id=user_id, sandbox=not real)
                 .order_by(AppleToken.id.desc()).first())
    return token if token is not None and token.sandbox == (not real) else None


def _line(token, kind, **about):
    line = AppleLine(line_item_id=str(uuid.uuid4()), apple_token_id=token.id, kind=kind, **about)
    db.session.add(line)
    db.session.flush()
    return line


def _period(payment):
    """(interval, days) the payment bought, judged from what it cost."""
    from garagesystem import tiers
    tier = tiers.TIERS.get(payment.tier)
    if tier is not None and tier.year_cents and abs(payment.amount_cents - tier.year_cents) <= 1:
        return 'year', 365
    if tier is not None and abs(payment.amount_cents - tier.month_cents) > 1 and payment.garage_id:
        # Neither price: the difference paid on changing plan part-way through.
        garage = db.session.get(Garage, payment.garage_id)
        if garage is not None and garage.sub_interval == 'year':
            return 'year', 365
    return 'month', 30


def collect():
    """Make the lines that are missing. Returns (lines made, in-app sales
    with no token to report them against)."""
    made, orphans = 0, 0
    have = {(l.kind, l.purchase_id, l.membership_payment_id)
            for l in AppleLine.query.with_entities(AppleLine.kind, AppleLine.purchase_id, AppleLine.membership_payment_id)}
    for p in Purchase.query.filter(Purchase.channel == IOS, Purchase.paid_at.isnot(None)).order_by(Purchase.id):
        token = _token_for(p.apple_token_id, p.user_id, p.live)
        if token is None:
            orphans += 1 if p.live else 0
            continue
        if ('buy', p.id, None) not in have:
            _line(token, 'buy', purchase_id=p.id, amount_cents=p.amount_cents, happened_at=p.paid_at)
            made += 1
        if p.status == 'refunded' and ('refund', p.id, None) not in have:
            _line(token, 'refund', purchase_id=p.id, amount_cents=p.amount_cents, happened_at=p.done_at or datetime.utcnow())
            made += 1
    from garagesystem.models import GarageMember
    owner_of = dict(db.session.query(GarageMember.garage_id, GarageMember.user_id).filter(GarageMember.role == 'owner').all())
    for d in MembershipPayment.query.filter(MembershipPayment.channel == IOS, MembershipPayment.amount_cents > 0
                                            ).order_by(MembershipPayment.paid_at, MembershipPayment.id):
        if ('sub', None, d.id) in have:
            continue
        token = _token_for(d.apple_token_id, owner_of.get(d.garage_id), d.live)
        if token is None:
            orphans += 1 if d.live else 0
            continue
        _line(token, 'sub', membership_payment_id=d.id, amount_cents=d.amount_cents, happened_at=d.paid_at)
        made += 1
    db.session.commit()
    return made, orphans


def _subscription_fields(line):
    """Where a membership payment sits in its subscription: the first is
    the start, each later one a renewal that points back at the start."""
    payment = db.session.get(MembershipPayment, line.membership_payment_id)
    same = MembershipPayment.query.filter(MembershipPayment.channel == IOS, MembershipPayment.amount_cents > 0)
    same = (same.filter_by(subscription_id=payment.subscription_id) if payment.subscription_id
            else same.filter_by(garage_id=payment.garage_id, subscription_id=None))
    earlier = [d for d in same.order_by(MembershipPayment.paid_at, MembershipPayment.id)
               if (d.paid_at, d.id) < (payment.paid_at, payment.id)]
    interval, days = _period(payment)
    fields = {
        'productType': 'SUBSCRIPTION', 'productIdentifier': f'plan.{payment.tier or "plan"}.{interval}', 'quantity': 1,
        'subscriptionEvent': 'RENEWAL' if earlier else 'SUBSCRIPTION_START',
        'subscriptionStartDate': _ms(payment.paid_at),
        'subscriptionEndDate': _ms(payment.paid_at + timedelta(days=days)),
        'subscriptionDaysOfPaidService': sum(_period(d)[1] for d in earlier),
    }
    if earlier:
        start = AppleLine.query.filter_by(kind='sub', membership_payment_id=earlier[0].id).first()
        if start is not None:
            fields['referenceLineItemId'] = start.line_item_id
    return fields


def body_of(line):
    """The line as Apple is sent it."""
    item = {'lineItemId': line.line_item_id, 'creationDate': _ms(line.happened_at)}
    if line.kind == 'refund':
        bought = AppleLine.query.filter_by(kind='buy', purchase_id=line.purchase_id).first()
        item.update(eventType='REFUND', referenceLineItemId=bought.line_item_id if bought else None,
                    **_money(line.amount_cents, 0))
    elif line.kind == 'buy':
        purchase = db.session.get(Purchase, line.purchase_id)
        item.update(eventType='BUY', productType='ONE_TIME_BUY',
                    productIdentifier=f'report.{purchase.kind if purchase else "report"}', quantity=1,
                    **_money(line.amount_cents, line.amount_cents))
    else:
        item.update(eventType='BUY', **_subscription_fields(line), **_money(line.amount_cents, line.amount_cents))
    return item


def _ready(line):
    """A refund waits for its sale, and a renewal for its start, to be
    accepted first: Apple has to know the line being pointed at."""
    if line.kind == 'refund':
        bought = AppleLine.query.filter_by(kind='buy', purchase_id=line.purchase_id).first()
        return bought is not None and bought.reported_at is not None
    if line.kind == 'sub':
        fields = _subscription_fields(line)
        if fields['subscriptionEvent'] == 'RENEWAL':
            start = AppleLine.query.filter_by(line_item_id=fields.get('referenceLineItemId') or '').first()
            return start is not None and start.reported_at is not None
    return True


def reports(now=None):
    """What is due to Apple: [(token, body, lines)]. A token's lines go in
    one report; a token that has bought nothing gets a report saying so."""
    now = now or datetime.utcnow()
    due = []
    for token in AppleToken.query.order_by(AppleToken.id):
        lines = [l for l in AppleLine.query.filter_by(apple_token_id=token.id, reported_at=None).order_by(AppleLine.id)
                 if _ready(l)]
        if lines:
            # A report Apple turned down is sent again under the same name once it is put right.
            name = next((l.request_identifier for l in lines if l.request_identifier), None) or str(uuid.uuid4())
            due.append((token, {'requestIdentifier': name, 'externalPurchaseId': token.external_purchase_id,
                                'status': 'LINE_ITEM', 'lineItems': [body_of(l) for l in lines]}, lines))
        elif (token.reported_at is None and now - token.date_added >= QUIET_AFTER
              and AppleLine.query.filter_by(apple_token_id=token.id).count() == 0):
            due.append((token, {'requestIdentifier': token.request_identifier or str(uuid.uuid4()),
                                'externalPurchaseId': token.external_purchase_id, 'status': 'NO_LINE_ITEM'}, []))
    return due


# ── Sending ─────────────────────────────────────────────────

def send(token, body, lines, now=None):
    """One report. Returns whether Apple took it; raises AppleError when
    Apple can't be reached or won't hear from us at all."""
    now = now or datetime.utcnow()
    for line in lines:
        line.request_identifier = body['requestIdentifier']
    token.request_identifier = body['requestIdentifier']
    db.session.commit()
    try:
        answer = requests.put(SANDBOX if token.sandbox else LIVE, json=body, timeout=TIMEOUT,
                              headers={'Authorization': f'Bearer {signed()}'})
    except requests.exceptions.RequestException as e:
        raise AppleError(f"Apple couldn't be reached: {type(e).__name__}")
    if answer.status_code == 200:
        for line in lines:
            line.reported_at, line.error = now, None
        token.reported_at, token.error = now, None
        db.session.commit()
        return True
    if answer.status_code == 400:
        # Apple took none of it. Keep what it said; the report goes again next time.
        said = (answer.text or '')[:500]
        for line in lines:
            line.error = said
        token.error = said
        db.session.commit()
        current_app.logger.error(f'apple report {body["requestIdentifier"]} refused: {said}')
        return False
    raise AppleError(f'Apple answered {answer.status_code}')


def run(now=None):
    """The nightly job. Returns a dict: what was made, sent and refused, or
    why nothing was sent."""
    made, orphans = collect()
    due = reports(now)
    result = {'made': made, 'orphans': orphans, 'due': len(due), 'sent': 0, 'refused': 0}
    if not due:
        return result
    if not configured():
        result['skipped'] = "the site hasn't been given its Apple key"
        return result
    try:
        # Twice round: a refund or a renewal becomes ready once its sale has been taken.
        for _ in range(2):
            for token, body, lines in due:
                if send(token, body, lines, now):
                    result['sent'] += 1
                else:
                    result['refused'] += 1
            due = [d for d in reports(now) if not any(l.error for l in d[2]) and not d[0].error]
            if not due:
                break
    except AppleError as e:
        result['skipped'] = str(e)
        current_app.logger.error(f'apple reports: {e}')
    return result


# ── For the Finance page ────────────────────────────────────

def percent():
    try:
        return float(current_app.config.get('APPLE_COMMISSION_PERCENT', 10))
    except (TypeError, ValueError):
        return 10.0


def commission(cents):
    return round(cents * percent() / 100)


def standing():
    """Where reporting stands, for the Finance page."""
    waiting = AppleLine.query.filter_by(reported_at=None).count()
    refused = AppleLine.query.filter(AppleLine.reported_at.is_(None), AppleLine.error.isnot(None)).count()
    last = db.session.query(db.func.max(AppleLine.reported_at)).scalar()
    return {'configured': configured(), 'waiting': waiting, 'refused': refused, 'last': last,
            'tokens': AppleToken.query.count()}


def preview():
    """What would be sent now, as text, for `flask apple-report --dry-run`."""
    collect()
    return json.dumps([body for _, body, _ in reports()], indent=2)
