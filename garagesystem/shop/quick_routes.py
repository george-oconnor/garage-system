"""The pages for what is sold that isn't about a car in the garage
(garagesystem/quick.py): the VIN Decoder, and a valuation of a model when
there is no registration to go by."""
import re
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from garagesystem import limiter, payments, quick
from garagesystem.cars import vin as vins
from garagesystem.models import Purchase
from garagesystem.tenancy import current_garage, garage_id

quick_pages = Blueprint('quick', __name__)

MAX_KM = 1_500_000


def _order(kind, ask):
    """Take the order for this: to Stripe for a customer, there and then for
    an administrator on the site's credit (or with ?card=1, like a customer).
    Returns the redirect, or None with a message flashed."""
    garage = current_garage()
    by_card = payments.open_to(current_user) and (not current_user.is_admin or request.values.get('card') == '1')
    if by_card and request.form.get('agree') != '1':
        flash('Tick the box to have it delivered straight away.', 'warning')
        return None
    purchase = quick.begin(kind, ask, current_user, garage, quick.price_cents(kind, garage) if by_card else 0)
    there = url_for('quick.bought', token=purchase.token, _external=True)
    if not by_card:
        purchase.status = 'paid'
        quick.deliver(purchase)
        return redirect(there)
    try:
        return redirect(payments.checkout(purchase, kind, None, current_user, return_url=there,
                                          cancel_url=url_for(kind.endpoint, _external=True, card=1 if current_user.is_admin else None),
                                          about=quick.about(purchase)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'purchase {purchase.id}: {e}')
        flash("Card payment isn't working just now. Nothing was charged.", 'danger')
        return None


def _selling(kind):
    """What an order page needs to show its price and its button."""
    member = current_user.is_authenticated
    by_card = member and payments.open_to(current_user) and (not current_user.is_admin or request.values.get('card') == '1')
    # An administrator ordering on the site's credit is shown what it costs the site, as on a report's order page.
    return {'kind': kind, 'by_card': by_card, 'test_card': payments.test_mode() if member else False,
            'can_pay': member and payments.open_to(current_user),
            'price': (quick.price_cents(kind, current_garage() if member else None)
                      if by_card or not getattr(current_user, 'is_admin', False) else kind.cost_cents)}


# ── The VIN Decoder ─────────────────────────────────────────

VIN_FAQ = [
    ('What is a VIN?',
     'The Vehicle Identification Number: seventeen letters and digits that are unique to one car. It is stamped on the '
     "car, usually at the bottom of the windscreen and inside the driver's door, and printed on the logbook."),
    ('What does the decoder tell me?',
     'The make, model, version, body, fuel, gearbox and the year it was built. Where the manufacturer holds a record, '
     'also the engine, power, drive, model year, paint and interior trim it left the factory with.'),
    ('Does it work for imports?',
     'Yes. It goes by the VIN, not the plate, so it works for a car on a UK or other foreign plate, and for one that '
     'has no Irish registration yet.'),
    ("What if nothing is found?",
     'If there is no record for the VIN, the payment is refunded.'),
]


@quick_pages.route('/vin', methods=['GET', 'POST'])
@limiter.limit('20 per hour', methods=['POST'])
def vin():
    """The decoder's page: what it is, for anyone, and where it is ordered.
    Someone with no account types the VIN, makes one, and comes back to it."""
    kind = quick.KINDS['vin_decode']
    member = current_user.is_authenticated
    if not (quick.open_to(current_user) if member else quick.on_sale()):
        abort(404)
    number = vins.tidy(request.values.get('vin') or session.get('quick_vin') or '')
    problem = None
    if request.method == 'POST':
        if not vins.looks_like(number):
            problem = 'A VIN is 17 letters and digits, with no I, O or Q.'
        elif not member:
            session['quick_vin'] = number
            from garagesystem.users.utils import registration_open
            return redirect(url_for('users.register' if registration_open() else 'users.login', next=url_for('quick.vin')))
        else:
            session.pop('quick_vin', None)
            done = _order(kind, {'vin': number})
            if done is not None:
                return done
    from garagesystem.seo import base_url
    return render_template('quick/vin.html', title='VIN Decoder', vin=number[:17], problem=problem, faq=VIN_FAQ,
                           home_url=base_url() + url_for('main.index'),
                           faq_ld=[{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}}
                                   for q, a in VIN_FAQ], **_selling(kind))


# ── A valuation with no registration ────────────────────────

@quick_pages.route('/valuation/by-model', methods=['GET', 'POST'])
@login_required
@limiter.limit('60 per hour')
def value():
    """Value a model by name: find the version, give when it was first
    registered and its mileage, and pay. For a car seen in an advert with
    the plate hidden, or one not in the country yet."""
    kind = quick.KINDS['model_value']
    if not quick.open_to(current_user):
        abort(404)
    words = ' '.join((request.values.get('q') or '').split())[:80]
    year = request.values.get('year', '').strip()
    year = int(year) if re.fullmatch(r'(19[5-9]\d|20\d\d)', year) else None
    found = quick.search(words, year) if len(words) >= 3 else []
    if request.method == 'POST':
        chosen = next((row for row in found if row[0] == request.form.get('version')), None)
        km = _km(request.form.get('mileage'), request.form.get('unit'))
        registered = _month(request.form.get('registered'))
        if chosen is None:
            flash('Choose the version from the list.', 'warning')
        elif registered is None:
            flash('Say when it was first registered.', 'warning')
        elif km is None:
            flash('Enter the mileage, in numbers.', 'warning')
        else:
            done = _order(kind, {'id': chosen[0], 'desc': chosen[1], 'km': km, 'registered': registered.isoformat()})
            if done is not None:
                return done
    return render_template('quick/value.html', title='Valuation', q=words, year=year, found=found,
                           searched=len(words) >= 3, form=request.form, this_month=date.today().strftime('%Y-%m'),
                           **_selling(kind))


def _km(mileage, unit):
    try:
        reading = int(str(mileage).replace(',', '').replace(' ', ''))
    except (TypeError, ValueError):
        return None
    km = round(reading * 1.609344) if unit == 'miles' else reading
    return km if 0 < km <= MAX_KM else None


def _month(value):
    """'2019-03' (a month box) or a full date, as the first of that month."""
    found = re.fullmatch(r'(\d{4})-(\d{2})(?:-\d{2})?', str(value or '').strip())
    if not found:
        return None
    try:
        when = date(int(found.group(1)), int(found.group(2)), 1)
    except ValueError:
        return None
    return when if date(1950, 1, 1) <= when <= date.today() else None


# ── Reading one that was bought ─────────────────────────────

@quick_pages.route('/bought/<token>')
@login_required
@limiter.limit('120 per hour')
def bought(token):
    """Back from paying, and the link on the Account page."""
    purchase = Purchase.query.filter_by(token=token).first() if 20 <= len(token) <= 64 else None
    kind = quick.KINDS.get(purchase.kind) if purchase is not None else None
    mine = purchase is not None and (purchase.user_id == current_user.id or (purchase.garage_id and purchase.garage_id == garage_id()))
    if kind is None or not mine:
        abort(404)
    if purchase.status in ('created', 'paid') and purchase.stripe_session_id:
        paid_for = payments.read_session(purchase)
        if paid_for is not None:
            payments.settle(purchase, paid_for)
    if purchase.status == 'delivered':
        if kind.key == 'vin_decode':
            return render_template('quick/vin_result.html', title='VIN Decoder', purchase=purchase,
                                   vin=quick.about(purchase), facts=quick.vin_facts(purchase))
        ask = quick.details(purchase).get('ask') or {}
        return render_template('quick/value_result.html', title='Valuation', purchase=purchase, ask=ask,
                               value=quick.value_figures(purchase))
    if purchase.status == 'paid':
        return render_template('shop/waiting.html', title=kind.name, name=f'your {kind.name.lower()}', back=url_for(kind.endpoint))
    if purchase.status in ('refunded', 'refund_due'):
        gone = 'You have been refunded' if purchase.status == 'refunded' else 'You will be refunded'
        flash(f"{purchase.error or 'It could not be fetched.'} {gone} €{purchase.amount_cents / 100:.2f}.", 'refund')
    elif purchase.error:
        flash(purchase.error, 'warning')
    else:
        flash('No payment was taken.', 'info')
    return redirect(url_for(kind.endpoint))


@quick_pages.route('/bought/<token>/add', methods=['POST'])
@login_required
def add_decoded(token):
    """Start adding the car a VIN was decoded as: the add-a-car page opens
    filled in, with only the plate to type."""
    purchase = Purchase.query.filter_by(token=token, kind='vin_decode', status='delivered').first() if 20 <= len(token) <= 64 else None
    if purchase is None or purchase.user_id != current_user.id:
        abort(404)
    session['new_car_prefill'] = quick.vin_facts(purchase)['prefill']
    return redirect(url_for('cars.add_car_details'))
