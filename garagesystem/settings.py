"""The Admin page: the site settings an administrator can change there, and
the figures it shows.

Settings live in instance/config.json with everything else. Saving rewrites
only the keys listed in EDITABLE, and every gunicorn worker picks the change
up on its next request (see refresh), so nothing needs restarting. Secrets
are never shown or edited here, only whether each one is set.
"""
import glob
import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func

from garagesystem import db
from garagesystem.models import Car, CarReport, Garage, GarageMember, Purchase, ReminderSent, ServiceEvent, StockPhoto, User, VehicleLookup

EDITABLE = ('REGISTRATION_OPEN', 'TIERS_ENFORCED', 'REPORT_SALES_OPEN', 'STRIPE_TEST_MODE', 'MEMBERSHIPS_OPEN', 'PLAN_EXTRAS_ON', 'PLAN_EXTRAS_DAILY_CAP_EUR', 'VEHICLE_LOOKUPS_PER_MONTH', 'VISITOR_LOOKUPS_PER_DAY', 'STOCK_PHOTOS_PER_DAY', 'VEHICLE_LOOKUP_PROVIDER', 'CAR_REPORTS_ENABLED',
            'CAR_REPORTS_DAILY_CAP_EUR', 'REMINDER_EMAILS', 'APP_DOWNLOAD_URL', 'VEHICLE_LOOKUP_USERNAME', 'VEHICLEDATAGLOBAL_API_KEY',
            'VEHICLEDATAGLOBAL_ENDPOINT', 'VEHICLEDATAGLOBAL_PACKAGE')
# Never shown or changed on the Admin page, but picked up from the file
# without a restart when someone edits it by hand.
RELOADED = ('STRIPE_SECRET_KEY', 'STRIPE_WEBHOOK_SECRET', 'STRIPE_LIVE_SECRET_KEY', 'STRIPE_LIVE_WEBHOOK_SECRET',
            'STRIPE_TEST_SECRET_KEY', 'STRIPE_TEST_WEBHOOK_SECRET',
            'APPLE_BUNDLE_ID', 'APPLE_ISSUER_ID', 'APPLE_KEY_ID', 'APPLE_KEY_FILE', 'APPLE_COMMISSION_PERCENT',
            'APPLE_TEAM_ID', 'APPLE_PUSH_KEY_ID', 'APPLE_PUSH_KEY_FILE')
PROVIDERS = (('oneauto', 'One Auto API'), ('regcheck', 'RegCheck'), ('vehicledataglobal', 'VehicleDataGlobal'))


# ── Saving and reloading ────────────────────────────────────

def _stamp(path):
    try:
        found = os.stat(path)
        return found.st_mtime_ns, found.st_size
    except OSError:
        return None


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def watch(app):
    """Remember the settings file as it is at start-up."""
    app.extensions['settings_stamp'] = _stamp(app.config['SETTINGS_FILE'])


def refresh(app):
    """Before each request: if another worker saved the settings, take them."""
    path = app.config['SETTINGS_FILE']
    stamp = _stamp(path)
    if stamp is None or stamp == app.extensions.get('settings_stamp'):
        return
    app.extensions['settings_stamp'] = stamp
    saved = _read(path)
    app.config.update({key: saved[key] for key in EDITABLE + RELOADED if key in saved})


def save(changes):
    """Write these settings to the file (leaving every other key alone) and
    use them from now on."""
    changes = {key: value for key, value in changes.items() if key in EDITABLE}
    path = current_app.config['SETTINGS_FILE']
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    saved = {}
    if os.path.exists(path):
        # Read strictly: a file we can't read must never be replaced by one
        # holding only these few settings, since it also holds the site's keys.
        with open(path) as f:
            saved = json.load(f)
    saved.update(changes)
    handle, fresh = tempfile.mkstemp(dir=folder, prefix='.config-', suffix='.json')
    with os.fdopen(handle, 'w') as f:
        json.dump(saved, f, indent=4)
    if os.path.exists(path):
        shutil.copymode(path, fresh)
    os.replace(fresh, path)
    current_app.config.update(changes)
    current_app.extensions['settings_stamp'] = _stamp(path)


def from_form(form):
    """The settings in a posted Admin form: (changes, what was wrong with it)."""
    cfg = current_app.config
    problems = []

    def number(name, label, cast, most):
        try:
            value = cast(form.get(name, '').strip())
            if not 0 <= value <= most:
                raise ValueError
            return value
        except ValueError:
            problems.append(f'{label} must be a number from 0 to {most:,}.')
            return None

    def app_link():
        from garagesystem import inapp
        link = form.get('app_download_url', '').strip()
        if link and not inapp.download_link(link):
            problems.append('The app link must start with https://apps.apple.com/ or https://testflight.apple.com/.')
        return link

    provider = form.get('vehicle_lookup_provider')
    changes = {
        'REGISTRATION_OPEN': form.get('registration_open') == 'on',
        'TIERS_ENFORCED': form.get('tiers_enforced') == 'on',
        'CAR_REPORTS_ENABLED': form.get('car_reports_enabled') == 'on',
        'REPORT_SALES_OPEN': form.get('report_sales_open') == 'on',
        'STRIPE_TEST_MODE': form.get('stripe_test_mode') == 'on',
        'MEMBERSHIPS_OPEN': form.get('memberships_open') == 'on',
        'PLAN_EXTRAS_ON': form.get('plan_extras_on') == 'on',
        'PLAN_EXTRAS_DAILY_CAP_EUR': (number('plan_extras_daily_cap', "The daily limit on what plans fetch", float, 10000)
                                      if 'plan_extras_daily_cap' in form else cfg.get('PLAN_EXTRAS_DAILY_CAP_EUR')),
        'REMINDER_EMAILS': form.get('reminder_emails') == 'on',
        'APP_DOWNLOAD_URL': app_link() if 'app_download_url' in form else cfg.get('APP_DOWNLOAD_URL', ''),
        'VEHICLE_LOOKUP_PROVIDER': provider if provider in dict(PROVIDERS) else cfg.get('VEHICLE_LOOKUP_PROVIDER'),
        'VEHICLE_LOOKUPS_PER_MONTH': number('lookups_per_month', 'Lookups per account', int, 1000),
        'VISITOR_LOOKUPS_PER_DAY': (number('visitor_lookups_per_day', 'Home page lookups a day', int, 10000)
                                    if 'visitor_lookups_per_day' in form else cfg.get('VISITOR_LOOKUPS_PER_DAY')),
        'STOCK_PHOTOS_PER_DAY': (number('stock_photos_per_day', 'Stock photos a day', int, 10000)
                                 if 'stock_photos_per_day' in form else cfg.get('STOCK_PHOTOS_PER_DAY')),
        'CAR_REPORTS_DAILY_CAP_EUR': number('reports_daily_cap', 'The daily limit on reports', float, 10000),
        'VEHICLE_LOOKUP_USERNAME': form.get('vehicle_lookup_username', '').strip(),
        'VEHICLEDATAGLOBAL_ENDPOINT': (form.get('vehicledataglobal_endpoint', '').strip()
                                       or 'https://ireland.vehicledataglobal.com/api/datapackage/VehicleData'),
        'VEHICLEDATAGLOBAL_PACKAGE': form.get('vehicledataglobal_package', '').strip() or 'ROIVehicleDetails',
    }
    # A key is only ever replaced, never shown: blank leaves the one on file.
    if form.get('vehicledataglobal_api_key', '').strip():
        changes['VEHICLEDATAGLOBAL_API_KEY'] = form['vehicledataglobal_api_key'].strip()
    return changes, problems


# ── What the page shows ─────────────────────────────────────

def _ago(when, now):
    if when is None:
        return None
    days = (now - when).days
    if days >= 2:
        return f'{days} days ago'
    hours = int((now - when).total_seconds() // 3600)
    return 'Yesterday' if days == 1 else f'{hours} hour{"" if hours == 1 else "s"} ago' if hours else 'Just now'


def _last_backup(now):
    newest = max(glob.glob(os.path.join(current_app.config.get('BACKUP_DIR') or '', 'garage-*.db.gz')),
                 key=os.path.getmtime, default=None)
    return datetime.utcfromtimestamp(os.path.getmtime(newest)) if newest else None


def signup():
    """Whether people can sign up, and each thing that takes: [(what, in place?)]."""
    from garagesystem.mail import mail_configured
    from garagesystem.users.utils import registration_open, turnstile_enabled
    cfg = current_app.config
    return {'open': registration_open(), 'needs': [
        ('Switched on', bool(cfg.get('REGISTRATION_OPEN'))),
        ('Email can be sent', mail_configured()),
        ('Bot check in place', turnstile_enabled() or cfg.get('SYSTEM') == 'DEVELOPMENT'),
        ('Who runs the site is filled in', bool(cfg.get('LEGAL_OPERATOR') and cfg.get('LEGAL_CONTACT_EMAIL'))),
    ]}


def services(now):
    """What the site is connected to: [(name, working?, detail)]. Never a key."""
    from garagesystem.mail import _backend, mail_configured
    from garagesystem.users.utils import turnstile_enabled
    cfg = current_app.config
    backup = _last_backup(now)
    reminder = db.session.query(func.max(ReminderSent.sent_at)).filter(~ReminderSent.stage.like('p-%')).scalar()   # emails, not the app's notifications
    offsite = all(cfg.get(k) for k in ('R2_ENDPOINT', 'R2_BUCKET', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY'))
    sandbox = 'sandbox' in (cfg.get('ONEAUTOAPI_BASE_URL') or '')
    mail = {'smtp': f"SMTP · {cfg.get('SMTP_HOST')}", 'graph': 'Microsoft 365'}.get(_backend(), 'Not sending')
    return [
        ('One Auto API', bool(cfg.get('ONEAUTOAPI_API_KEY')), 'Sandbox: made-up answers' if sandbox else 'Lookups and reports'),
        ('Email', mail_configured(), f"{mail} · from {cfg.get('MAIL_FROM')}" if cfg.get('MAIL_FROM') else mail),
        ('Bot check', turnstile_enabled(), 'Cloudflare Turnstile on sign-up'),
        ('Error reports', bool(cfg.get('SENTRY_DSN')), 'Sentry'),
        ('Analytics', bool(cfg.get('GA_MEASUREMENT_ID')), cfg.get('GA_MEASUREMENT_ID') or 'Google Analytics'),
        ('Backups', backup is not None and (now - backup).days < 2,
         f'Last one {_ago(backup, now).lower()}' if backup else 'None found on this server'),
        ('Off-site backups', offsite, 'Cloudflare R2'),
        ('Reminder emails', bool(cfg.get('REMINDER_EMAILS')),
         f'Last sent {_ago(reminder, now).lower()}' if reminder else 'None sent yet'),
    ]


def other_spend(since=None, until=None):
    """What One Auto charged for things that aren't a report on a car, as
    [{'title', 'bought', 'cents'}]: plate and VIN lookups, stock photos, and
    what is sold without a car in the garage."""
    import json
    from garagesystem import quick
    from garagesystem.cars import lookup, photos, vin
    rows = []

    def add(title, bought, cents):
        if bought:
            rows.append({'title': title, 'bought': bought, 'cents': cents})

    for title, provider, each in (('Plate lookups', 'oneauto', lookup.PLATE_CENTS), ('VIN lookups', lookup.VIN_PROVIDER, vin.DECODER_CENTS)):
        where = [VehicleLookup.provider == provider, VehicleLookup.charged.is_(True)]
        if since is not None:
            where.append(VehicleLookup.date_added >= since)
        if until is not None:
            where.append(VehicleLookup.date_added < until)
        made = db.session.query(func.count(VehicleLookup.id)).filter(*where).scalar() or 0
        add(title, made, made * each)

    where = [StockPhoto.issued_at >= since] if since is not None else []
    if until is not None:
        where.append(StockPhoto.issued_at < until)
    made = db.session.query(func.count(StockPhoto.id)).filter(*where).scalar() or 0
    add('Stock photos', made, made * photos.CENTS)

    where = [Purchase.kind.in_(list(quick.KINDS)), Purchase.status == 'delivered']
    if since is not None:
        where.append(Purchase.date_added >= since)
    if until is not None:
        where.append(Purchase.date_added < until)
    costs = {}
    for kind, details in db.session.query(Purchase.kind, Purchase.details).filter(*where).all():
        try:
            cents = int((json.loads(details or '{}') or {}).get('cost_cents') or 0)
        except (ValueError, TypeError):
            cents = 0
        bought, total = costs.get(kind, (0, 0))
        costs[kind] = (bought + 1, total + cents)
    for kind, (bought, total) in costs.items():
        add('Valuation by model' if kind == 'model_value' else quick.KINDS[kind].name, bought, total)
    return rows


def stock_photos(now=None):
    """The stock photos being shown, for the Admin page: [{'id', 'url',
    'what', 'when', 'reports'}], the reported first, then the newest. 'what'
    is the car it was bought for, 'reports' how many people called it wrong."""
    from garagesystem.cars import photos
    from garagesystem.cars.status import tidy_caps

    def what(key):                                   # 'ford|focus|2019|red|hatchback'
        make, model, *rest = (key.split('|') + ['', ''])[:5]
        return ' '.join(x for x in [tidy_caps(make.upper()), tidy_caps(model.upper())] + [r.title() for r in rest] if x)
    shown = [{'id': p.id, 'url': p.url, 'when': p.issued_at, 'what': what(p.key), 'reports': len(p.reports)}
             for p in photos.in_use(now)]
    return sorted(shown, key=lambda p: -p['reports'])          # the ones somebody called wrong come first


def overview(now=None):
    """Everything the Admin page draws."""
    from garagesystem import tiers
    from garagesystem.cars import lookup, reports
    now = now or datetime.utcnow()
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    week, allowance_from = now - timedelta(days=7), now - timedelta(days=30)
    cfg = current_app.config

    def spent(*where):
        return db.session.query(func.coalesce(func.sum(CarReport.cost_cents), 0)).filter(*where).scalar() or 0

    def count(model, *where):
        return db.session.query(func.count(model.id)).filter(*where).scalar() or 0

    # Accounts, newest first, with what each has in its garage.
    cars_in = dict(db.session.query(Car.garage_id, func.count(Car.id)).group_by(Car.garage_id).all())
    events_in = dict(db.session.query(Car.garage_id, func.count(ServiceEvent.id))
                     .join(ServiceEvent, ServiceEvent.car_id == Car.id).group_by(Car.garage_id).all())
    looked_up = dict(db.session.query(VehicleLookup.user_id, func.count(VehicleLookup.id))
                     .filter(VehicleLookup.charged.is_(True), VehicleLookup.date_added >= allowance_from)
                     .group_by(VehicleLookup.user_id).all())
    garage_of = dict(db.session.query(GarageMember.user_id, GarageMember.garage_id).filter(GarageMember.role == 'owner').all())
    tier_of = dict(db.session.query(Garage.id, Garage.tier).all())
    from garagesystem.models import ReportGift, ReportVoucher
    free_check = {uid for (uid,) in db.session.query(ReportVoucher.user_id).filter_by(kind='history_check', used_at=None)}
    accounts = [{'user': u, 'free_check': u.id in free_check, 'cars': cars_in.get(garage_of.get(u.id), 0), 'events': events_in.get(garage_of.get(u.id), 0),
                 'lookups': looked_up.get(u.id, 0), 'garage_id': garage_of.get(u.id),
                 'tier': tier_of.get(garage_of.get(u.id), 'free')}
                for u in User.query.order_by(User.date_added.desc()).limit(50)]

    by_kind = []
    for kind, bought, cents in (db.session.query(CarReport.kind, func.count(CarReport.id), func.sum(CarReport.cost_cents))
                                .filter(CarReport.status == 'ready').group_by(CarReport.kind).all()):
        known = reports.KINDS.get(kind)
        by_kind.append({'title': known.name if known else kind, 'bought': bought, 'cents': cents or 0})
    others = other_spend()
    by_kind += others
    by_kind.sort(key=lambda k: -k['cents'])
    others_ever, others_month = sum(k['cents'] for k in others), sum(k['cents'] for k in other_spend(month))
    recent = [{'report': r, 'title': reports.KINDS[r.kind].name if r.kind in reports.KINDS else r.kind,
               'car': db.session.get(Car, r.car_id), 'who': db.session.get(User, r.user_id) if r.user_id else None}
              for r in CarReport.query.order_by(CarReport.date_added.desc()).limit(8)]

    from garagesystem import extras, memberships, payments
    sold = Purchase.query.filter(Purchase.status == 'delivered', Purchase.live.is_(True))
    takings = lambda *where: db.session.query(func.coalesce(func.sum(Purchase.amount_cents), 0)).filter(
        Purchase.status == 'delivered', Purchase.live.is_(True), *where).scalar() or 0
    return {
        'now': now,
        'extras': extras.summary(now),
        'members': {'state': memberships.state(),
                    'paying': count(Garage, Garage.stripe_subscription_id.isnot(None), Garage.stripe_live.is_(True))},
        'sales': {'state': payments.state(), 'webhook': bool(payments._pairs()[not payments.has_live()][1]),
                  'both': payments.has_both(),
                  'month': takings(Purchase.date_added >= month), 'ever': takings(),
                  'count': sold.filter(Purchase.date_added >= month).count(),
                  'owed': count(Purchase, Purchase.status == 'refund_due'),
                  'held': count(Purchase, Purchase.status == 'held', Purchase.live.is_(True)),
                  'refunded': count(Purchase, Purchase.status == 'refunded', Purchase.date_added >= month)},
        'counts': {'accounts': count(User), 'new_accounts': count(User, User.date_added >= week),
                   'unverified': count(User, User.email_verified_at.is_(None)),
                   'cars': count(Car), 'new_cars': count(Car, Car.date_added >= week), 'events': count(ServiceEvent)},
        'lookups': {'month': count(VehicleLookup, VehicleLookup.date_added >= month),
                    'paid': count(VehicleLookup, VehicleLookup.date_added >= month, VehicleLookup.charged.is_(True)),
                    'missed': count(VehicleLookup, VehicleLookup.date_added >= month, VehicleLookup.success.is_(False)),
                    'visitors_today': lookup.visitor_lookups_today(now), 'visitor_cap': lookup.visitor_daily_cap()},
        'spend': {'today': reports.spent_today_cents(), 'cap': reports.cap_cents(), 'month': spent(CarReport.date_added >= month) + others_month,
                  'ever': spent() + others_ever, 'by_kind': by_kind, 'recent': recent,
                  'failed': count(CarReport, CarReport.status == 'failed')},
        'accounts': accounts, 'signup': signup(), 'services': services(now), 'providers': PROVIDERS,
        'stock_photos': stock_photos(now),
        'gifts': [{'id': g.id, 'email': g.email, 'when': g.date_added, 'what': reports.KINDS[g.kind].name if g.kind in reports.KINDS else g.kind}
                  for g in ReportGift.query.order_by(ReportGift.id.desc())],
        'gift_kinds': [(key, reports.KINDS[key].name) for key in reports.PRICE_CENTS],
        'tiers': [tiers.TIERS[k] for k in tiers.ORDER],
        'site': [('Run by', cfg.get('LEGAL_OPERATOR')), ('Contact', cfg.get('LEGAL_CONTACT_EMAIL')),
                 ('Address', cfg.get('CANONICAL_HOST')), ('Hosting', cfg.get('LEGAL_HOSTING')),
                 ('Email provider', cfg.get('LEGAL_EMAIL_PROVIDER')), ('Policies updated', cfg.get('LEGAL_UPDATED'))],
    }
