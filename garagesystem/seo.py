"""What search engines and link previews see.

Only a handful of pages are public and worth finding: the front page, the
history check, the valuation (by reg and by model), the VIN decoder and the services page (while
reports are sold), sign-up (when open),
pricing, login, and the two policies. Those get a canonical address, a
description and share tags, and are listed in /sitemap.xml. Every other page
is marked noindex, and robots.txt keeps crawlers out of it too.
"""
from flask import current_app, request, url_for
from flask_login import current_user

# endpoint -> description shown under the link in search results
PUBLIC_PAGES = {
    'main.index': ('Look up your car by its registration, then keep its service history, NCT, motor tax, '
                   'insurance, fuel and costs in one place with {app}. Free for one car, and made in Ireland.'),
    'shop.check': ('Check an Irish car by its reg before you buy: outstanding finance, write-offs, mileage, owners, '
                   'NCT and tax history from Cartell for {price}. Looking the car up is free.'),
    'shop.valuation': ('Car valuation by reg for Irish cars: what yours is worth today at its mileage, to buy from a '
                       'dealer and as a trade-in, from Brego market data for {price}. Looking the car up is free.'),
    'quick.vin': ('VIN decoder for any car: the make, model, version, engine, paint and trim behind a 17-character VIN, '
                  'for {price}. Works for imports and cars with no Irish plate.'),
    'quick.value': ('Car valuation without a reg: choose the make, model and version, give its age and mileage, and see '
                    'what it is worth from a dealer and as a trade-in, for {price}. For a car advertised with its plate '
                    'hidden, or one not in Ireland yet.'),
    'shop.services': ('Car reports by reg for Irish cars, bought one at a time with no account: a history check, a '
                      'valuation and a valuation with a forecast. Looking the car up is free.'),
    'users.register': ('Create a free {app} account and keep track of the NCT, motor tax, insurance and '
                       'servicing for every car you own.'),
    'users.login': 'Log in to {app} to see what\'s due on your cars.',
    'main.pricing': ('What {app} costs: one car is free, A Few covers five cars and Too Many has no limit, '
                     'with history checks, valuations and factory build sheets bought one at a time.'),
    'main.privacy': 'What {app} stores about you and your cars, why, who else handles it, and how to delete it.',
    'main.terms': 'The terms for using {app}, the free car maintenance tracker.',
}

# While the history check is sold the front page says so too: it is what brings some people here.
FRONT_PAGE_WITH_CHECK = ('Check a car by its reg, then keep its service history, NCT, motor tax, insurance, fuel and '
                         'costs in one place with {app}. The reg lookup is free, and so is one car. Made in Ireland.')

FRONT_PAGE_TITLE = '{app}: look up your car and track its NCT, tax and servicing'
FRONT_PAGE_TITLE_WITH_CHECK = '{app}: car reg check, service history, NCT and tax tracker'
CHECK_TITLE = 'Car reg check Ireland: car history check by reg | {app}'
VALUATION_TITLE = 'Car valuation Ireland: value your car by reg | {app}'
VALUE_TITLE = 'Value a car by make and model, without the reg | {app}'
VIN_TITLE = 'VIN decoder: check a car by its VIN number | {app}'
SERVICES_TITLE = 'Car reports by reg: history check, valuation and forecast | {app}'


def base_url():
    """The site's own address, without a trailing slash."""
    from garagesystem.reminders import site_url
    return site_url() or request.url_root.rstrip('/')


def _registration_open():
    from garagesystem.users.utils import registration_open
    return registration_open()


def _tiers_enforced():
    from garagesystem import tiers
    return tiers.enforced()


def _check_open():
    """Whether a visitor can buy the history check, so its page exists for them."""
    from garagesystem import checks
    return checks.open_to(None)


def _check_price():
    from garagesystem import checks
    return '€%.2f' % (checks.price_cents() / 100)


def _valuation_price():
    from garagesystem.cars import reports
    return '€%.2f' % (reports.customer_price(reports.KINDS['valuation']) / 100)


def _vin_price():
    from garagesystem import quick
    return '€%.2f' % (quick.price_cents(quick.KINDS['vin_decode']) / 100)


def _value_price():
    from garagesystem import quick
    return '€%.2f' % (quick.price_cents(quick.KINDS['model_value']) / 100)


# The pages a visitor buys a report from, each sold on its own with no account.
SOLD_ALONE = ('shop.check', 'shop.valuation', 'quick.value', 'quick.vin', 'shop.services')


def listed_endpoints():
    """The public pages that currently exist, in sitemap order."""
    pages = ['main.index']
    if _check_open():
        pages += SOLD_ALONE      # all sold while reports are
    if _registration_open():
        pages.append('users.register')
    from garagesystem import tiers
    if tiers.enforced():
        pages.append('main.pricing')
    pages += ['users.login', 'main.privacy', 'main.terms']
    return pages


def seo_context():
    cfg = current_app.config
    app_name = cfg.get('APP_NAME', 'Too Many Cars')
    endpoint = request.endpoint
    public = (
        endpoint in PUBLIC_PAGES
        and request.method in ('GET', 'HEAD')      # uptime monitors and link checkers ask with HEAD
        # The front page is the same page whoever asks; the others are for visitors.
        and (endpoint == 'main.index' or not current_user.is_authenticated)
        and (endpoint != 'users.register' or _registration_open())
        and (endpoint != 'main.pricing' or _tiers_enforced())
        and (endpoint not in SOLD_ALONE or _check_open())
    )
    seo = {
        'indexable': public and cfg.get('SYSTEM') != 'DEVELOPMENT',
        'verification': (cfg.get('GOOGLE_SITE_VERIFICATION') or '').strip(),
    }
    if public:
        base = base_url()
        description, full_title = PUBLIC_PAGES[endpoint], None
        if endpoint == 'main.index':
            with_check = _check_open()
            description = FRONT_PAGE_WITH_CHECK if with_check else description
            full_title = FRONT_PAGE_TITLE_WITH_CHECK if with_check else FRONT_PAGE_TITLE
        elif endpoint == 'shop.check':
            description, full_title = description.replace('{price}', _check_price()), CHECK_TITLE
        elif endpoint == 'shop.valuation':
            description, full_title = description.replace('{price}', _valuation_price()), VALUATION_TITLE
        elif endpoint == 'quick.value':
            description, full_title = description.replace('{price}', _value_price()), VALUE_TITLE
        elif endpoint == 'quick.vin':
            description, full_title = description.replace('{price}', _vin_price()), VIN_TITLE
        elif endpoint == 'shop.services':
            full_title = SERVICES_TITLE
        seo.update(
            canonical=base + url_for(endpoint),
            description=description.format(app=app_name),
            image=base + url_for('static', filename='share.png'),
            full_title=full_title.format(app=app_name) if full_title else None,
        )
    return {'seo': seo}


def sitemap_xml():
    base = base_url()
    rows = ''.join(f'  <url><loc>{base}{url_for(endpoint)}</loc></url>\n' for endpoint in listed_endpoints())
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + rows + '</urlset>\n')


def robots_txt():
    if current_app.config.get('SYSTEM') == 'DEVELOPMENT':
        return 'User-agent: *\nDisallow: /\n'
    # The check's address is allowed exactly: under it are the private pages people collect their checks from.
    # The sitemap is allowed by name: Google won't read one that robots.txt keeps it out of.
    allowed = (['/$'] + [url_for(e) + ('$' if e == 'shop.check' else '') for e in listed_endpoints() if e != 'main.index']
               + ['/sitemap.xml$', '/static/'])
    lines = ['User-agent: *'] + [f'Allow: {path}' for path in allowed] + ['Disallow: /', '']
    lines.append(f'Sitemap: {base_url()}/sitemap.xml')
    return '\n'.join(lines) + '\n'
