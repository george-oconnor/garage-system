"""The pages for what is sold that isn't about a car in the garage
(garagesystem/quick.py): the VIN Decoder, and a valuation of a model when
there is no registration to go by."""
import re
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user

from garagesystem import limiter, payments, quick
from garagesystem.cars import vin as vins
from garagesystem.models import Purchase
from garagesystem.tenancy import current_garage, garage_id

quick_pages = Blueprint('quick', __name__)

MAX_KM = 1_500_000


def _open():
    """Whether whoever is looking can order: anyone while reports are sold by
    card, and an administrator on the site's credit before that."""
    return quick.open_to(current_user) if current_user.is_authenticated else quick.on_sale()


def _by_card():
    """A customer pays by card, account or not. An administrator orders on
    the site's credit, or with ?card=1 pays like a customer."""
    if not current_user.is_authenticated:
        return True
    return payments.open_to(current_user) and (not current_user.is_admin or request.values.get('card') == '1')


def _order(kind, ask, **back):
    """Take the order for this: to Stripe for a customer, there and then for
    an administrator on the site's credit. Returns the redirect, or None
    with a message flashed. back: what the order page needs to open as it was."""
    member = current_user.is_authenticated
    user, garage = (current_user, current_garage()) if member else (None, None)
    by_card = _by_card()
    if by_card and request.form.get('agree') != '1':
        flash('Tick the box to have it delivered straight away.', 'warning')
        return None
    purchase = quick.begin(kind, ask, user, garage, quick.price_cents(kind, garage) if by_card else 0)
    there = url_for('quick.bought', token=purchase.token, _external=True)
    if not by_card:
        purchase.status = 'paid'
        quick.deliver(purchase)
        return redirect(there)
    if member and current_user.is_admin:
        back['card'] = 1
    try:
        return redirect(payments.checkout(purchase, kind, None, user, return_url=there,
                                          cancel_url=url_for(kind.endpoint, _external=True, **back),
                                          about=quick.about(purchase)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'purchase {purchase.id}: {e}')
        flash("Card payment isn't working just now. Nothing was charged.", 'danger')
        return None


def _selling(kind):
    """What an order page needs to show its price and its button."""
    member = current_user.is_authenticated
    by_card = _by_card()
    # An administrator ordering on the site's credit is shown what it costs the site, as on a report's order page.
    return {'kind': kind, 'by_card': by_card, 'test_card': payments.test_mode() if member else False,
            'can_pay': member and payments.open_to(current_user),
            'price': quick.price_cents(kind, current_garage() if member else None) if by_card else kind.cost_cents}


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
    A visitor types the VIN, then pays for it there. No account is needed."""
    kind = quick.KINDS['vin_decode']
    if not _open():
        abort(404)
    typed = request.values.get('vin') or ''
    number = vins.tidy(typed)
    problem = None
    if typed and not vins.looks_like(number):
        problem = 'A VIN is 17 letters and digits, with no I, O or Q.'
    elif request.method == 'POST' and typed:
        done = _order(kind, {'vin': number}, vin=number)
        if done is not None:
            return done
    from garagesystem.seo import base_url
    return render_template('quick/vin.html', title='VIN Decoder', vin=number[:17], problem=problem, faq=VIN_FAQ,
                           ordering=current_user.is_authenticated or bool(typed and not problem),
                           home_url=base_url() + url_for('main.index'),
                           faq_ld=[{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}}
                                   for q, a in VIN_FAQ], **_selling(kind))


# ── A valuation with no registration ────────────────────────

@quick_pages.route('/valuation/by-model', methods=['GET', 'POST'])
@limiter.limit('60 per hour')
def value():
    """Value a model by name: find the version, give when it was first
    registered and its mileage, and pay. For a car seen in an advert with
    the plate hidden, or one not in the country yet."""
    kind = quick.KINDS['model_value']
    if not _open():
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
            done = _order(kind, {'id': chosen[0], 'desc': chosen[1], 'km': km, 'registered': registered.isoformat()},
                          q=words, year=year)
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

def _found(token, **where):
    """The purchase at this private address, if whoever asks may read it:
    anyone holding the link to one bought with no account, and only its
    owner (or their garage) once it is in an account."""
    purchase = Purchase.query.filter_by(token=token, **where).first() if 20 <= len(token) <= 64 else None
    if purchase is None or purchase.kind not in quick.KINDS:
        abort(404)
    if purchase.user_id is not None:
        if not current_user.is_authenticated:
            return None
        if purchase.user_id != current_user.id and not (purchase.garage_id and purchase.garage_id == garage_id()):
            abort(404)
    return purchase


@quick_pages.route('/bought/<token>')
@limiter.limit('120 per hour')
def bought(token):
    """Back from paying, the link in the email, and the one on the Account page."""
    purchase = _found(token)
    if purchase is None:
        return redirect(url_for('users.login', next=request.path))
    kind = quick.KINDS[purchase.kind]
    if session.get('quick_bought') == token and current_user.is_authenticated:
        session.pop('quick_bought')                      # they made an account to keep it
        quick.claim(purchase, current_user, garage_id())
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
        return render_template('shop/waiting.html', title=kind.name, name=f'your {kind.name.lower()}', back=url_for(kind.endpoint),
                               back_label='Back')
    if purchase.status in ('refunded', 'refund_due'):
        gone = 'You have been refunded' if purchase.status == 'refunded' else 'You will be refunded'
        flash(f"{purchase.error or 'It could not be fetched.'} {gone} €{purchase.amount_cents / 100:.2f}.", 'refund')
    elif purchase.error:
        flash(purchase.error, 'warning')
    else:
        flash('No payment was taken.', 'info')
    return redirect(url_for(kind.endpoint))


@quick_pages.route('/bought/<token>/add', methods=['POST'])
def add_decoded(token):
    """Start adding the car a VIN was decoded as: the add-a-car page opens
    filled in, with only the plate to type. Someone with no account makes
    one first and comes back to what they bought."""
    purchase = _found(token, kind='vin_decode', status='delivered')
    if purchase is None or not current_user.is_authenticated:
        session['quick_bought'] = token
        from garagesystem.users.utils import registration_open
        return redirect(url_for('users.register' if registration_open() else 'users.login',
                                next=url_for('quick.bought', token=token)))
    quick.claim(purchase, current_user, garage_id())
    session['new_car_prefill'] = quick.vin_facts(purchase)['prefill']
    return redirect(url_for('cars.add_car_details'))
