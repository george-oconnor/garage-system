import os
import json

_pkg_dir = os.path.dirname(os.path.abspath(__file__))
_instance_dir = os.path.join(_pkg_dir, '..', 'instance')
_config_path = os.path.join(_instance_dir, 'config.json')

_config = {}
if os.path.exists(_config_path):
    with open(_config_path) as _f:
        _config = json.load(_f)


# Fallback for local development only. This repo is public, so anyone can
# read this value — create_app() refuses to use it outside DEVELOPMENT.
DEV_SECRET_KEY = 'dev-secret-key-please-change'


class Config:
    SECRET_KEY = _config.get('SECRET_KEY') or os.environ.get('SECRET_KEY') or DEV_SECRET_KEY

    _db_path = os.path.abspath(os.path.join(_instance_dir, 'garage.db'))
    SQLALCHEMY_DATABASE_URI = (
        _config.get('SQLALCHEMY_DATABASE_URI')
        or os.environ.get('DATABASE_URL')
        or f'sqlite:///{_db_path}'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    SYSTEM = _config.get('SYSTEM') or os.environ.get('SYSTEM') or 'DEVELOPMENT'

    SENTRY_DSN = _config.get('SENTRY_DSN') or os.environ.get('SENTRY_DSN') or ''
    SENTRY_ENVIRONMENT = _config.get('SENTRY_ENVIRONMENT') or SYSTEM
    # Share of requests Sentry records timings for. Errors are always reported.
    SENTRY_TRACES_SAMPLE_RATE = float(_config.get('SENTRY_TRACES_SAMPLE_RATE', 0.05))
    SENTRY_PROFILES_SAMPLE_RATE = float(_config.get('SENTRY_PROFILES_SAMPLE_RATE', 0.0))

    # Nightly backups (scripts/backup.py): where they go on this server, how
    # many to keep, and optionally a Cloudflare R2 bucket for an off-site copy.
    BACKUP_DIR = _config.get('BACKUP_DIR') or os.path.expanduser('~/backups/garage-system')
    BACKUP_KEEP = int(_config.get('BACKUP_KEEP', 14))
    BACKUP_KEEP_OFFSITE = int(_config.get('BACKUP_KEEP_OFFSITE', 30))
    R2_ENDPOINT = _config.get('R2_ENDPOINT') or ''
    R2_BUCKET = _config.get('R2_BUCKET') or ''
    R2_ACCESS_KEY_ID = _config.get('R2_ACCESS_KEY_ID') or ''
    R2_SECRET_ACCESS_KEY = _config.get('R2_SECRET_ACCESS_KEY') or ''

    # The one hostname the site should be reached at, e.g. "toomanycars.ie".
    # Requests for any other name (www, the old address) are redirected to it.
    CANONICAL_HOST = (_config.get('CANONICAL_HOST') or os.environ.get('CANONICAL_HOST') or '').strip().lower()

    # CSRF tokens stay valid for the whole login session rather than the default
    # hour, so a page left open (the whiteboard on a garage tablet) still works.
    # They're still tied to the session, so they can't be reused after it ends.
    WTF_CSRF_TIME_LIMIT = None

    # Login sessions: Redis in production (they expire by themselves there),
    # files on disk in development and tests.
    SESSION_TYPE = _config.get('SESSION_TYPE') or ('filesystem' if SYSTEM == 'DEVELOPMENT' else 'redis')
    SESSION_FILE_DIR = os.path.join(_pkg_dir, '..', 'flask_session')
    SESSION_KEY_PREFIX = 'garagesystem:session:'

    REDIS_URL = _config.get('REDIS_URL') or os.environ.get('REDIS_URL') or 'redis://localhost:6379'

    # Optional: regcheck.org.uk vehicle lookup (Irish plates).
    # Sign up at regcheck.org.uk — your registered username is the credential.
    # The app works fine without this; the free plate parser still runs.
    VEHICLE_LOOKUP_USERNAME = _config.get('VEHICLE_LOOKUP_USERNAME') or ''

    # Optional: VehicleDataGlobal API (vehicledataglobal.com) — alternative provider.
    # Requires an API key and the ROI endpoint/package name.
    VEHICLEDATAGLOBAL_API_KEY = _config.get('VEHICLEDATAGLOBAL_API_KEY') or ''
    VEHICLEDATAGLOBAL_ENDPOINT = (
        _config.get('VEHICLEDATAGLOBAL_ENDPOINT')
        or 'https://uk.api.vehicledataglobal.com/r2/lookup'
    )
    VEHICLEDATAGLOBAL_PACKAGE = _config.get('VEHICLEDATAGLOBAL_PACKAGE') or 'ROIVehicleDetails'

    # Optional: One Auto API (oneautoapi.com), Cartell's Irish data: adds colour
    # and the NCT due date. Set VEHICLE_LOOKUP_PROVIDER to 'oneauto' to use it.
    # Point ONEAUTOAPI_BASE_URL at https://sandbox.oneautoapi.com to try it for
    # free; the sandbox answers every registration with the same made-up car.
    ONEAUTOAPI_API_KEY = _config.get('ONEAUTOAPI_API_KEY') or ''
    # Paid reports on a car (valuation, service schedule, history check...),
    # bought one at a time from One Auto API. Until the site takes payments
    # only administrators can order them. The cap is on what the whole site
    # may spend with the provider in one day.
    CAR_REPORTS_ENABLED = bool(_config.get('CAR_REPORTS_ENABLED', True))
    CAR_REPORTS_DAILY_CAP_EUR = float(_config.get('CAR_REPORTS_DAILY_CAP_EUR', 20))
    ONEAUTOAPI_BASE_URL = _config.get('ONEAUTOAPI_BASE_URL') or 'https://api.oneautoapi.com'

    # Paid lookups each account may make in any 30 days (administrators aren't
    # limited), and how long a result is reused for the same registration.
    VEHICLE_LOOKUPS_PER_MONTH = int(_config.get('VEHICLE_LOOKUPS_PER_MONTH', 3))
    # Apply the membership tiers' limits (garagesystem/tiers.py). Off, every
    # garage behaves as it did before tiers; the pricing page shows only to
    # administrators.
    TIERS_ENFORCED = bool(_config.get('TIERS_ENFORCED', False))
    # Stripe's secret key. Blank = tiers and reports can't be paid for yet.
    STRIPE_SECRET_KEY = _config.get('STRIPE_SECRET_KEY') or ''
    # Signs Stripe's calls to /stripe/webhook (whsec_...).
    STRIPE_WEBHOOK_SECRET = _config.get('STRIPE_WEBHOOK_SECRET') or ''
    # The same two, named for the side of Stripe they belong to, so the site
    # can hold both at once. The pair above still counts, as whichever side
    # its key says it is. See garagesystem/payments.py.
    STRIPE_LIVE_SECRET_KEY = _config.get('STRIPE_LIVE_SECRET_KEY') or ''
    STRIPE_LIVE_WEBHOOK_SECRET = _config.get('STRIPE_LIVE_WEBHOOK_SECRET') or ''
    STRIPE_TEST_SECRET_KEY = _config.get('STRIPE_TEST_SECRET_KEY') or ''
    STRIPE_TEST_WEBHOOK_SECRET = _config.get('STRIPE_TEST_WEBHOOK_SECRET') or ''
    # Not secret (pk_live_..., pk_test_...). With one set, the phone app takes
    # cards on its own form for that side; without, it opens Stripe's page.
    # These are the site's own, public by design; one in the file is used in its place.
    STRIPE_LIVE_PUBLISHABLE_KEY = _config.get('STRIPE_LIVE_PUBLISHABLE_KEY') or (
        'pk_live_51UqFbpGVdYgpIdcQaFoVuWLS8XAGohli81GkWY0AqpUYXJEA8Uf637dFWdut9yzJ53KgtUYnA6rcsdkqvYDWOHTg00Gjqltzv1')
    STRIPE_TEST_PUBLISHABLE_KEY = _config.get('STRIPE_TEST_PUBLISHABLE_KEY') or (
        'pk_test_51UqFc6GbrdG7mMimqGVXEffT2guQLV7dCjnZuRs7hZDDDKQyRIuFwRVOHeInJlJ4inhf2ADrhQhDex3AQCmB5NCA00awVTXXEO')
    # The phone app. Sales made in it are reported to Apple (garagesystem/apple.py)
    # with an In-App Purchase key from App Store Connect: its issuer, its id and
    # where its .p8 file is (a path, inside instance/ unless it starts with /).
    APPLE_BUNDLE_ID = _config.get('APPLE_BUNDLE_ID') or ''
    APPLE_ISSUER_ID = _config.get('APPLE_ISSUER_ID') or ''
    APPLE_KEY_ID = _config.get('APPLE_KEY_ID') or ''
    APPLE_KEY_FILE = _config.get('APPLE_KEY_FILE') or ''
    # Notifications to the app (garagesystem/push.py) are signed with a push key
    # from the developer account: the team's id, the key's id and its .p8 file.
    APPLE_TEAM_ID = _config.get('APPLE_TEAM_ID') or ''
    APPLE_PUSH_KEY_ID = _config.get('APPLE_PUSH_KEY_ID') or ''
    APPLE_PUSH_KEY_FILE = _config.get('APPLE_PUSH_KEY_FILE') or ''
    # What Apple keeps of a sale made in the app: 10% in its Small Business Program, 20% outside it.
    APPLE_COMMISSION_PERCENT = float(_config.get('APPLE_COMMISSION_PERCENT', 10))
    # With both sets of keys: administrators pay with test cards. Everyone
    # else stays on the live keys.
    STRIPE_TEST_MODE = bool(_config.get('STRIPE_TEST_MODE', False))
    # Whether people other than administrators can buy reports by card.
    # Needs Stripe's live keys: see garagesystem/payments.py.
    REPORT_SALES_OPEN = bool(_config.get('REPORT_SALES_OPEN', False))
    # The same for memberships: garagesystem/memberships.py.
    MEMBERSHIPS_OPEN = bool(_config.get('MEMBERSHIPS_OPEN', False))
    # Fetch what each paid plan includes for its cars, nightly (garagesystem/extras.py).
    # Every fetch costs the site money, so it is off until switched on, and has a daily limit.
    PLAN_EXTRAS_ON = bool(_config.get('PLAN_EXTRAS_ON', False))
    PLAN_EXTRAS_DAILY_CAP_EUR = float(_config.get('PLAN_EXTRAS_DAILY_CAP_EUR', 5))
    # Paid lookups the site makes in a day for visitors using the plate box
    # on the home page, before they have an account. 0 takes the box away.
    VISITOR_LOOKUPS_PER_DAY = int(_config.get('VISITOR_LOOKUPS_PER_DAY', 50))
    # Stock photos of cars from One Auto's image service, 18c each, shown for
    # seven days (garagesystem/cars/photos.py). How many the site may fetch
    # in a day; 0 is off.
    STOCK_PHOTOS_PER_DAY = int(_config.get('STOCK_PHOTOS_PER_DAY', 0))
    # Nightly emails about what's newly due. Links in them point at SITE_URL,
    # or https://CANONICAL_HOST when that is blank.
    # The content of Google Search Console's "HTML tag" verification meta tag.
    GOOGLE_SITE_VERIFICATION = (_config.get('GOOGLE_SITE_VERIFICATION') or '').strip()
    # Google Analytics 4 measurement id ("G-XXXXXXXXXX"). Blank = no Analytics
    # and no cookie banner. Loaded only after the visitor consents.
    GA_MEASUREMENT_ID = (_config.get('GA_MEASUREMENT_ID') or os.environ.get('GA_MEASUREMENT_ID') or '').strip()
    # Where an iPhone is sent to get the app: its App Store page, or a public
    # TestFlight link. Blank = nobody is prompted (garagesystem/inapp.py).
    APP_DOWNLOAD_URL = (_config.get('APP_DOWNLOAD_URL') or '').strip()
    REMINDER_EMAILS = bool(_config.get('REMINDER_EMAILS', True))
    SITE_URL = (_config.get('SITE_URL') or '').strip()
    VEHICLE_LOOKUP_CACHE_DAYS = int(_config.get('VEHICLE_LOOKUP_CACHE_DAYS', 180))

    # Which provider to use: 'regcheck' or 'vehicledataglobal'
    VEHICLE_LOOKUP_PROVIDER = _config.get('VEHICLE_LOOKUP_PROVIDER') or 'regcheck'

    # Microsoft Graph API — used to send password reset emails via an Azure AD
    # app registration (application permission: Mail.Send, admin-consented).
    MSGRAPH_TENANT_ID = _config.get('MSGRAPH_TENANT_ID') or os.environ.get('MSGRAPH_TENANT_ID') or ''
    MSGRAPH_CLIENT_ID = _config.get('MSGRAPH_CLIENT_ID') or os.environ.get('MSGRAPH_CLIENT_ID') or ''
    MSGRAPH_CLIENT_SECRET = _config.get('MSGRAPH_CLIENT_SECRET') or os.environ.get('MSGRAPH_CLIENT_SECRET') or ''
    # Mailbox the reset email is sent from (must be a real mailbox the app registration can send as).
    MSGRAPH_SENDER = _config.get('MSGRAPH_SENDER') or os.environ.get('MSGRAPH_SENDER') or ''

    # Uploaded invoices, NCT certificates and car photos. Outside the static
    # folder on purpose: they're only served through garage-checked routes.
    UPLOAD_DIR = (
        _config.get('UPLOAD_DIR') or os.environ.get('UPLOAD_DIR')
        or os.path.abspath(os.path.join(_instance_dir, 'uploads'))
    )
    # Largest request accepted. Matches client_max_body_size in nginx.conf.
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024

    # ── Accounts ──
    # Public sign-up. Off unless switched on; even then it only opens when
    # email can be sent and (outside development) Turnstile is configured.
    REGISTRATION_OPEN = bool(_config.get('REGISTRATION_OPEN', False))
    # Cloudflare Turnstile, the bot check on the sign-up form.
    TURNSTILE_SITE_KEY = _config.get('TURNSTILE_SITE_KEY') or os.environ.get('TURNSTILE_SITE_KEY') or ''
    TURNSTILE_SECRET_KEY = _config.get('TURNSTILE_SECRET_KEY') or os.environ.get('TURNSTILE_SECRET_KEY') or ''

    # ── Email (see garagesystem/mail.py) ──
    MAIL_BACKEND = _config.get('MAIL_BACKEND') or os.environ.get('MAIL_BACKEND') or ''
    MAIL_FROM = _config.get('MAIL_FROM') or os.environ.get('MAIL_FROM') or ''
    SMTP_HOST = _config.get('SMTP_HOST') or os.environ.get('SMTP_HOST') or ''
    SMTP_PORT = _config.get('SMTP_PORT') or os.environ.get('SMTP_PORT') or 587
    SMTP_USERNAME = _config.get('SMTP_USERNAME') or os.environ.get('SMTP_USERNAME') or ''
    SMTP_PASSWORD = _config.get('SMTP_PASSWORD') or os.environ.get('SMTP_PASSWORD') or ''

    # ── Rate limits (Flask-Limiter) ──
    # Counted in Redis so the gunicorn workers share them; in memory for
    # development and if Redis can't be reached.
    RATELIMIT_STORAGE_URI = (
        _config.get('RATELIMIT_STORAGE_URI')
        or (REDIS_URL if SYSTEM != 'DEVELOPMENT' else 'memory://')
    )
    RATELIMIT_IN_MEMORY_FALLBACK_ENABLED = True
    RATELIMIT_HEADERS_ENABLED = True

    # ── Who runs the site (shown in the privacy policy and terms) ──
    # Sign-up stays closed until LEGAL_OPERATOR and LEGAL_CONTACT_EMAIL are set.
    LEGAL_OPERATOR = _config.get('LEGAL_OPERATOR') or ''            # person or company name
    LEGAL_CONTACT_EMAIL = _config.get('LEGAL_CONTACT_EMAIL') or ''
    LEGAL_ADDRESS = _config.get('LEGAL_ADDRESS') or ''              # optional
    LEGAL_HOSTING = _config.get('LEGAL_HOSTING') or ''              # e.g. "Hetzner (Germany)"
    LEGAL_EMAIL_PROVIDER = _config.get('LEGAL_EMAIL_PROVIDER') or ''  # e.g. "Postmark"
    LEGAL_UPDATED = _config.get('LEGAL_UPDATED') or '25 December 2026'

    APP_NAME = _config.get('APP_NAME') or 'Too Many Cars'
    APP_TAGLINE = _config.get('APP_TAGLINE') or 'Every car you own, in one place'
    CURRENCY_SYMBOL = '€'
    MILEAGE_UNIT = 'km'
