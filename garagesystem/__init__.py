import click
import os
import re
from flask import Flask, redirect, request
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_bcrypt import Bcrypt
from flask_login import LoginManager
from flask_session import Session
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from jinja2 import pass_context
from sqlalchemy import MetaData
from werkzeug.middleware.proxy_fix import ProxyFix
import sentry_sdk

metadata = MetaData(naming_convention={
    "ix": 'ix_%(column_0_label)s',
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s"
})

flask_session = Session()
# Checks the CSRF token on every POST: the csrf_token form field, or the
# X-CSRFToken header for fetch() calls (the whiteboard's drag-and-drop).
csrf = CSRFProtect()
db = SQLAlchemy(metadata=metadata)
migrate = Migrate()
bcrypt = Bcrypt()
login_manager = LoginManager()


def _rate_limit_key():
    from garagesystem.users.utils import client_ip
    return client_ip()


# No limits by default; the account routes set their own (users/routes.py).
limiter = Limiter(key_func=_rate_limit_key)
login_manager.login_view = 'users.login'
login_manager.login_message = 'Please log in to access this page.'
login_manager.login_message_category = 'info'


# Names the app answers to directly on the server (deploy check, cron, tests).
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1', '[::1]'}


def _tune_sqlite():
    """Let several gunicorn workers share the SQLite file: readers don't block
    the writer (WAL), and a busy writer is waited for rather than failing."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    if getattr(_tune_sqlite, 'done', False):
        return
    _tune_sqlite.done = True

    @event.listens_for(Engine, 'connect')
    def _pragmas(dbapi_connection, _record):
        if type(dbapi_connection).__module__.split('.')[0] != 'sqlite3':
            return
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA synchronous=NORMAL')
        cursor.execute('PRAGMA busy_timeout=5000')
        cursor.close()


def create_app():
    from garagesystem.config import Config, DEV_SECRET_KEY

    app = Flask(__name__)
    app.config.from_object(Config)

    if app.config['SECRET_KEY'] == DEV_SECRET_KEY and app.config['SYSTEM'] != 'DEVELOPMENT':
        raise RuntimeError(
            f"SECRET_KEY is the public development default but SYSTEM is {app.config['SYSTEM']!r}. "
            "Set SECRET_KEY in instance/config.json."
        )

    # Behind nginx -> trust one proxy hop for X-Forwarded-{Proto,For,Host}
    # so request.is_secure/url_for(_external=True) reflect the real client.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config['SESSION_COOKIE_SECURE'] = True
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['PREFERRED_URL_SCHEME'] = 'https'

    if app.config.get('SENTRY_DSN'):
        sentry_sdk.init(
            dsn=app.config['SENTRY_DSN'],
            traces_sample_rate=app.config['SENTRY_TRACES_SAMPLE_RATE'],
            profiles_sample_rate=app.config['SENTRY_PROFILES_SAMPLE_RATE'],
            environment=app.config.get('SENTRY_ENVIRONMENT', 'production'),
        )

    if app.config['SESSION_TYPE'] == 'redis':
        from redis import Redis as _Redis
        app.config['SESSION_REDIS'] = _Redis.from_url(app.config['REDIS_URL'])

    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
        _tune_sqlite()

    # Settings saved on the Admin page reach every worker (garagesystem/settings.py).
    from garagesystem import settings as site_settings
    from garagesystem.config import _config_path
    app.config.setdefault('SETTINGS_FILE', os.path.abspath(_config_path))
    site_settings.watch(app)

    @app.before_request
    def _fresh_settings():
        site_settings.refresh(app)

    @app.before_request
    def _upload_room():
        from garagesystem import tiers
        return tiers.check_upload_room()

    @app.before_request
    def _short_stays():
        """Some report answers may only be held for a day: wipe any that are over."""
        if request.endpoint != 'static':
            from garagesystem.cars import reports
            reports.drop_expired()

    @app.before_request
    def _canonical_host():
        """Send www and the old address to the one real hostname."""
        wanted = app.config.get('CANONICAL_HOST')
        if not wanted or request.method not in ('GET', 'HEAD'):
            return None
        host = request.host.split(':')[0].lower()
        if host == wanted or host in LOCAL_HOSTS:
            return None
        return redirect(f'https://{wanted}{request.full_path.rstrip("?")}', code=301)

    try:
        from redis import Redis
        import rq
        app.redis = Redis.from_url(app.config['REDIS_URL'])
        app.task_queue = rq.Queue('garagesystem-tasks', connection=app.redis)
    except Exception:
        app.redis = None
        app.task_queue = None

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    bcrypt.init_app(app)
    login_manager.init_app(app)
    flask_session.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    @app.template_filter('format_reg')
    def format_reg(reg):
        """Format Irish vehicle registration with dashes: 241D12345 -> 241-D-12345."""
        if not reg:
            return reg
        reg = reg.strip().upper()
        if '-' in reg:
            return reg
        m = re.match(r'^(\d{2,3})([A-Z]{1,3})(\d{1,6})$', reg)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return reg

    @app.template_filter('short_date')
    def short_date(d, today=None):
        """'5 Mar', or '5 Mar 2027' outside the current year. Portable (no %-d)."""
        if not d:
            return ''
        from datetime import date
        year = (today or date.today()).year
        text = f"{d.day} {d.strftime('%b')}"
        return text if d.year == year else f"{text} {d.year}"

    from garagesystem import units
    # km in the person's own unit: 80,000 km or 49,710 mi. Taking the context stops Jinja working out
    # a fixed number (1000 | dist) once, for whoever asked first, and showing that to everyone.
    @app.template_filter('dist')
    @pass_context
    def dist_filter(context, km):
        return units.dist(km)

    @app.context_processor
    def inject_units():
        return {'units': units}

    @app.context_processor
    def inject_static_version():
        def static_version(filename):
            """File mtime, used as a cache-busting query param. nginx caches
            /static/ for 30 days, so changed CSS needs a new URL."""
            import os
            try:
                return int(os.path.getmtime(os.path.join(app.static_folder, filename)))
            except OSError:
                return 0
        return {'static_version': static_version}

    def _my_garages():
        """For the menu under the person's name: the garages they can switch
        between as (garage, whether they're in it now), or [] with only one."""
        from flask_login import current_user
        from garagesystem import sharing
        if not current_user.is_authenticated:
            return []
        mine, now = sharing.open_to(current_user), current_user.garage
        return [(m.garage, m.garage is now) for m in mine] if len(mine) > 1 else []

    def _report_price(kind):
        """What this report costs the person looking at the page, in cents."""
        from flask_login import current_user
        from garagesystem import vouchers
        from garagesystem.cars import reports
        if vouchers.held(current_user, kind.key) is not None:
            return 0
        garage = current_user.garage if current_user.is_authenticated else None
        return reports.price_cents(kind, current_user, garage) or 0

    def _check_open():
        """Whether the History Check for a car you might buy is on sale to whoever is looking."""
        from flask_login import current_user
        from garagesystem import checks
        return checks.open_to(current_user)

    def _can_register():
        """Whether the footer can offer a new account."""
        from garagesystem.users.utils import registration_open
        return registration_open()

    @app.context_processor
    def inject_globals():
        from datetime import datetime
        from flask_wtf.csrf import generate_csrf
        from garagesystem import inapp, tiers
        return {
            'now': datetime.utcnow(),
            'app_name': app.config.get('APP_NAME', 'Too Many Cars'),
            'app_tagline': app.config.get('APP_TAGLINE', ''),
            'csrf_token': generate_csrf,
            'pricing_open': tiers.pricing_open,
            'in_app': inapp.in_app(),      # the phone app's own browser: it has its own way round
            'app_prompt': inapp.prompt(),  # somewhere to get the app, for someone on an iPhone without it
            'check_open': _check_open,
            'can_register': _can_register,
            'report_price': _report_price,
            'my_garages': _my_garages,
        }

    @app.context_processor
    def inject_seo():
        from garagesystem.seo import seo_context
        return seo_context()

    @app.context_processor
    def inject_analytics():
        from garagesystem.analytics import analytics_context
        return analytics_context()

    from garagesystem.main.routes import main
    from garagesystem.cars.routes import cars
    from garagesystem.events.routes import events
    from garagesystem.users.routes import users
    from garagesystem.errors.handlers import errors
    from garagesystem.board.routes import board
    from garagesystem.shelf.routes import shelf
    from garagesystem.upkeep.routes import upkeep
    from garagesystem.shop.routes import shop
    from garagesystem.people.routes import people

    app.register_blueprint(main)
    app.register_blueprint(cars)
    app.register_blueprint(events)
    app.register_blueprint(users)
    app.register_blueprint(errors)
    app.register_blueprint(board)
    app.register_blueprint(shelf)
    app.register_blueprint(upkeep)
    app.register_blueprint(shop)
    from garagesystem.shop.quick_routes import quick_pages
    app.register_blueprint(quick_pages)
    app.register_blueprint(people)
    from garagesystem.api import api as app_api
    app.register_blueprint(app_api)
    from garagesystem.api.pages import app_pages
    app.register_blueprint(app_pages)

    @app.cli.command('read-certificates')
    @click.option('--garage', type=int, default=None, help='Only this garage.')
    @click.option('--apply', is_flag=True, help='Log the readings. Without it, only list them.')
    def read_certificates(garage, apply):
        """Read the test documents uploaded before certificates were read on
        upload, and log the odometer readings printed on them."""
        from garagesystem import db
        from garagesystem.cars import certs
        from garagesystem.models import Car, ServiceEvent
        events = ServiceEvent.query.join(Car).filter(ServiceEvent.event_type == 'NCT').order_by(ServiceEvent.date)
        if garage is not None:
            events = events.filter(Car.garage_id == garage)
        for event in events:
            for filename in (event.nct_cert_filename, event.certificate_filename):
                result = certs.read_into_history(event.car, event, filename) if filename else None
                for message, _ in certs.told(result):
                    print(f'car {event.car_id}, event {event.id} ({event.date}): {message}')
        if apply:
            db.session.commit()
            print('==> Logged.')
        else:
            db.session.rollback()
            print('==> Nothing saved. Run again with --apply to log them.')

    @app.cli.command('move-uploads')
    def move_uploads():
        """Move uploads saved under static/ into the private upload folder.
        Run by deploy.sh; does nothing once they've all moved."""
        from garagesystem.uploads import move_legacy_uploads
        moved, missing, orphans = move_legacy_uploads()
        print(f'==> Uploads: moved {moved} file(s) to {app.config["UPLOAD_DIR"]}')
        for name in missing:
            print(f'!! On record but not on disk: {name}')
        for name in orphans:
            print(f'!! Still public under static/, and not used by anything: {name}')

    @app.cli.command('nightly')
    def nightly():
        """The daily housekeeping, for cron: remove what the privacy policy
        says is removed, refresh every garage's whiteboard so what's due is
        up to date even if nobody opened the site, and email people about
        what has newly come due."""
        from garagesystem.account import purge_stale_data
        from garagesystem.board.utils import sync_auto_tasks
        from garagesystem.models import Garage
        accounts, lookups = purge_stale_data()
        print(f'==> Removed {accounts} unconfirmed account(s) and {lookups} old lookup record(s)')
        from garagesystem.cars import reports
        print(f'==> Wiped {reports.drop_expired()} report answer(s) held as long as allowed')
        from garagesystem.cars import photos
        print(f'==> Took down {photos.retire()} stock photo(s) past their seven days')
        raised = failed = 0
        for (gid,) in db.session.query(Garage.id).all():
            try:
                raised += sync_auto_tasks(garage_id=gid) or 0
            except Exception:
                db.session.rollback()
                failed += 1
                app.logger.exception('nightly: whiteboard refresh failed for garage %s', gid)
        print(f'==> Whiteboards refreshed: {raised} new card(s), {failed} garage(s) failed')
        from garagesystem import memberships
        checked, missed = memberships.sync_all()
        failed += missed
        print(f'==> Memberships checked with Stripe: {checked}, {missed} failed')
        from garagesystem import finance
        fees, taken = finance.catch_up(limit=200)
        print(f'==> Finance: {fees} Stripe fee(s) read, {taken} new membership payment(s)')
        from garagesystem import apple
        told = apple.run()
        if told['due'] or told['orphans']:
            print(f"==> Apple: {told['sent']} report(s) sent, {told['refused']} refused, of {told['due']} due"
                  + (f"; not sent: {told['skipped']}" if 'skipped' in told else '')
                  + (f"; {told['orphans']} in-app sale(s) with no Apple token" if told['orphans'] else ''))
            failed += told['refused'] + (1 if 'skipped' in told and apple.configured() else 0)
        from garagesystem import collect
        payments.sweep()
        print(f'==> Unfinished reports: {collect.said(collect.run())}')
        from garagesystem import extras
        got = extras.run()
        if 'skipped' in got:
            print(f"==> Plan extras not fetched: {got['skipped']}")
        else:
            print(f"==> Plan extras: {got['fetched']} fetched for €{got['cents'] / 100:.2f}, {got['failed']} failed"
                  + (', stopped at the daily limit' if got['stopped'] else ''))
        from garagesystem.reminders import send_reminders
        sent = send_reminders()
        if sent['skipped']:
            print(f"==> Reminder emails not sent: {sent['skipped']}")
        else:
            print(f"==> Reminder emails: {sent['emails']} sent covering {sent['items']} item(s), {sent['failed']} failed")
        failed += sent['failed']
        from garagesystem import push
        pushed = push.send_due()
        if pushed['skipped']:
            if push.configured():
                print(f"==> Notifications not sent: {pushed['skipped']}")
        else:
            print(f"==> Notifications: {pushed['sent']} sent to {pushed['people']} person(s), {pushed['failed']} failed")
        failed += pushed['failed']
        if failed:
            raise SystemExit(1)

    @app.cli.command('collect-reports')
    def collect_reports():
        """Fetch the history checks the provider was still preparing, and
        tell whoever ordered each one (garagesystem/collect.py). For cron,
        every two minutes. Says nothing when there was nothing to do.
        Looks first at the payments in the app that nobody came back about."""
        from garagesystem import collect, payments
        settled = payments.sweep()
        if settled:
            print(f'{collect.datetime.utcnow():%Y-%m-%d %H:%M} {settled} payments in the app settled')
        did = collect.run()
        if any(did.values()):
            print(f'{collect.datetime.utcnow():%Y-%m-%d %H:%M} {collect.said(did)}')

    @app.cli.command('finance-catch-up')
    def finance_catch_up():
        """Read from Stripe what the Finance page counts: the fee on each
        sale, and the payments taken for memberships. The nightly job does
        this; run it by hand to fill in the past."""
        from garagesystem import finance
        fees, taken = finance.catch_up(limit=1000)
        print(f'==> Finance: {fees} Stripe fee(s) read, {taken} new membership payment(s)')

    @app.cli.command('apple-report')
    @click.option('--dry-run', is_flag=True, help='Show what would be sent, and send nothing.')
    def apple_report(dry_run):
        """Tell Apple of what was sold in the phone app (garagesystem/apple.py).
        The nightly job does this."""
        from garagesystem import apple
        if dry_run:
            print(apple.preview())
            return
        told = apple.run()
        print(f"==> Apple: {told['made']} new line(s), {told['sent']} report(s) sent, {told['refused']} refused, of {told['due']} due"
              + (f"; not sent: {told['skipped']}" if 'skipped' in told else ''))

    @app.cli.command('purge-stale')
    def purge_stale():
        """Remove accounts that never confirmed their email and lookup records
        past their keep-by date, as the privacy policy promises. Also runs
        whenever someone signs up; schedule it daily as well."""
        from garagesystem.account import purge_stale_data
        accounts, lookups = purge_stale_data()
        print(f'==> Removed {accounts} unconfirmed account(s) and {lookups} old lookup record(s)')

    return app
