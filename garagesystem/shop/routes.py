"""Where a card payment comes back to: the customer's browser after paying,
and Stripe's own calls. The work is in garagesystem/payments.py."""
import re

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from garagesystem import analytics, checks, csrf, db, inapp, limiter, memberships, payments, sharing, tiers, units
from garagesystem.cars import reports
from garagesystem.models import Car, Purchase
from garagesystem.main.routes import front_door
from garagesystem.tenancy import all_cars_query, current_garage, garage_id

shop = Blueprint('shop', __name__)


def euro(cents):
    return f'€{cents / 100:.2f}'


@shop.route('/purchases/<int:purchase_id>/return')
@login_required
def purchase_return(purchase_id):
    """Back from Stripe's payment page. Asks Stripe whether it was paid
    rather than believing the address, orders the report if so, and sends
    them on to it."""
    purchase = Purchase.query.filter_by(id=purchase_id, garage_id=garage_id()).first()
    if purchase is None:
        abort(404)
    ask_stripe(purchase)
    return _outcome(purchase)


def ask_stripe(purchase):
    """Bring a purchase up to date with what Stripe says of it."""
    if purchase.status in ('created', 'paid'):
        paid_for = payments.read_session(purchase)
        if paid_for is not None:
            payments.settle(purchase, paid_for)


def _told_refunded(purchase):
    """Say the money has gone back, if it has. purchase.error is the
    supplier's own wording, kept for the Admin page."""
    kind = reports.KINDS.get(purchase.kind)
    name = kind.name.lower() if kind else 'report'
    if purchase.status == 'refunded':
        flash(f"There was a problem fetching the {name} for your car. "
              f"You have been refunded {euro(purchase.amount_cents)}.", 'refund')
    elif purchase.status == 'refund_due':
        flash(f"There was a problem fetching the {name} for your car. "
              f"Your {euro(purchase.amount_cents)} will be refunded.", 'refund')
    if purchase.status in ('refunded', 'refund_due'):
        analytics.refunded(purchase)
        return True
    return False


def _outcome(purchase):
    """Where someone goes once Stripe has been asked about their purchase."""
    kind = reports.KINDS.get(purchase.kind)
    name = kind.name if kind else 'Your report'
    car = db.session.get(Car, purchase.car_id) if purchase.car_id else None
    back = (url_for('cars.view_car', car_id=car.id) if car
            else url_for('cars.cars_list') if purchase.registration else url_for('main.home'))
    if purchase.status in ('paid', 'delivered'):
        analytics.bought(purchase)
    if purchase.status == 'delivered' and car is not None and purchase.report_id:
        return redirect(url_for('cars.view_report', car_id=car.id, report_id=purchase.report_id))
    if purchase.status == 'paid':
        # Paid, and the report is being fetched (by Stripe's call, most likely).
        return render_template('shop/waiting.html', title=name, name=name, back=back)
    if not _told_refunded(purchase):
        flash('No payment was taken.', 'info')
        if car is not None and kind is not None:
            return redirect(url_for('cars.order_report', car_id=car.id, kind=kind.key))
        if purchase.registration and purchase.kind in checks.OWN:
            return redirect(url_for('shop.valuation', forecast=1 if purchase.kind == checks.FORECAST else None))
        if purchase.registration:
            return redirect(url_for('shop.check', registration=purchase.registration))
    return redirect(back)


# ── A History Check for a car you might buy (checks.py) ─────

PLATE = re.compile(r'[A-Z0-9]{3,12}')


def check_faq(price_cents):
    """The questions on the history check's public page. The page shows them
    and hands the same words to search engines."""
    price = euro(price_cents)
    return [
        ('What does a car history check cover?',
         'Outstanding finance, whether the car has been written off, its recorded mileage readings, how many owners '
         'it has had and of what kind, its NCT history and its motor tax history. The data comes from Cartell.'),
        ('What do I need to check a car?',
         'The registration, and the mileage shown in the advert. The check is for cars registered in Ireland.'),
        ('How much does it cost?',
         f'{price} for one history check, paid by card. There is no subscription. Looking a car up by its reg is free.'),
        ('Do I need an account?',
         'Not to look a car up or to pay. You create a free account to read the check, and it is kept there with the car.'),
        ("What if the check can't be done?",
         "You pay only once the car has been found. If its history check then can't be fetched, the payment is refunded."),
        ('How quickly do I get it?',
         "Straight away. The check is fetched as soon as you have paid and created your account."),
    ]


def _check_public():
    """What a visitor who hasn't looked a car up is shown: the page search
    engines list for the history check, with the plate box that starts one."""
    from garagesystem.cars.lookup import visitor_lookups_open
    from garagesystem.seo import base_url
    from garagesystem.users.utils import registration_open, turnstile_enabled
    price = checks.price_cents()
    faq = check_faq(price)
    plate_lookup = registration_open() and visitor_lookups_open()
    return render_template(
        'shop/check_public.html', title='Car History Check', price=price, faq=faq, plate_lookup=plate_lookup,
        home_url=base_url() + url_for('main.index'),
        faq_ld=[{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}} for q, a in faq],
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if plate_lookup and turnstile_enabled() else None)


def _pay_first(kind_key, reg, known, image, garage, no_mileage, cancel_url):
    """An order form for a car that is in no garage yet, sent in: off to
    Stripe to pay. Returns (the redirect, None), or (None, what is wrong)."""
    member = current_user.is_authenticated
    km = checks.to_km(request.form.get('mileage'), request.form.get('unit'))
    if km is None:
        return None, no_mileage
    annual = None
    if kind_key == checks.FORECAST:
        annual = checks.annual_km(request.form.get('annual'), request.form.get('unit'))
        if annual is None:
            return None, 'Enter how far the car is driven in a year, in numbers.'
    if request.form.get('agree') != '1':
        return None, 'Tick the box to have it delivered straight away.'
    try:
        if image is None:
            from garagesystem.cars import photos
            image = photos.first_picture(known[0].get('make'), photos.sized(known[0].get('model'), known[0].get('variant')),
                                         known[0].get('year') or None, known[0].get('colour'), body=photos.body_in(known[1]), same_age=True)
        purchase = checks.begin(reg, km, known[0], known[1], image, current_user if member else None, garage, kind_key, annual)
        return redirect(payments.checkout(
            purchase, reports.KINDS[kind_key], None, current_user if member else None,
            return_url=checks.collect_url(purchase, _external=True), cancel_url=cancel_url), code=303), None
    except payments.PaymentError as e:
        current_app.logger.error(f'{kind_key} for a car in no garage: {e}')
        return None, "Card payment isn't working just now. Nothing was charged."


@shop.route('/check', methods=['GET', 'POST'])
@limiter.limit('20 per hour', methods=['POST'])
def check():
    """Order one. Someone with no account comes from a plate box's lookup
    (the front page's, or this page's own), which this browser's session
    remembers; until then they are shown the public page about the check.
    Someone logged in gives the registration here."""
    from garagesystem.cars import lookup
    if not checks.open_to(current_user):
        abort(404)
    member = current_user.is_authenticated
    image = None
    if member:
        reg = lookup.normalise_registration(request.values.get('registration'))
        if not reg:
            return render_template('shop/check.html', title='History Check', car=None, price=checks.price_cents(current_garage()))
        if not PLATE.fullmatch(reg):
            flash('Enter the registration, like 12-D-12345.', 'warning')
            return redirect(url_for('shop.check'))
        mine = next((c for c in all_cars_query() if lookup.normalise_registration(c.registration) == reg), None)
        if mine is not None:
            # Already here: its own page sells the check, at its own mileage.
            return redirect(url_for('cars.order_report', car_id=mine.id, kind=checks.KIND))
        found = lookup.lookup_vehicle(reg, current_user, garage_id())
        if not found.data:
            flash(found.error or lookup.NOT_FOUND_MESSAGE.split('.')[0] + '.', 'warning')
            return redirect(url_for('shop.check'))
    else:
        looked_up = lookup.waiting_car(session)
        if not looked_up:
            return _check_public() if request.method == 'GET' else redirect(url_for('shop.check'))
        reg, image = lookup.normalise_registration(looked_up['registration']), looked_up.get('image')
    known = lookup.known(reg)
    car = lookup.visitor_teaser(reg)
    if not known or not car['found']:
        flash("We couldn't look that car up, so it can't be checked just now.", 'warning')
        return redirect(url_for('shop.check') if member else url_for('main.your_car'))
    garage = current_garage() if member else None
    back = url_for('cars.cars_list') if member else url_for('main.your_car')

    problem = None
    if request.method == 'POST':
        paying, problem = _pay_first(
            checks.KIND, reg, known, image, garage, "Enter the mileage from the advert, in numbers.",
            cancel_url=url_for('shop.check', registration=reg if member else None, _external=True))
        if paying is not None:
            return paying
    item = analytics.report_item(checks.kind(), checks.price_cents(garage))
    analytics.viewed(item)
    return render_template('shop/check.html', title='History Check', car=car, kind=checks.kind(), back=back, problem=problem,
                           price=checks.price_cents(garage), test_card=payments.test_mode(),
                           checkout_event=analytics.checkout_event(item),
                           mileage=request.form.get('mileage', ''), unit=request.form.get('unit', units.word()))


@shop.route('/collect/<token>', endpoint='collect')
@shop.route('/check/<token>')
@limiter.limit('120 per hour')
def check_result(token):
    """Back from paying, and the link in the email. With an account the
    report is collected and opened; without one, this is where to make one.
    A History Check's links say /check/, a Valuation's /collect/."""
    purchase = Purchase.query.filter_by(token=token).first() if 20 <= len(token) <= 64 else None
    if purchase is None:
        abort(404)
    kind = reports.KINDS.get(purchase.kind) or checks.kind()
    ask_stripe(purchase)

    if current_user.is_authenticated:
        if purchase.status == 'held':
            checks.claim(purchase, current_user)
        session.pop(checks.SESSION_KEY, None)
        never_paid = purchase.status in ('created', 'expired') and purchase.user_id in (None, current_user.id)
        if not never_paid and purchase.garage_id != garage_id():
            abort(404)
        return _outcome(purchase)

    if purchase.status == 'held':
        from garagesystem.cars.lookup import visitor_teaser
        from garagesystem.users.forms import LoginForm, RegisterForm
        from garagesystem.users.utils import registration_open, turnstile_enabled
        session[checks.SESSION_KEY] = purchase.token
        session.pop('visitor_car', None)        # it is being looked at, not added to a garage
        analytics.bought(purchase)              # paid for, though not yet theirs to read
        return render_template(
            'shop/collect.html', title=kind.name, kind=kind, here=checks.collect_url,
            purchase=purchase, car=visitor_teaser(purchase.registration),
            form=RegisterForm(email=purchase.email), login_form=LoginForm(email=purchase.email),
            logging_in=request.args.get('login') == '1' or not registration_open(), can_join=registration_open(),
            turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if turnstile_enabled() else None)
    if _told_refunded(purchase):
        return redirect(front_door())
    if purchase.status in ('created', 'expired'):
        flash('No payment was taken.', 'info')
        return redirect(url_for('shop.valuation' if purchase.kind in checks.OWN else 'shop.check'))
    # Collected already: it is in somebody's account.
    return redirect(url_for('users.login', next=checks.collect_url(purchase)))


# ── The valuation's public page ─────────────────────────────

def valuation_faq(price_cents, forecast_cents):
    """The questions on the valuation's public page. The page shows them and
    hands the same words to search engines."""
    return [
        ('How is the car valued?',
         "From Brego's market data for the Irish used car market, for your car's version at the mileage you give. "
         'It is a guide to what the car is worth, not an offer to buy it.'),
        ('What figures do I get?',
         'What the car would cost to buy from a dealer and what it is worth as a trade-in, each as a low, a typical '
         'and a high figure.'),
        ('How much does a valuation cost?',
         f'{euro(price_cents)} for one valuation, or {euro(forecast_cents)} with a forecast of its value in a year, '
         'paid by card. There is no subscription, and looking a car up by its reg is free.'),
        ('What do I need?',
         "The registration and the car's current mileage. The valuation is for cars registered in Ireland."),
        ('Do I need an account?',
         'Not to look the car up or to pay. You create a free account to read the valuation, and the car is kept '
         'there with it. The account is free, and so is keeping one car in it.'),
        ("What if the car can't be valued?",
         "If the valuation can't be fetched after you have paid, the payment is refunded."),
    ]


def valuation_open():
    """Whether a visitor can be offered a valuation: reports are sold, and to people who aren't administrators."""
    return checks.open_to(None)


@shop.route('/valuation', methods=['GET', 'POST'])
@limiter.limit('20 per hour', methods=['POST'])
def valuation():
    """The public page about valuations, and where a visitor buys one. Like
    the History Check: once this browser has looked a car up (the page's own
    plate box), the address shows that car's order form, paid for before
    there is an account (checks.py). ?forecast=1 is the same form for the
    valuation with its forecast, which also asks how far the car is driven
    in a year. ?other=1 is the way back to the page itself, to value a
    different car. Someone logged in orders from a car's
    own page, so they are only ever shown the page."""
    from garagesystem.cars import lookup
    if not valuation_open():
        abort(404)
    looked_up = None if current_user.is_authenticated or request.args.get('other') else lookup.waiting_car(session)
    if not looked_up:
        return _valuation_public() if request.method == 'GET' else redirect(url_for('shop.valuation'))
    reg, image = lookup.normalise_registration(looked_up['registration']), looked_up.get('image')
    known = lookup.known(reg)
    car = lookup.visitor_teaser(reg)
    if not known or not car['found']:
        flash("We couldn't look that car up, so it can't be valued just now.", 'warning')
        return redirect(url_for('main.your_car'))
    forecast = request.args.get('forecast') == '1'
    key = checks.FORECAST if forecast else checks.VALUATION
    kind, price = reports.KINDS[key], checks.price_cents(None, key)
    problem = None
    if request.method == 'POST':
        paying, problem = _pay_first(key, reg, known, image, None, "Enter the car's mileage, in numbers.",
                                     cancel_url=url_for('shop.valuation', forecast=1 if forecast else None, _external=True))
        if paying is not None:
            return paying
    item = analytics.report_item(kind, price)
    analytics.viewed(item)
    # The two valuations are one form: a pair of links switches between them.
    choices = [(reports.KINDS[k].name, checks.price_cents(None, k), url_for('shop.valuation', forecast=1 if k == checks.FORECAST else None), k == key)
               for k in checks.OWN]
    return render_template('shop/check.html', title=kind.name, heading=kind.name, label='Your Car', choices=choices,
                           mileage_label="The car's mileage today", other=url_for('shop.valuation', other=1),
                           car=car, kind=kind, back=url_for('main.your_car'), problem=problem, wants_annual=forecast,
                           price=price, test_card=payments.test_mode(), checkout_event=analytics.checkout_event(item),
                           mileage=request.form.get('mileage', ''), unit=request.form.get('unit', units.word()),
                           annual=request.form.get('annual', ''))


def _valuation_public():
    from garagesystem.cars.lookup import visitor_lookups_open
    from garagesystem.seo import base_url
    from garagesystem.users.utils import registration_open, turnstile_enabled
    price = reports.customer_price(reports.KINDS['valuation'])
    forecast = reports.customer_price(reports.KINDS['forecast'])
    faq = valuation_faq(price, forecast)
    plate_lookup = not current_user.is_authenticated and registration_open() and visitor_lookups_open()
    return render_template(
        'shop/valuation_public.html', title='Car Valuation', price=price, forecast_price=forecast, faq=faq,
        after='forecast' if request.args.get('forecast') == '1' else 'valuation',
        plate_lookup=plate_lookup, home_url=base_url() + url_for('main.index'),
        check_price=checks.price_cents() if checks.open_to(current_user) else None,
        faq_ld=[{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}} for q, a in faq],
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if plate_lookup and turnstile_enabled() else None)


# ── Everything sold, on one page ────────────────────────────

def direct_services():
    """The reports that can be bought for a car by its reg alone, before
    there is an account, as the cards that offer them: the front page and
    the services page both show these. Empty while reports aren't sold.
    Someone logged in values a car from its own page, so their valuation
    buttons lead to their cars."""
    if not valuation_open():
        return []
    member = current_user.is_authenticated
    cars = url_for('cars.cars_list')

    def card(key, icon, title, text, url, button):
        kind = reports.KINDS[key]
        return {'kind': kind, 'icon': icon, 'title': title, 'text': text, 'price': checks.price_cents(None, key),
                'url': cars if member and key in checks.OWN else url, 'button': 'Choose a car' if member and key in checks.OWN else button}
    return [
        card(checks.KIND, 'shield-check', 'Car history check',
             'For a car you might buy. Outstanding finance, write-offs, mileage readings, owners, NCT and tax history, '
             'from Cartell.', url_for('shop.check'), 'Check a car'),
        card(checks.VALUATION, 'cash-coin', 'Car valuation',
             'What your car is worth today at its mileage, to buy from a dealer and as a trade-in, from Brego market '
             'data.', url_for('shop.valuation'), 'Value a car'),
        card(checks.FORECAST, 'graph-up-arrow', 'Valuation with forecast',
             "Today's value, and what the car is expected to be worth in a year at the distance you drive.",
             url_for('shop.valuation', forecast=1), 'Value and forecast'),
    ]


def garage_services():
    """The reports that need the car in a garage first: they are asked for
    by its VIN, from the car's own page."""
    if not valuation_open():
        return []
    icons = {'schedule': 'wrench-adjustable', 'dealer_history': 'journal-check', 'build_sheet': 'card-list'}
    return [{'kind': reports.KINDS[key], 'icon': icon, 'title': reports.KINDS[key].name, 'text': reports.KINDS[key].blurb,
             'price': reports.customer_price(reports.KINDS[key])}
            for key, icon in icons.items() if reports.customer_price(reports.KINDS[key])]


def account_services():
    """What is sold about a car that isn't in a garage and has no Irish
    plate to go by (quick.py): bought from its own page, account or not."""
    from garagesystem import quick
    member = current_user.is_authenticated
    if not (quick.open_to(current_user) if member else quick.on_sale()):
        return []
    garage = current_garage() if member else None

    def card(key, icon, title, text, button):
        kind = quick.KINDS[key]
        return {'kind': kind, 'icon': icon, 'title': title, 'text': text, 'price': quick.price_cents(kind, garage),
                'url': url_for(kind.endpoint), 'button': button}
    return [
        card('vin_decode', 'upc-scan', 'VIN decoder',
             'The make, model, version, engine, paint and trim behind a 17-character VIN. Works for imports and cars '
             'with no Irish plate.', 'Decode a VIN'),
        card('model_value', 'search', 'Valuation by make and model',
             'What a car is worth when there is no registration to go by: choose its version, and give when it was '
             'first registered and its mileage.', 'Value by model'),
    ]


def front_page_services():
    """The front page's cards: everything bought with no account, and one
    last card for the reports that need the car in a garage, which leads to
    the services page. Empty while reports aren't sold."""
    direct = direct_services()
    if not direct:
        return []
    cards = direct + account_services()
    more = garage_services()
    if more:
        cheapest = min(s['price'] for s in more)
        cards.append({'icon': 'car-front', 'title': 'For a car in your garage', 'price': None,
                      'text': 'Main dealer service history and factory build sheet, '
                              f'from {euro(cheapest)} each. A garage with one car is free.',
                      'url': url_for('shop.services'), 'button': 'All services'})
    return cards


@shop.route('/services')
def services():
    """Everything sold, on one page: the reports bought by reg with no
    account, each leading to its own page, the two bought with an account
    for a car with no plate to go by, and the ones for a car already in a
    garage. A visitor can look a car up here first; the cards then lead
    straight to that car's order forms. ?other=1 brings the plate box back."""
    from garagesystem.cars import lookup
    from garagesystem.cars.lookup import visitor_lookups_open
    from garagesystem.seo import base_url
    from garagesystem.users.utils import registration_open, turnstile_enabled
    direct = direct_services()
    if not direct:
        abort(404)
    member = current_user.is_authenticated
    car = None
    if not member and not request.args.get('other'):
        looked_up = lookup.waiting_car(session)
        found = lookup.visitor_teaser(lookup.normalise_registration(looked_up['registration'])) if looked_up else None
        car = found if found and found['found'] else None
    plate_lookup = not member and car is None and registration_open() and visitor_lookups_open()
    analytics.viewed_list([analytics.report_item(s['kind'], s['price']) for s in direct], 'Services')
    return render_template(
        'shop/services.html', title='Services', services=direct, more=garage_services(), car=car,
        with_account=account_services(),
        offers_ld=[{'@type': 'Offer', 'price': '%.2f' % (s['price'] / 100), 'priceCurrency': 'EUR',
                    'itemOffered': {'@type': 'Service', 'name': s['title'], 'description': s['text']}}
                   for s in direct + account_services() + garage_services()],
        plate_lookup=plate_lookup, can_join=registration_open(), home_url=base_url() + url_for('main.index'),
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if plate_lookup and turnstile_enabled() else None)


@shop.route('/reports')
@login_required
def garage_reports():
    """The garage's reports in one place, as the app's Reports tab has them: a
    check on any car by its plate, every report the cars hold, and what can be
    got for each car, from the car's own page."""
    cars = sorted(current_garage().cars, key=lambda c: (c.watching, c.id))
    offered = [(car, len(reports.on_offer(current_user, car))) for car in cars]
    return render_template(
        'shop/reports.html', title='Reports', kept=[(car, r, kind, reports.headline(r)) for car, r, kind in reports.kept_by(cars)],
        available=[(car, count) for car, count in offered if count], can_check=checks.open_to(current_user))


# ── Memberships ─────────────────────────────────────────────

@shop.route('/membership/start', methods=['POST'])
@login_required
@limiter.limit('20 per hour')
def membership_start():
    """A button on the pricing page: off to Stripe to pay for a tier. A
    garage that already has a membership goes to Stripe's manage pages
    instead, where a change of plan is charged or credited for the difference."""
    tier = tiers.TIERS.get(request.form.get('tier'))
    interval = request.form.get('interval')
    if not memberships.open_to(current_user) or tier is None or not tier.month_cents or interval not in memberships.INTERVALS:
        abort(404)
    garage = current_garage()
    if not sharing.owns(current_user, garage):
        flash("Only the garage's owner can change its membership.", 'warning')
        return redirect(url_for('users.account'))
    try:
        if memberships.has_membership(garage):
            return redirect(memberships.portal(garage, url_for('shop.membership_back', _external=True)), code=303)
        # Joining starts the membership at once, and what it fetches can't be handed back: the person
        # has to ask for that, knowing it ends their right to cancel for a refund (Terms, Memberships).
        if request.form.get('agree') != '1':
            flash('Tick the box to join.', 'warning')
            return redirect(url_for('main.pricing'))
        return redirect(memberships.start(
            garage, current_user, tier, interval,
            return_url=url_for('shop.membership_return', _external=True),
            cancel_url=url_for('main.pricing', _external=True)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'membership for garage {garage.id}: {e}')
        flash("Card payment isn't working just now. Nothing was charged.", 'danger')
        return redirect(url_for('main.pricing'))


@shop.route('/membership/return')
@login_required
def membership_return():
    """Back from paying. Asks Stripe what the payment page made rather than
    believing the address."""
    garage = current_garage()
    try:
        joined = memberships.finish(garage, request.args.get('session_id', ''))
    except payments.PaymentError as e:
        current_app.logger.warning(f'membership return for garage {garage.id}: {e}')
        joined = memberships.has_membership(garage)
    if joined:
        analytics.joined(garage)
        flash(f"You're on {tiers.of(garage).name}.", 'success')
    else:
        flash('No payment was taken.', 'info')
    return redirect(url_for('users.account') if joined else url_for('main.pricing'))


@shop.route('/membership/manage', methods=['POST'])
@login_required
@limiter.limit('30 per hour')
def membership_manage():
    """Stripe's own pages: change plan, change card, invoices, cancel."""
    garage = current_garage()
    if not memberships.has_membership(garage) or not sharing.owns(current_user, garage):
        abort(404)
    try:
        return redirect(memberships.portal(garage, url_for('shop.membership_back', _external=True)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'membership portal for garage {garage.id}: {e}')
        flash("That isn't working just now. Try again in a minute.", 'danger')
        return redirect(url_for('users.account'))


def _stripe_page(find):
    """Open one of Stripe's pages about this garage's membership: the app
    opens these in its browser, so they are plain links. Nothing changes
    until the person does something there."""
    garage = current_garage()
    if not memberships.has_membership(garage) or not sharing.owns(current_user, garage):
        abort(404)
    try:
        return redirect(find(garage, url_for('shop.membership_back', _external=True)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'membership page for garage {garage.id}: {e}')
        flash("That isn't working just now. Try again in a minute.", 'danger')
        return redirect(url_for('users.account'))


@shop.route('/membership/card')
@login_required
@limiter.limit('30 per hour')
def membership_card():
    """Put another card on the membership."""
    return _stripe_page(memberships.card_page)


@shop.route('/membership/switch/<tier>/<interval>')
@login_required
@limiter.limit('30 per hour')
def membership_switch(tier, interval):
    """Agree to one change of plan on Stripe's page, where the bank can ask
    for its own approval. The app sends people here when it can't take the payment."""
    chosen = tiers.TIERS.get(tier)
    if chosen is None or not chosen.month_cents or interval not in memberships.INTERVALS:
        abort(404)
    return _stripe_page(lambda garage, back: memberships.switch_page(garage, chosen, interval, back))


@shop.route('/membership/back')
@login_required
def membership_back():
    """Back from Stripe's manage pages: pick up whatever they changed."""
    garage = current_garage()
    before, plan = analytics.membership_standing(garage), memberships.standing(garage)
    try:
        memberships.sync(garage)
        if inapp.in_app():
            memberships.moved_in_app(garage, plan, inapp.token_id())
    except payments.PaymentError as e:
        current_app.logger.warning(f'membership sync for garage {garage.id}: {e}')
    analytics.membership_moved(before, garage)
    return redirect(url_for('users.account'))


@shop.route('/stripe/webhook', methods=['POST'])
@limiter.exempt
def stripe_webhook():
    """Stripe telling the site about a payment. Only calls signed with the
    webhook's secret are listened to."""
    event = payments.verify_event(request.get_data(), request.headers.get('Stripe-Signature', ''))
    if event is None:
        abort(400)
    payments.handle_event(event)
    return '', 204


csrf.exempt(stripe_webhook)     # Stripe has no session; its signature is the check
