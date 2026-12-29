# Too Many Cars

The app behind toomanycars.ie (domain not yet pointed here). It began as a single-owner app called Garage System, which is
why the package, repository and server paths still use that name.

A Flask app for tracking cars, service history, mileage, NCT tests and running
costs. Live at <https://garage-system.georgeoc.com>.

## Local development

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt     # Windows: venv\Scripts\pip
export FLASK_APP=run.py
venv/bin/flask db upgrade                    # create/upgrade the local DB
venv/bin/python run.py                       # http://localhost:8080
```

On Windows, `start.ps1` runs the app from a `.venv` in the repo root.

### Configuration

Settings are read from `instance/config.json` (gitignored), falling back to
environment variables for some keys. With no config, the app uses a SQLite
database at `instance/garage.db` and a development secret key.

| Key | Purpose |
| --- | --- |
| `SECRET_KEY` | Flask session/cookie signing. **Must** be set outside development: the fallback is public, so the app refuses to start with it unless `SYSTEM` is `DEVELOPMENT` |
| `SQLALCHEMY_DATABASE_URI` | Database URL (env: `DATABASE_URL`); defaults to SQLite |
| `UPLOAD_DIR` | Where uploaded files are kept (env: `UPLOAD_DIR`); defaults to `instance/uploads/` |
| `SYSTEM` | Environment name, defaults to `DEVELOPMENT`; e.g. `PRODUCTION` (also the Sentry environment) |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT` | Error reporting (optional) |
| `REDIS_URL` | Redis for the RQ task queue (optional) |
| `VEHICLE_LOOKUP_PROVIDER` | `regcheck` or `vehicledataglobal` |
| `APP_NAME` | Name shown in the header, page titles and emails (default `Too Many Cars`) |
| `APP_TAGLINE` | Short line used in the front page's link preview |
| `CANONICAL_HOST` | The one hostname to serve, e.g. `toomanycars.ie`; any other is redirected to it |
| `SESSION_TYPE` | `redis` (default outside development) or `filesystem` |
| `SENTRY_TRACES_SAMPLE_RATE` | Share of requests Sentry times (default 0.05) |
| `BACKUP_DIR`, `BACKUP_KEEP` | Where `scripts/backup.py` writes and how many it keeps (default `~/backups/garage-system`, 14) |
| `R2_ENDPOINT`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | Optional off-site copy of each backup |
| `LEGAL_OPERATOR` | Person or company that runs the site, named in the privacy policy and terms |
| `LEGAL_CONTACT_EMAIL` | Contact address for privacy requests |
| `LEGAL_ADDRESS` | Optional postal address shown in the policy |
| `LEGAL_HOSTING` | Hosting company named in the policy, e.g. `Hetzner (Germany)` |
| `LEGAL_EMAIL_PROVIDER` | Email delivery company named in the policy |
| `LEGAL_UPDATED` | "Last updated" date shown on both pages |
| `VEHICLE_LOOKUPS_PER_MONTH` | Paid lookups each account may make in any 30 days (default 3; administrators aren't limited) |
| `VEHICLE_LOOKUP_CACHE_DAYS` | How long a lookup result is reused for the same registration (default 180) |
| `VEHICLE_LOOKUP_USERNAME` | regcheck.org.uk username (optional) |
| `VEHICLE_LOOKUP_PROVIDER` | `regcheck` (default), `oneauto` or `vehicledataglobal` |
| `ONEAUTOAPI_API_KEY` | One Auto API key, for the `oneauto` provider (adds colour and NCT due date) |
| `ONEAUTOAPI_BASE_URL` | Defaults to the live API; `https://sandbox.oneautoapi.com` is free and always returns the same made-up car |
| `STRIPE_SECRET_KEY` | Stripe's secret key, for selling reports by card. With a test key (`sk_test_...`) only administrators can pay; see `garagesystem/payments.py` |
| `STRIPE_WEBHOOK_SECRET` | Signing secret (`whsec_...`) of the Stripe webhook pointed at `/stripe/webhook`, sending `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.expired`, `payment_intent.succeeded` and `charge.refunded` |
| `STRIPE_LIVE_PUBLISHABLE_KEY`, `STRIPE_TEST_PUBLISHABLE_KEY` | Stripe's publishable keys (`pk_live_...`, `pk_test_...`; not secret). Both are in `config.py` already. Each must be from the same Stripe account or sandbox as that side's secret key. With one set, the phone app takes cards on its own form for that side; without, it opens Stripe's page |
| `REPORT_SALES_OPEN` | `true` lets everyone buy reports by card (needs live Stripe keys). Also a switch on the Admin page |
| `MEMBERSHIPS_OPEN` | `true` lets everyone buy a membership (needs live Stripe keys). Also a switch on the Admin page. The webhook should also send `customer.subscription.created`, `customer.subscription.updated` and `customer.subscription.deleted` |
| `PLAN_EXTRAS_ON` | `true` has the nightly job fetch what each paid plan includes for its cars: the maker's service schedule once, the NCT date and a valuation every so often (`garagesystem/extras.py`). Each fetch costs the site money. Also a switch on the Admin page. |
| `PLAN_EXTRAS_DAILY_CAP_EUR` | The most that fetching may cost in a day (default 5). |
| `CAR_REPORTS_ENABLED` | `true` by default. Paid reports on a car (valuation, service schedule, dealer history, build sheet, history check) bought one at a time from One Auto API. Only administrators can order until the site takes payments |
| `CAR_REPORTS_DAILY_CAP_EUR` | The most the whole site may spend on reports in a day. Default 20 |
| `VEHICLEDATAGLOBAL_API_KEY`, `_ENDPOINT`, `_PACKAGE` | VehicleDataGlobal lookup (optional) |
| `REGISTRATION_OPEN` | `true` to let the public sign up. Off by default; see **Accounts and sign-up** |
| `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY` | Cloudflare Turnstile bot check on the sign-up form |
| `MAIL_BACKEND` | `smtp`, `graph` or `console`. Unset: SMTP if `SMTP_HOST` is set, else Graph if `MSGRAPH_SENDER` is set, else logged only |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` | Any transactional email provider's SMTP details |
| `MSGRAPH_TENANT_ID`, `_CLIENT_ID`, `_CLIENT_SECRET`, `MSGRAPH_SENDER` | Send email from a Microsoft 365 mailbox via Graph |
| `RATELIMIT_STORAGE_URI` | Where rate-limit counters live. Defaults to `REDIS_URL` outside development |

## Features beyond the basics

- **Whiteboard** (`/board`): the garage's job list, written on a whiteboard. Tick a
  job off, or open it for its details, parts and status. Overdue jobs are listed
  first. Reminders are added automatically when the next service, the NCT, motor
  tax, insurance or a maintenance schedule item is due within 30 days or 1,000 km,
  or when shelf stock runs low (`garagesystem/board/utils.py`). A finished car job
  can be logged as a service event, prefilled from the job, with its parts turned
  into line items. Each car page shows that car's jobs in a read-only mini board.
- **Maintenance schedule** (per car, **Schedule** tab): items with their own km and/or month interval.
  Tick an item on an event to reset it. Every car has a **Service** item, which sets the service
  interval and drives Next Service Due; Service events count towards it automatically.
- **Motor tax and insurance renewals**: Tax and Insurance events have a "valid until"
  date, shown on the car's Insights panel.
- **Fuel log** (per car, **Fuel** tab, or **Log fill-up** at the top of the car page): fill-ups give L/100km (full tank to full tank) and fuel's
  share of the running cost per km. Odometer readings also go into the mileage log.
- **Full history PDF** (car page, **⋯ → History PDF**): every event, NCT record,
  schedule and mileage history, with the uploaded NCT certificates (and optionally
  invoices) appended.
- **Shelf** (`/shelf`): parts and consumables in stock. Pick one when adding a line
  item and its quantity is taken off the shelf. Removing the line item puts it back.

## Garages (who owns what)

Cars, shelf items and whiteboard cards belong to a **garage** (`garage_id`), and a
user reaches them through their membership of it. Everything else is owned through
one of those: an event through its car, a part through its card.

Routes must not use `Car.query`, `StockItem.query`, `Task.query` or
`db.session.get(...)` for these. Use the helpers in `garagesystem/tenancy.py`
(`cars_query()`, `get_car_or_404()`, `get_event_or_404()` and so on), which only
return the logged-in user's garage's rows and report anyone else's as 404.
`tests/test_tenancy.py` tries every route in the app against another garage's
data, so a new route that takes an id is checked automatically.

Sign-up is still closed: the first account created is the site administrator
(the only one who can open **Settings**), and gets its own garage.

## Accounts and sign-up

Sign-up is **closed** unless `REGISTRATION_OPEN` is `true` in `instance/config.json`.
Even then it only opens when email can actually be sent and, outside development,
the Turnstile keys are set; otherwise it stays closed and logs why. On an empty
site the first account can always be created: it is the administrator.

- A new account gets its own garage and must confirm its email (link valid 2 days)
  before it can log in. Logging in unconfirmed sends the link again.
- Signing up with an address that already has an account shows the same page as a
  new sign-up, and emails the owner instead, so the form can't be used to find out
  who has an account.
- People sign up with first name, last name and email, and log in with the email.
  There is no username. Names can be changed on the Account page.
- Changing a password, by reset link or on the Account page, emails the owner to
  say so, with a link to reset it if it wasn't them.
- Rate limits (`garagesystem/users/routes.py`): login 10 a minute per visitor and
  10 per 15 minutes per account, sign-up 5 an hour, password reset 5 an hour. The
  visitor is identified by Cloudflare's `CF-Connecting-IP` header, which is
  trustworthy because nginx only accepts connections from Cloudflare.
- All email goes through `garagesystem/mail.py`, so changing provider is a config change.

## Hosting

See [docs/hosting.md](docs/hosting.md): how the site runs, moving it to
`toomanycars.ie`, scheduled jobs, backups and restoring.

## Front page and name

`/` shows the dashboard to someone logged in and a public page
(`templates/landing.html`) to everyone else. Its sign-up button only appears once
sign-up is open. The name comes from `APP_NAME`, and the logo and browser-tab
icon are `static/logo.svg`.

## Privacy

- `/privacy` and `/terms` are public and linked from every page's footer. They state
  facts taken from the configuration (who runs the site, lookup provider, how long
  lookups are kept, whether Sentry is on), so set the `LEGAL_*` values below.
  Sign-up stays closed until `LEGAL_OPERATOR` and `LEGAL_CONTACT_EMAIL` are set.
- **Account page** (`/account`): change password, download everything as a zip
  (`data.json` plus uploaded files), and delete the account.
- Deleting an account removes its garage, cars, history, shelf, whiteboard and
  uploaded files, unless the garage has other members, who then keep it. The only
  administrator can't delete themselves.
- `flask purge-stale` removes accounts that never confirmed their email (after 7
  days) and lookup records older than `VEHICLE_LOOKUP_CACHE_DAYS`. It also runs on
  each sign-up; schedule it daily as well.
- The text in `templates/legal/` is a plain-language draft, not legal advice.
  If what is stored or who it is shared with changes, change the policy too.
  See `garagesystem/account.py`.

## Reminder emails

`flask nightly` (run by cron) emails each garage member about what has newly
come due on their cars: servicing, NCT, motor tax, insurance and schedule items.
The rules are the whiteboard's own (`car_due_specs`), so the two never disagree.

- One email per person per night, listing everything new.
- Each thing is mentioned at most twice: when it's coming up, and when it goes
  overdue. Renewing or logging it starts a new cycle. What was sent is kept in
  `reminder_sent`.
- A reminder dismissed or finished on the whiteboard isn't emailed. Low shelf
  stock stays on the whiteboard only.
- People turn them off on the Account page or with the link in every email
  (`/reminders/off/<token>`, no login needed).
- Nothing is sent unless an email provider is configured and the site knows its
  own address: `CANONICAL_HOST`, or `SITE_URL` to override. `"REMINDER_EMAILS": false`
  in `instance/config.json` switches them off for everyone.

Code: `garagesystem/reminders.py`. Tests: `tests/test_reminders.py`.

## History checks that take a while

The provider can answer a history check before it has finished it, and deletes
the finished answer 24 hours after the order. `flask collect-reports` (run by
cron every two minutes, see `docs/hosting.md`) goes back for it: at every run for
20 minutes, every 10 minutes up to two hours, then hourly.

- When it is ready, whoever ordered it gets a notification on their phone and an
  email with a link to it. If it was finished while they had its page open, neither.
- When it can't be had, or isn't finished in time, the payment is refunded (or the
  free one given back) and they are told that.
- Being unable to reach the provider is not a failure: it is asked again.

Code: `garagesystem/collect.py`. Tests: `tests/test_collect.py`.

## Being found (search engines and link previews)

`garagesystem/seo.py` decides what search engines see:

- The public pages (front page, sign-up when open, login, privacy, terms) get a
  canonical address, a description and share tags, and are listed in `/sitemap.xml`.
  Add a new public page to `PUBLIC_PAGES` and `listed_endpoints()`.
- Every other page carries `<meta name="robots" content="noindex">`, and
  `/robots.txt` allows only the public pages.
- The front page also carries structured data (a free web application) and the
  share image `static/share.png` (1200x630, shown when a link is posted).
- `"GOOGLE_SITE_VERIFICATION"` in `instance/config.json` adds Search Console's
  verification tag.

## Analytics and cookie consent

Google Analytics 4 is off until `GA_MEASUREMENT_ID` (`G-XXXXXXXXXX`) is set in
`instance/config.json`. With it set:

- Every page shows a cookie banner (`static/consent.js`) until the visitor picks
  "Allow analytics" or "No thanks". Google's script is only added to the page after
  a yes. The answer is kept for six months in a `cookie_consent` cookie, and the
  footer's "Cookie settings" link reopens the banner. Saying no removes the `_ga` cookies.
- A browser sending the Global Privacy Control signal isn't asked and isn't measured.
- Google is told the route's pattern (`/cars/<int:car_id>`), not the real address,
  plus `utm_*` tags and the referrer only when it's another site.
- Pages reached by a secret link (password reset, email confirmation, reminder
  unsubscribe) are never measured: see `UNMEASURED_ENDPOINTS` in `garagesystem/analytics.py`.
  Add any new token-in-the-address route there.
- The privacy policy's cookie and "who else is involved" sections switch wording
  automatically.

## Registration lookups

The lookup providers charge per call, so each account gets
`VEHICLE_LOOKUPS_PER_MONTH` of them in any 30 days; after that the add-car form is
filled in by hand, with year and county still worked out from the plate.
Every call is recorded in `vehicle_lookup`, and a registration already looked up
in the last `VEHICLE_LOOKUP_CACHE_DAYS` is answered from that record at no cost.
A call the provider didn't answer (timeout, outage) isn't taken off the allowance.
See `garagesystem/cars/lookup.py`.

## Uploads

Invoices, NCT certificates and car photos are stored under `UPLOAD_DIR`
(default `instance/uploads/`), in `<garage id>/<kind>/`. They are deliberately
not under `static/`: the only way to read one is a route that has checked the
garage (`/cars/<id>/photo`, `/events/<id>/invoice`, `/events/<id>/nct-cert`).
`garagesystem/uploads.py` does the saving, serving and deleting, and checks an
upload by its content rather than its name. Requests over 5 MB are refused
(`MAX_CONTENT_LENGTH`, matching nginx).

`flask move-uploads` moves files saved under `static/` before this change. The
deploy runs it. Back up `instance/uploads/` along with the database.

## Tests

```bash
venv/bin/pip install pytest
venv/bin/python -m pytest
```

Tests run against an in-memory SQLite database and don't touch `instance/`.

## Database migrations

Schema changes are managed with Flask-Migrate (Alembic), and the migration
scripts in `migrations/versions/` are committed to the repo. The history starts
from a single baseline revision (`ebc449beb634`) describing the schema as of
November 2026.

**When you change a model in `garagesystem/models.py`:**

```bash
export FLASK_APP=run.py
venv/bin/flask db upgrade                       # bring your local DB to head first
venv/bin/flask db migrate -m "describe the change"
# review the generated file in migrations/versions/ — autogenerate isn't perfect
venv/bin/flask db upgrade                       # apply it locally and test
venv/bin/flask db check                         # should say "No new upgrade operations detected"
```

Commit the model change and the migration file together. The deploy applies the
migration to production automatically (see below).

Notes:

- Migrations run in batch mode (`render_as_batch=True`) because SQLite can't
  `ALTER` most column changes in place. Batch mode recreates the table instead,
  so new non-nullable columns need a `server_default`.
- Never edit a migration that has already been deployed. Write a new one.
- Don't run `flask db migrate` on the server. Migrations are generated in
  development and committed.

## Deployment

Production runs on a Hetzner server behind Cloudflare:
nginx (`nginx.conf`) proxies to gunicorn on port 8007, managed by supervisor
(`supervisor.conf`). The app lives in `/home/george/garage-system/garage-system`.
The repo copies of the nginx and supervisor configs are for reference only. The
deploy doesn't install them.

### How a deploy works

Every push to `master` runs the **Deploy** GitHub Actions workflow
(`.github/workflows/deploy.yml`). You can also start it by hand from the Actions
tab (**Run workflow**). The workflow SSHes into the server and runs `deploy.sh`
from the server's checkout. The deploy key is locked to that script, so it
can't be used for anything else (see [One-time server setup](#one-time-server-setup-already-done)).
`deploy.sh`:

1. **Fast-forwards** the server checkout to `origin/master`. If the server has
   local commits or has otherwise diverged, the deploy stops here without
   changing anything. If the pull changed `deploy.sh` itself, the new version is
   re-run, so changes to the deploy script take effect in the same deploy.
2. **Installs dependencies**, but only if `requirements.txt` changed.
3. **Pre-flight check:** builds the app with the new code and confirms
   `SECRET_KEY` isn't the development default. If this fails (import error, bad
   config, default key), the deploy stops before touching the database or
   restarting, so the running app keeps serving the old code.
4. **Migrates the database** if its revision differs from the migration head. It
   first snapshots the SQLite DB with `scripts/backup_db.py`, then runs
   `flask db upgrade`. If the DB is already at head, this step is skipped.
5. **Restarts** the app with `supervisorctl restart garage-system`.
6. **Health-checks** that the app answers on `localhost:8007`. If it doesn't, the
   run fails and prints supervisor status and the end of the error log.

Deploys don't overlap: a push made while a deploy is running waits for it to
finish. To push without deploying, put `[skip ci]` in the commit message.

### Rules

- **Make all changes through GitHub.** Don't commit or edit tracked files on the
  server, because the next deploy will refuse to fast-forward. If that happens,
  get the change onto `master`, then on the server run
  `git fetch && git reset --hard origin/master`.
- Uploads (`garagesystem/static/{car_images,invoices,nct_certs}/`), `instance/`
  (config, DB, backups) and `flask_session/` are gitignored, so deploys never
  touch them.

### Database backups

`scripts/backup_db.py [label]` snapshots the SQLite database to
`instance/backups/garage-<timestamp>[-label].db` using SQLite's online backup
API, so it's safe to run while the app is up. It keeps the newest 20 snapshots.
Deploys run it automatically before applying migrations. To run it by hand:

```bash
cd ~/garage-system/garage-system
venv/bin/python scripts/backup_db.py manual
```

To restore a backup, stop the app, copy the snapshot over `instance/garage.db`,
and start the app again:

```bash
sudo supervisorctl stop garage-system
cp instance/backups/garage-<timestamp>.db instance/garage.db
sudo supervisorctl start garage-system
```

If the restored snapshot is from before a migration, also roll back the code to
the matching commit. Otherwise the next deploy will re-apply the migration.

### One-time server setup (already done)

For reference, in case the server is rebuilt:

- **SSH deploy key:** an ed25519 key whose public half is in
  `~george/.ssh/authorized_keys`, locked to the deploy script:

  ```
  command="/home/george/garage-system/garage-system/deploy.sh",restrict ssh-ed25519 AAAA... github-actions-deploy
  ```

  `command=` makes every login with this key run `deploy.sh`, whatever command
  was requested. `restrict` turns off port forwarding, agent forwarding, X11 and
  terminals. When this is in place, the deploy log shows
  `Running as locked-down deploy key`. The private half lives only in the
  GitHub secret.
- **Sudoers:** `/etc/sudoers.d/garage-deploy` lets `george` run
  `supervisorctl restart garage-system` and `supervisorctl status garage-system`
  without a password.
- **Git access:** the server checkout can `git fetch` from GitHub without
  prompting.
- **GitHub Actions secrets:**

  | Secret | Value |
  | --- | --- |
  | `SSH_HOST` | Server's public IPv4 address (not the Cloudflare IP) |
  | `SSH_USER` | `george` |
  | `SSH_PRIVATE_KEY` | Private half of the deploy key |
  | `SSH_KNOWN_HOSTS` | Output of `ssh-keyscan -t ed25519 <host>` with the IPv4 address |

- **Database:** a database from before migrations were tracked was moved onto
  the baseline with `flask db stamp --purge head`, then confirmed with
  `flask db check`. A brand-new database just needs `flask db upgrade`.
