"""Things sold that aren't a report on a car in the garage.

A report (garagesystem/cars/reports.py) belongs to a car. These are asked
about a car that isn't in a garage at all: what a VIN says, or what a model
is worth when there is no registration to go by. Each is bought from its
own page, with or without an account, paid for like a report
(garagesystem/payments.py), fetched as soon as it is paid for, and refunded
if it can't be. The answer is kept on the purchase and read at its own
private address: that link is emailed to a buyer with no account, and
listed on the Account page of one who has.
"""
import json
import secrets
from dataclasses import dataclass
from datetime import datetime

from flask import current_app

from garagesystem import db, oneauto, payments
from garagesystem.cars import reports
from garagesystem.cars import vin as vins
from garagesystem.models import Purchase

VALUE_BY_ID, VALUE_BY_ID_CENTS = '/brego/ireland/valuationfromid/v2', 79
SEARCH = '/brego/ireland/search/v2'


@dataclass(frozen=True)
class Quick:
    key: str
    name: str
    price_cents: int
    cost_cents: int            # the most the provider charges the site for one
    endpoint: str              # its own page, where it is ordered


KINDS = {k.key: k for k in (
    Quick('vin_decode', 'VIN Decoder', 199, vins.DECODER_CENTS + vins.MAKERS_CENTS, 'quick.vin'),
    Quick('model_value', 'Valuation', 299, VALUE_BY_ID_CENTS, 'quick.value'),
)}


def open_to(user):
    """Whether this person can order one: an administrator on the site's
    credit, anyone else once reports are sold by card."""
    return reports.configured() and (bool(getattr(user, 'is_admin', False)) or payments.open_to(user))


def on_sale():
    """Whether a visitor with no account yet can be told it is for sale."""
    return reports.configured() and payments.state() == 'open'


def price_cents(kind, garage=None):
    """What a customer pays, with their tier's discount on reports."""
    from garagesystem import tiers
    off = tiers.of(garage).report_discount if garage is not None and tiers.enforced() else 0
    return int(kind.price_cents * (100 - off) / 100)


def begin(kind, ask, user, garage, amount_cents):
    """Record what is about to be paid for (nothing has been charged yet),
    or, at no charge, what an administrator is ordering on the site's credit."""
    purchase = Purchase(user_id=user.id if user is not None else None,
                        garage_id=garage.id if garage is not None else None, kind=kind.key,
                        amount_cents=amount_cents, live=not payments.test_mode(), agreed_at=datetime.utcnow(),
                        token=secrets.token_urlsafe(32), details=json.dumps({'ask': ask}))
    db.session.add(purchase)
    db.session.commit()
    return purchase


def details(purchase):
    try:
        found = json.loads(purchase.details or '{}')
    except ValueError:
        found = {}
    return found if isinstance(found, dict) else {}


def about(purchase):
    """A few words on what this purchase is of, for Stripe's page and the Account page."""
    ask = details(purchase).get('ask') or {}
    return str(ask.get('vin') or ask.get('desc') or '')[:120]


def _fetch(kind, ask):
    """Ask the provider. Returns (answer, cost in cents, why not)."""
    if kind.key == 'vin_decode':
        _, error, decoded = vins.decode(ask.get('vin'))
        maker, _ = vins.makers_record(ask.get('vin'))
        if not decoded and not maker:
            return None, 0, 'Nothing is on record for that VIN.' if error == 'nothing' else 'The VIN could not be looked up.'
        return ({'decoded': decoded, 'maker': maker},
                (vins.DECODER_CENTS if decoded else 0) + (vins.MAKERS_CENTS if maker else 0), None)
    if kind.key == 'model_value':
        result, error = oneauto.ask(VALUE_BY_ID, {'brego_derivative_id': ask.get('id'), 'current_kms': ask.get('km'),
                                                  'registration_date': ask.get('registered')})
        if not isinstance(result, dict) or not isinstance(result.get('retail_average_valuation'), (int, float)):
            return None, 0, 'There is no valuation for that version.' if error in (None, 'nothing') else 'The valuation could not be fetched.'
        return result, VALUE_BY_ID_CENTS, None
    return None, 0, 'Not something this site sells.'


def deliver(purchase, now=None, session=None):
    """Fetch what a taken purchase paid for and keep the answer on it, or
    give the money back. An administrator's own order has no money to give.
    session: Stripe's, which has the email of a buyer with no account."""
    now = now or datetime.utcnow()
    kind = KINDS.get(purchase.kind)
    if isinstance(session, dict):
        email = ((session.get('customer_details') or {}).get('email') or session.get('customer_email') or '').strip().lower()
        purchase.email = email[:120] or purchase.email
    found = details(purchase)
    try:
        answer, cost, error = _fetch(kind, found.get('ask') or {}) if kind else (None, 0, 'Not something this site sells.')
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f'purchase {purchase.id}: fetching it broke')
        purchase = db.session.get(Purchase, purchase.id)
        answer, cost, error = None, 0, 'Something went wrong on our side.'
    if answer is None:
        if purchase.amount_cents and purchase.stripe_payment_intent:
            return payments.refund(purchase, error)
        purchase.status, purchase.error, purchase.done_at = 'expired', str(error or '')[:300], now
        db.session.commit()
        return purchase
    purchase.details = json.dumps({**found, 'answer': answer, 'cost_cents': cost})
    purchase.status, purchase.done_at = 'delivered', now
    db.session.commit()
    if purchase.user_id is None:
        try:
            send_link(purchase)
        except Exception:
            current_app.logger.exception(f'purchase {purchase.id}: the link to read it was not sent')
    return purchase


def send_link(purchase):
    """Email a buyer with no account the way back to what they bought."""
    from flask import url_for
    from garagesystem.mail import send_email
    if not purchase.email or not purchase.token:
        return False
    name = current_app.config.get('APP_NAME', 'Too Many Cars')
    what = KINDS[purchase.kind].name
    link = url_for('quick.bought', token=purchase.token, _external=True)
    return send_email(purchase.email, f'{name}: your {what}', (
        f'Thanks for buying a {what} for {about(purchase)}.\n\n'
        f'Read it here:\n{link}\n\n'
        'Keep this email: the link is how you get back to it.\n'
    ), link=(f'Read your {what}', link))


def claim(purchase, user, garage_id):
    """Put a purchase made with no account into this person's, so it is on
    their Account page. Does nothing to one that already has an owner."""
    if purchase.user_id is None:
        purchase.user_id, purchase.garage_id = user.id, garage_id
        db.session.commit()
    return purchase


def answer(purchase):
    return details(purchase).get('answer') if purchase.status == 'delivered' else None


# ── What the pages show ─────────────────────────────────────

def vin_facts(purchase):
    """A decoded VIN as {'name', 'rows': [(label, value)], 'prefill'}: the
    decoder's naming of the car, then what the manufacturer recorded."""
    from garagesystem.cars.status import tidy_caps
    found = answer(purchase) or {}
    decoded, maker = found.get('decoded') or {}, found.get('maker') or {}

    def first(*values):
        return next((str(v).strip() for v in values if v not in (None, '')), '')

    make = tidy_caps(first(decoded.get('manufacturer_desc'), maker.get('manufacturer_desc')))
    model = tidy_caps(first(decoded.get('model_range_desc'), decoded.get('model_desc'), maker.get('oem_model_range_desc')))
    year = first(decoded.get('manufactured_year'), maker.get('manufactured_year'))
    power = ' / '.join(x for x in (f"{maker['power_bhp']} bhp" if maker.get('power_bhp') else '',
                                   f"{maker['power_kw']} kW" if maker.get('power_kw') else '') if x)
    rows = [
        ('Make', make), ('Model', model),
        ('Version', tidy_caps(first(decoded.get('derivative_desc'), maker.get('oem_derivative_desc')))),
        ('Body', tidy_caps(first(decoded.get('body_type_desc'), maker.get('oem_body_type_desc')))),
        ('Year built', year), ('Model year', first(maker.get('oem_model_year'))),
        ('Fuel', tidy_caps(first(decoded.get('fuel_type_desc'), maker.get('oem_fuel_type_desc')))),
        ('Gearbox', tidy_caps(first(decoded.get('transmission_desc'), maker.get('oem_transmission_type_desc')))),
        ('Engine', first(maker.get('oem_engine_desc'))), ('Power', power),
        ('Drive', first(maker.get('oem_drivetrain_desc'))), ('Paint', first(maker.get('oem_colour_desc'))),
        ('Interior', first(maker.get('oem_interior_trim_desc'))),
    ]
    ask = details(purchase).get('ask') or {}
    return {
        'name': ' '.join(x for x in (year, make, model) if x), 'rows': [(label, value) for label, value in rows if value],
        'maker': bool(maker),
        # What the add-a-car page starts from, should they want the car in their garage.
        'prefill': {'registration': '', 'by_vin': True, 'lookup_success': bool(make and model), 'lookup_data': '',
                    'make': first(decoded.get('manufacturer_desc'), maker.get('manufacturer_desc')),
                    'model': first(decoded.get('model_range_desc'), decoded.get('model_desc'), maker.get('oem_model_range_desc')),
                    'variant': first(decoded.get('derivative_desc'), maker.get('oem_derivative_desc')),
                    'fuel_type': first(decoded.get('fuel_type_desc'), maker.get('oem_fuel_type_desc')),
                    'transmission': first(decoded.get('transmission_desc'), maker.get('oem_transmission_type_desc')),
                    'year': int(year) if year.isdigit() else None, 'vin': ask.get('vin', ''),
                    'lookup_description': ' '.join(x for x in (make, model) if x)},
    }


def search(words, year=None):
    """The versions the valuer knows that match these words (free to ask):
    [(id, description)], best matches first."""
    params = {'vehicle_desc': ' '.join(str(words or '').split())[:80]}
    if year:
        params['first_registration_year'] = year
    result, _ = oneauto.ask(SEARCH, params)
    rows = result.get('search_results') if isinstance(result, dict) else None
    return [(str(r['brego_derivative_id']), str(r.get('brego_vehicle_description') or '').strip())
            for r in rows or [] if isinstance(r, dict) and r.get('brego_derivative_id')][:40]


def value_figures(purchase):
    """A model's valuation in the shape the report page shows one."""
    from types import SimpleNamespace
    return reports.valuation_figures(SimpleNamespace(result=answer(purchase) or {}))
