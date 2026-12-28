"""What Apple is told of the sales made in the app (garagesystem/apple.py)."""
from datetime import datetime, timedelta

import pytest

from garagesystem import apple, db as _db, finance
from garagesystem.models import AppleLine, AppleToken, MembershipPayment, Purchase
from tests.conftest import login

NOW = datetime(2026, 12, 24, 12)


@pytest.fixture
def key(app, tmp_path):
    """An Apple key of our own making, where the site is told to find it."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    private = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / 'AuthKey_TEST.p8'
    path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    app.config.update(APPLE_ISSUER_ID='issuer-1', APPLE_KEY_ID='KEY123', APPLE_KEY_FILE=str(path),
                      APPLE_BUNDLE_ID='ie.toomanycars.app')
    return private.public_key()


class Apple:
    """Stands in for Apple's reporting service."""

    def __init__(self):
        self.got, self.status, self.text = [], 200, ''

    def put(self, url, json=None, headers=None, timeout=None):
        self.got.append((url, json, headers))
        status, text = self.status, self.text

        class Answer:
            status_code = status
        Answer.text = text
        return Answer()


@pytest.fixture
def served(monkeypatch):
    fake = Apple()
    monkeypatch.setattr(apple.requests, 'put', fake.put)
    return fake


def _token(user, purchase_id='11111111-2222-3333-4444-555555555555', **more):
    token = AppleToken(user_id=user.id, external_purchase_id=purchase_id, token_type='IN_APP',
                       sandbox=purchase_id.startswith('SANDBOX'), date_added=NOW, **more)
    _db.session.add(token)
    _db.session.flush()
    return token


def _sale(user, token=None, amount=1999, kind='history_check', status='delivered', live=True, channel='ios', **more):
    sale = Purchase(user_id=user.id, garage_id=user.garage.id, kind=kind, amount_cents=amount, status=status, live=live,
                    channel=channel, apple_token_id=token.id if token else None, paid_at=NOW, date_added=NOW, **more)
    _db.session.add(sale)
    _db.session.flush()
    return sale


# ── The key ─────────────────────────────────────────────────

def test_each_request_is_signed_as_apple_asks(app, key):
    import jwt
    token = apple.signed(now=1_700_000_000)
    assert jwt.get_unverified_header(token) == {'alg': 'ES256', 'kid': 'KEY123', 'typ': 'JWT'}
    said = jwt.decode(token, key, algorithms=['ES256'], audience='appstoreconnect-v1', options={'verify_exp': False})
    assert said == {'iss': 'issuer-1', 'iat': 1_700_000_000, 'exp': 1_700_000_600, 'aud': 'appstoreconnect-v1',
                    'bid': 'ie.toomanycars.app'}


def test_a_key_file_that_is_missing_or_is_not_a_key(app, key, tmp_path):
    app.config['APPLE_KEY_FILE'] = str(tmp_path / 'nowhere.p8')
    with pytest.raises(apple.AppleError):
        apple.signed()
    (tmp_path / 'junk.p8').write_text('not a key')
    app.config['APPLE_KEY_FILE'] = str(tmp_path / 'junk.p8')
    with pytest.raises(apple.AppleError):
        apple.signed()


# ── What is reported ────────────────────────────────────────

def test_a_sale_made_in_the_app_is_reported_once(app, user, key, served):
    token = _token(user)
    sale = _sale(user, token)
    _sale(user, None, channel=None)                         # bought on the website: none of Apple's business
    _db.session.commit()
    assert apple.run(NOW) == {'made': 1, 'orphans': 0, 'due': 1, 'sent': 1, 'refused': 0}
    [(url, body, headers)] = served.got
    assert url == apple.LIVE and headers['Authorization'].startswith('Bearer ')
    line = AppleLine.query.one()
    assert body == {
        'requestIdentifier': line.request_identifier, 'externalPurchaseId': '11111111-2222-3333-4444-555555555555',
        'status': 'LINE_ITEM',
        'lineItems': [{
            'lineItemId': line.line_item_id, 'creationDate': 1798113600000, 'eventType': 'BUY',
            'productType': 'ONE_TIME_BUY', 'productIdentifier': 'report.history_check', 'quantity': 1,
            'amountTaxInclusive': 19990, 'amountTaxExclusive': 19990, 'taxAmount': 0, 'netAmountTaxExclusive': 19990,
            'reportingCurrency': 'EUR', 'pricingCurrency': 'EUR', 'taxCountry': 'IRL'}]}
    assert line.purchase_id == sale.id and line.reported_at == NOW
    # The next night there is nothing more to say.
    assert apple.run(NOW)['due'] == 0 and len(served.got) == 1


def test_a_refund_follows_its_sale(app, user, key, served):
    token = _token(user)
    sale = _sale(user, token, amount=299, kind='valuation')
    _db.session.commit()
    apple.run(NOW)
    sale.status, sale.done_at = 'refunded', NOW + timedelta(hours=1)
    _db.session.commit()
    assert apple.run(NOW)['sent'] == 1
    refund = served.got[1][1]['lineItems'][0]
    bought = AppleLine.query.filter_by(kind='buy').one()
    assert refund['eventType'] == 'REFUND' and refund['referenceLineItemId'] == bought.line_item_id
    assert refund['amountTaxInclusive'] == 2990 and refund['netAmountTaxExclusive'] == 0
    assert 'productType' not in refund and 'quantity' not in refund


def test_a_sale_refunded_before_either_was_told_goes_in_two_reports(app, user, key, served):
    token = _token(user)
    _sale(user, token, amount=299, kind='valuation', status='refunded', done_at=NOW)
    _db.session.commit()
    assert apple.run(NOW)['sent'] == 2
    assert [r[1]['lineItems'][0]['eventType'] for r in served.got] == ['BUY', 'REFUND']


def test_a_memberships_payments_are_a_start_and_then_renewals(app, user, key, served):
    token = _token(user)
    for n, when in enumerate((NOW, NOW + timedelta(days=30), NOW + timedelta(days=61))):
        _db.session.add(MembershipPayment(garage_id=user.garage.id, stripe_charge_id=f'ch_{n}', amount_cents=399, tier='few',
                                          live=True, paid_at=when, channel='ios', apple_token_id=token.id,
                                          subscription_id='sub_1'))
    _db.session.add(MembershipPayment(garage_id=user.garage.id, stripe_charge_id='ch_web', amount_cents=399, tier='few',
                                      live=True, paid_at=NOW))             # started on the website
    _db.session.commit()
    told = apple.run(NOW + timedelta(days=62))
    assert told['made'] == 3 and told['sent'] == 2                          # the start, then both renewals together
    start = served.got[0][1]['lineItems']
    later = served.got[1][1]['lineItems']
    assert len(start) == 1 and start[0]['subscriptionEvent'] == 'SUBSCRIPTION_START'
    assert start[0]['subscriptionDaysOfPaidService'] == 0 and 'referenceLineItemId' not in start[0]
    assert start[0]['productType'] == 'SUBSCRIPTION' and start[0]['productIdentifier'] == 'plan.few.month'
    assert start[0]['subscriptionEndDate'] - start[0]['subscriptionStartDate'] == 30 * 86400 * 1000
    assert [(l['subscriptionEvent'], l['subscriptionDaysOfPaidService'], l['referenceLineItemId']) for l in later] == [
        ('RENEWAL', 30, start[0]['lineItemId']), ('RENEWAL', 60, start[0]['lineItemId'])]
    assert later[0]['amountTaxInclusive'] == 3990


def test_a_token_that_bought_nothing_is_reported_as_such_after_ten_days(app, user, key, served):
    _token(user)
    _db.session.commit()
    assert apple.run(NOW + timedelta(days=3))['due'] == 0
    assert apple.run(NOW + timedelta(days=11))['sent'] == 1
    body = served.got[0][1]
    assert body['status'] == 'NO_LINE_ITEM' and 'lineItems' not in body
    assert apple.run(NOW + timedelta(days=12))['due'] == 0                  # once


def test_test_payments_and_sandbox_tokens_keep_to_themselves(app, user, key, served):
    real = _token(user)
    sandbox = _token(user, 'SANDBOX-1')
    _sale(user, real, live=False)                       # an administrator's test card: not a sale
    _sale(user, sandbox, amount=299, live=False)        # a test build paying with a test card
    _db.session.commit()
    told = apple.run(NOW)
    assert told['made'] == 1 and told['sent'] == 1
    assert served.got[0][0] == apple.SANDBOX and served.got[0][1]['externalPurchaseId'] == 'SANDBOX-1'


def test_a_sale_the_app_sent_no_token_with_uses_the_buyers_newest(app, user, key, served):
    _sale(user, None)
    _db.session.commit()
    assert apple.run(NOW) == {'made': 0, 'orphans': 1, 'due': 0, 'sent': 0, 'refused': 0}
    _token(user)
    _db.session.commit()
    assert apple.run(NOW)['sent'] == 1


def test_what_apple_refuses_is_kept_and_sent_again_under_the_same_name(app, user, key, served):
    _sale(user, _token(user))
    _db.session.commit()
    served.status, served.text = 400, '{"errors": [{"errorCode": 4000015}]}'
    assert apple.run(NOW) == {'made': 1, 'orphans': 0, 'due': 1, 'sent': 0, 'refused': 1}
    line = AppleLine.query.one()
    assert line.reported_at is None and '4000015' in line.error
    served.status = 200
    assert apple.run(NOW)['sent'] == 1
    assert served.got[0][1]['requestIdentifier'] == served.got[1][1]['requestIdentifier']
    assert AppleLine.query.one().error is None


def test_nothing_is_sent_without_the_key_or_while_apple_is_down(app, user, served, key):
    _sale(user, _token(user))
    _db.session.commit()
    app.config['APPLE_KEY_ID'] = ''
    told = apple.run(NOW)
    assert told['sent'] == 0 and 'Apple key' in told['skipped'] and served.got == []
    app.config['APPLE_KEY_ID'] = 'KEY123'
    served.status = 503
    assert 'answered 503' in apple.run(NOW)['skipped']
    assert AppleLine.query.one().reported_at is None


# ── On the Finance page ─────────────────────────────────────

def test_apples_commission_comes_off_what_is_left(app, client, user):
    token = _token(user)
    _sale(user, token)                                  # €19.99 in the app
    _sale(user, None, amount=299, kind='valuation', channel=None)
    _db.session.commit()
    s = finance.summary(NOW)
    this = s['months'][0]
    assert this['in_app'] == 1999 and this['apple'] == 200
    assert this['left'] == this['income'] - this['spend'] - this['fees'] - 200
    page = client.get('/settings/finance').get_data(as_text=True)
    assert '>Apple<' in page
    page = client.get('/settings/selling').get_data(as_text=True)
    assert 'Sold In The App' in page and 'No Apple key' in page


def test_finance_says_nothing_of_the_app_until_there_is_something(app, client, user):
    page = client.get('/settings/finance').get_data(as_text=True)
    assert '>Apple<' not in page
    assert 'Sold In The App' not in client.get('/settings/selling').get_data(as_text=True)
