import re
from datetime import date
from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, abort, session
from flask_login import login_required, current_user
from garagesystem import limiter, payments as _payments
from garagesystem.models import Car, ServiceEvent, Task
from garagesystem.tenancy import cars_query, open_events_query, stock_query, tasks_query

main = Blueprint('main', __name__)


def front_door():
    """Where "back to the start" leads: the dashboard for someone logged in,
    the public front page for anyone else."""
    return url_for('main.home' if current_user.is_authenticated else 'main.index')


@main.route('/')
def index():
    """The public front page, the same address for everyone. The dashboard
    has its own (/dashboard); someone logged in finds a button to it here in
    place of the sign-up ones."""
    from garagesystem.cars.lookup import visitor_lookups_open
    from garagesystem.users.utils import registration_open, turnstile_enabled
    from garagesystem.shop.routes import front_page_services
    is_open = registration_open()
    return render_template(
        'landing.html', registration_open=is_open, plate_lookup=is_open and visitor_lookups_open(),
        services=front_page_services(),
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if turnstile_enabled() else None)


@main.route('/lookup', methods=['POST'])
@limiter.limit('30 per hour; 100 per day')
def visitor_lookup():
    """A plate box (the front page's, or the history check page's): look the
    car up for someone with no account yet, then show it beside the sign-up
    form (your_car below), or on the check's order page if they came for that."""
    after = request.form.get('after')
    for_check = after == 'check'
    forecast = 1 if after == 'forecast' else None
    back = url_for({'check': 'shop.check', 'valuation': 'shop.valuation', 'forecast': 'shop.valuation',
                    'services': 'shop.services'}.get(after, 'main.index'), forecast=forecast)
    # Someone who came for a valuation is taken to it once the car is in their garage (users.routes.car_stop).
    session.pop('visitor_wants', None)
    if after in ('valuation', 'forecast'):
        session['visitor_wants'] = after
    if current_user.is_authenticated:
        return redirect(url_for('shop.check') if for_check else url_for('cars.add_car_step1'))
    from garagesystem.cars.lookup import lookup_for_visitor, normalise_registration, visitor_lookups_open
    from garagesystem.cars import photos
    from garagesystem.users.utils import client_ip, registration_open, turnstile_passed
    if not (registration_open() and visitor_lookups_open()):
        return redirect(url_for('main.index'))
    reg = normalise_registration(request.form.get('registration'))
    if not re.fullmatch(r'[A-Z0-9]{3,12}', reg):
        flash('Enter the registration, like 12-D-12345.' if for_check else 'Enter your registration, like 12-D-12345.', 'warning')
        return redirect(back)
    if not turnstile_passed():
        flash("We couldn't confirm you're not a robot. Please try again.", 'danger')
        return redirect(back)
    looked_up = lookup_for_visitor(reg, client_ip())
    data = looked_up.data
    image = None
    if data and data.get('make') and data.get('model'):
        # A picture is a nicety: first_picture never loses the lookup over one.
        image = photos.first_picture(data['make'], photos.sized(data['model'], data.get('variant')), data.get('year') or None, data.get('colour'),
                                     body=photos.body_in(looked_up.raw), same_age=True)
    from datetime import datetime
    session['visitor_car'] = {'registration': reg, 'image': image, 'at': datetime.utcnow().isoformat()}
    if for_check and data:
        from garagesystem import checks
        if checks.open_to(current_user):
            return redirect(url_for('shop.check'))
    if after in ('valuation', 'forecast', 'services') and data:
        from garagesystem.shop.routes import valuation_open
        if valuation_open():
            if after == 'services':
                return redirect(url_for('shop.services'))       # to choose what to buy for it
            return redirect(url_for('shop.valuation', forecast=forecast))      # its order form, now that there is a car
    return redirect(url_for('main.your_car'))


@main.route('/your-car')
def your_car():
    """What the front-page lookup found, with the rest held back until the
    visitor has an account. Signing up from here puts the car in their garage."""
    if current_user.is_authenticated:
        return redirect(url_for('main.home'))
    from garagesystem.users.utils import registration_open
    if not session.get('visitor_car') or not registration_open():
        return redirect(url_for('main.index'))
    return your_car_page()


@main.route('/your-car/wrong-photo', methods=['POST'])
@limiter.limit('10 per hour')
def your_car_wrong_photo():
    """The visitor says the stock photo beside their car is the wrong car:
    noted for an administrator, and they are shown a free picture instead."""
    from garagesystem.cars import photos
    from garagesystem.cars.lookup import known
    looked_up = session.get('visitor_car')
    if looked_up and photos.report(looked_up.get('image'), session.setdefault('reporter', photos.visitor())):
        data = (known(looked_up['registration']) or ({},))[0]
        looked_up['image'] = photos.free_picture(data.get('make'), photos.sized(data.get('model'), data.get('variant')),
                                                  data.get('year') or None, same_age=True)
        session['visitor_car'] = looked_up
    return redirect(url_for('main.your_car'))


def _wanted_kind():
    """The report this visitor came for (they used its page's plate box), if it is on sale."""
    from garagesystem.cars import reports
    from garagesystem.shop.routes import valuation_open
    kind = reports.KINDS.get(session.get('visitor_wants') or '')
    return kind if kind is not None and valuation_open() else None


def your_car_page(form=None, login_form=None):
    """The page itself. The sign-up and login routes render it too, to show a
    mistake in either form beside the car."""
    from garagesystem.cars import photos
    from garagesystem.cars.lookup import visitor_teaser
    from garagesystem.users.forms import LoginForm, RegisterForm
    from garagesystem.users.utils import turnstile_enabled
    from garagesystem import checks
    looked_up = session['visitor_car']
    logging_in = login_form is not None or request.args.get('login') == '1'
    return render_template(
        'your_car.html', title='Your Car', car=visitor_teaser(looked_up['registration']), image=looked_up.get('image'),
        stock=photos.until_of(looked_up.get('image')) is not None, wants=_wanted_kind(),
        check_price=checks.price_cents() if checks.open_to(current_user) else None,
        form=form or RegisterForm(), login_form=login_form or LoginForm(),
        logging_in=logging_in,
        form_first=logging_in or form is not None,      # on a phone, above the car: below it, nothing seems to have happened
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if turnstile_enabled() else None)


@main.route('/home')
def old_home():
    """Where the dashboard used to be: old links and bookmarks still arrive."""
    return redirect(url_for('main.home'), code=301)


@main.route('/dashboard')
@login_required
def home():
    cars = cars_query().order_by(Car.date_added.desc()).all()
    recent_events = (
        open_events_query()
        .order_by(ServiceEvent.date.desc())
        .limit(8)
        .all()
    )
    from garagesystem.cars.routes import garage_overview
    garage = garage_overview(cars)
    in_use = [g['car'] for g in garage if not g['locked']]
    total_spend = sum(c.total_service_spend for c in in_use)
    total_events = sum(c.event_count for c in in_use)

    from garagesystem.board.utils import on_show, sync_auto_tasks, task_urgency
    sync_auto_tasks()
    open_tasks = on_show(tasks_query().filter(Task.status.in_(('todo', 'parts', 'doing'))).all())
    urgency = {t.id: task_urgency(t) for t in open_tasks}
    # Most pressing first: overdue, then due soon, then whatever's in progress.
    rank = {'overdue': 0, 'soon': 1}
    pressing = sorted(open_tasks, key=lambda t: (rank.get(urgency[t.id], 2), t.status != 'doing',
                                                  t.due_date or date.max, t.position))[:5]
    board_summary = {
        'open': len(open_tasks),
        'overdue': sum(1 for u in urgency.values() if u == 'overdue'),
        'parts': sum(1 for t in open_tasks if t.status == 'parts'),
        'low_stock': sum(1 for s in stock_query().all() if s.is_low),
    }

    return render_template(
        'home.html',
        title='Dashboard',
        cars=cars, garage=garage, attention=sum(g['attention'] for g in garage), today=date.today(),
        recent_events=recent_events,
        total_spend=total_spend,
        total_events=total_events,
        board_summary=board_summary,
        pressing=pressing,
        urgency=urgency,
    )


def legal_details():
    """The facts the privacy policy and terms state, taken from how the site
    is actually configured so the pages can't drift from it."""
    from garagesystem.account import UNVERIFIED_ACCOUNT_DAYS
    from garagesystem.mail import _backend
    cfg = current_app.config
    return {
        'operator': cfg.get('LEGAL_OPERATOR') or f'the operator of {cfg.get("APP_NAME")}',
        'contact_email': cfg.get('LEGAL_CONTACT_EMAIL') or 'the address given on this site',
        'address': cfg.get('LEGAL_ADDRESS'),
        'hosting': cfg.get('LEGAL_HOSTING'),
        'updated': cfg.get('LEGAL_UPDATED'),
        'lookup_provider': {'vehicledataglobal': 'Vehicle Data Global',
                            'oneauto': 'One Auto API (oneautoapi.com) and its data supplier Cartell',
                            }.get(cfg.get('VEHICLE_LOOKUP_PROVIDER'), 'RegCheck (regcheck.org.uk)'),
        'email_provider': cfg.get('LEGAL_EMAIL_PROVIDER') or (
            'Microsoft' if _backend() == 'graph' else 'Our email delivery provider'),
        'sentry': bool(cfg.get('SENTRY_DSN')),
        'payments': _payments.configured(),
        'analytics': bool((cfg.get('GA_MEASUREMENT_ID') or '').strip()),
        'unverified_days': UNVERIFIED_ACCOUNT_DAYS,
        'lookup_days': max(int(cfg.get('VEHICLE_LOOKUP_CACHE_DAYS', 180)), 30),
    }


@main.route('/robots.txt')
def robots():
    """Search engines may index the public pages and nothing else."""
    from garagesystem.seo import robots_txt
    response = current_app.response_class(robots_txt(), mimetype='text/plain')
    # Cloudflare caches .txt files for hours by default, which left a stale
    # copy in front of crawlers after a change. Keep it to five minutes.
    response.headers['Cache-Control'] = 'public, max-age=300'
    return response


# The phone app as Apple names it: the developer team's id, a dot, the app's
# bundle id. Neither is a secret; the settings of the same names win if set.
APP_TEAM_ID = 'R24JGBG8AK'
APP_BUNDLE_ID = 'com.georgeoc.toomanycars'


@main.route('/.well-known/apple-app-site-association')
def app_site_association():
    """Tells Apple that the phone app and this site are the same account, so a
    password saved for one is offered in the other, and one typed into the app
    is saved under the site's name. Apple fetches this itself, not the phone,
    and wants JSON at exactly this address with no redirect on the way."""
    cfg = current_app.config
    app_id = f"{cfg.get('APPLE_TEAM_ID') or APP_TEAM_ID}.{cfg.get('APPLE_BUNDLE_ID') or APP_BUNDLE_ID}"
    response = current_app.json.response({'webcredentials': {'apps': [app_id]}})
    response.headers['Cache-Control'] = 'public, max-age=3600'
    return response


@main.route('/sitemap.xml')
def sitemap():
    from garagesystem.seo import sitemap_xml
    return current_app.response_class(sitemap_xml(), mimetype='application/xml')


@main.route('/privacy')
def privacy():
    return render_template('legal/privacy.html', title='Privacy Policy', legal=legal_details())


@main.route('/terms')
def terms():
    return render_template('legal/terms.html', title='Terms of Use', legal=legal_details())


def _vin_price():
    """What the VIN Decoder costs, if it is on sale."""
    from garagesystem import quick
    return quick.KINDS['vin_decode'].price_cents if quick.on_sale() else None


@main.route('/pricing')
def pricing():
    """The three tiers and what each report costs. Public once tiers are
    enforced; before that only administrators can see it."""
    from garagesystem import tiers
    from garagesystem.cars import reports
    from garagesystem.tenancy import current_garage
    if not tiers.pricing_open():
        abort(404)
    from garagesystem import memberships
    garage = current_garage() if current_user.is_authenticated else None
    sold = [(reports.KINDS[kind], cents) for kind, cents in reports.PRICE_CENTS.items()]
    from garagesystem import analytics
    paid = [tiers.TIERS[k] for k in tiers.ORDER if tiers.TIERS[k].month_cents]
    analytics.viewed_list([analytics.tier_item(t, 'year') for t in paid], 'Memberships')
    return render_template(
        'pricing.html', title='Pricing', tiers=[tiers.TIERS[k] for k in tiers.ORDER],
        checkout_events={f'{t.key}-{i}': analytics.checkout_event(analytics.tier_item(t, i)) for t in paid for i in memberships.INTERVALS},
        mine=tiers.of(garage).key if garage is not None else None, can_buy=tiers.can_buy(), reports=sold,
        vin_price=_vin_price(),
        member=memberships.has_membership(garage), on_sale=memberships.state() == 'open', is_built=tiers.built)


@main.route('/settings/tier/<int:garage_id>', methods=['POST'])
@login_required
def set_tier(garage_id):
    """Put a garage on a tier by hand (Admin page)."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import db, tiers
    from garagesystem.models import Garage
    garage = db.session.get(Garage, garage_id) or abort(404)
    tier = request.form.get('tier')
    if tier not in tiers.TIERS:
        abort(400)
    garage.tier = tier
    db.session.commit()
    flash(f'{garage.name} is now on {tiers.TIERS[tier].name}.', 'success')
    return redirect(url_for('main.settings'))


@main.route('/settings/free-check/<int:user_id>', methods=['POST'])
@login_required
def free_check(user_id):
    """Give this person a free History Check, or take back an unused one (Admin page)."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import db, vouchers
    from garagesystem.models import User
    user = db.session.get(User, user_id) or abort(404)
    if request.form.get('give') == '1':
        given = vouchers.give(user, 'history_check')
        told = vouchers.tell(given) if given is not None else 0
        flash(f'{user.display_name} has a free History Check.' + (' Their phone has been told.' if told else ''), 'success')
    else:
        vouchers.take_back(user, 'history_check')
        flash(f'{user.display_name} no longer has a free History Check.', 'success')
    return redirect(url_for('main.settings'))


@main.route('/settings/free-report', methods=['POST'])
@login_required
def set_aside_report():
    """Give a free report to an email address, whether or not it has an account yet (Admin page)."""
    if not current_user.is_admin:
        abort(403)
    from email_validator import EmailNotValidError, validate_email
    from garagesystem import vouchers
    from garagesystem.cars import reports
    kind = request.form.get('kind')
    if kind not in reports.PRICE_CENTS:
        abort(400)
    back, name = redirect(url_for('main.settings') + '#accounts'), reports.KINDS[kind].name
    try:
        email = validate_email(request.form.get('email', '').strip()[:120], check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        flash("That email address doesn't look right.", 'warning')
        return back
    user = vouchers.set_aside(email, kind)
    if user is None:
        flash(f'{email} gets a free {name} once they sign up and confirm their email.', 'success')
    elif user.is_admin:
        flash(f"{user.display_name} is an administrator and doesn't need one.", 'warning')
    else:
        flash(f'{user.display_name} already has an account, and has a free {name}.', 'success')
    return back


@main.route('/settings/free-report/<int:gift_id>/take-back', methods=['POST'])
@login_required
def take_back_gift(gift_id):
    """Someone who hasn't signed up yet is no longer to have a free report (Admin page)."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import db
    from garagesystem.models import ReportGift
    gift = db.session.get(ReportGift, gift_id) or abort(404)
    email = gift.email
    db.session.delete(gift)
    db.session.commit()
    flash(f'{email} no longer has a free report waiting.', 'success')
    return redirect(url_for('main.settings') + '#accounts')


@main.route('/settings/stock-photo/<int:photo_id>/wrong', methods=['POST'])
@login_required
def wrong_stock_photo(photo_id):
    """This stock photo is the wrong car (Car Analytics page): take it down for good."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import db
    from garagesystem.cars import photos
    from garagesystem.models import StockPhoto
    photo = db.session.get(StockPhoto, photo_id) or abort(404)
    if not photo.wrong:
        photos.take_down(photo)
    flash('That picture is taken down and won\'t be used again.', 'success')
    return redirect(url_for('main.car_analytics') + '#stock-photos')


@main.route('/settings/stock-photo/<int:photo_id>/right', methods=['POST'])
@login_required
def right_stock_photo(photo_id):
    """This stock photo is the right car after all (Car Analytics page): its reports go."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import db
    from garagesystem.cars import photos
    from garagesystem.models import StockPhoto
    photos.settle(db.session.get(StockPhoto, photo_id) or abort(404))
    return redirect(url_for('main.car_analytics') + '#stock-photos')


@main.route('/settings/finance')
@login_required
def finance():
    """What came in, what the data cost, and what is left. See garagesystem/finance.py."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import finance as money, settings as site
    money.catch_up(memberships_too=False)          # the fee on a sale made since last night
    return render_template('finance.html', title='Finance Overview', waiting=site.waiting(), one_auto=site.spend(), **money.summary())


@main.route('/settings/selling')
@login_required
def selling():
    """What sells, who buys and what was ordered. See garagesystem/figures.py."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import figures, finance as money, settings as site
    money.catch_up(memberships_too=False)
    return render_template('selling.html', title='Selling Analytics', waiting=site.waiting(), **figures.selling())


@main.route('/settings/cars')
@login_required
def car_analytics():
    """The cars people keep, what is looked up, and the stock photos. See garagesystem/figures.py."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import figures, settings as site
    return render_template('car_analytics.html', title='Car Analytics', waiting=site.waiting(), **figures.cars())


@main.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    """The Admin Settings page: the site-wide settings (not a garage's own) and the accounts. See garagesystem/settings.py."""
    if not current_user.is_admin:
        abort(403)
    from garagesystem import settings as site
    if request.method == 'POST':
        changes, problems = site.from_form(request.form)
        if problems:
            for problem in problems:
                flash(problem, 'danger')
        else:
            try:
                site.save(changes)
                flash('Settings saved.', 'success')
            except (OSError, ValueError) as exc:
                current_app.logger.error(f'Settings not saved: {exc}')
                flash("The settings file couldn't be read, so nothing was changed.", 'danger')
        return redirect(url_for('main.settings'))
    return render_template('settings.html', title='Admin Settings', waiting=site.waiting(), **site.overview())
