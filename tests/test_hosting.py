"""Hosting: one hostname, robots, the nightly job and backups."""
import gzip
import os
import sqlite3
import sys
import tarfile
from datetime import date, datetime, timedelta

from garagesystem import db as _db
from garagesystem.models import Task, User
from garagesystem.tenancy import create_user_with_garage
from tests.factories import make_car, make_event

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import backup  # noqa: E402
import set_secret  # noqa: E402


def test_other_hostnames_redirect_to_the_canonical_one(app, client):
    app.config['CANONICAL_HOST'] = 'toomanycars.ie'
    anon = app.test_client()
    for host in ('www.toomanycars.ie', 'garage-system.georgeoc.com'):
        r = anon.get('/privacy?x=1', headers={'Host': host})
        assert r.status_code == 301 and r.headers['Location'] == 'https://toomanycars.ie/privacy?x=1', host
    assert anon.get('/', headers={'Host': 'www.toomanycars.ie'}).headers['Location'] == 'https://toomanycars.ie/'
    assert anon.get('/privacy', headers={'Host': 'toomanycars.ie'}).status_code == 200
    assert anon.get('/privacy', headers={'Host': 'TooManyCars.ie:443'}).status_code == 200
    assert anon.get('/privacy').status_code == 200                      # localhost: the deploy check
    # A form post is never bounced (it would lose the form)
    assert anon.post('/login', data={}, headers={'Host': 'www.toomanycars.ie'}).status_code != 301


def test_no_redirect_unless_configured(app):
    assert app.test_client().get('/privacy', headers={'Host': 'anything.example'}).status_code == 200


def test_app_site_association(app):
    """Apple reads this to treat the phone app and the site as one account for
    saved passwords: JSON, at this address, for anyone, with no redirect."""
    anon = app.test_client()
    r = anon.get('/.well-known/apple-app-site-association')
    assert r.status_code == 200 and r.mimetype == 'application/json'
    assert r.get_json() == {'webcredentials': {'apps': ['R24JGBG8AK.com.georgeoc.toomanycars']}}
    assert 'max-age' in r.headers['Cache-Control']
    # The settings win where they are set
    app.config.update(APPLE_TEAM_ID='TEAM123456', APPLE_BUNDLE_ID='ie.example.app')
    assert anon.get('/.well-known/apple-app-site-association').get_json()['webcredentials']['apps'] == [
        'TEAM123456.ie.example.app']
    # On the real host too, and it isn't a page for search engines
    app.config.update(APPLE_TEAM_ID='', APPLE_BUNDLE_ID='', CANONICAL_HOST='toomanycars.ie')
    assert anon.get('/.well-known/apple-app-site-association', headers={'Host': 'toomanycars.ie'}).status_code == 200


def test_robots(app):
    anon = app.test_client()
    assert 'Disallow: /' in anon.get('/robots.txt').get_data(as_text=True)
    app.config['SYSTEM'] = 'PRODUCTION'
    r = anon.get('/robots.txt')
    body = r.get_data(as_text=True)
    assert r.mimetype == 'text/plain' and 'Allow: /$' in body and 'Allow: /privacy' in body and '\nDisallow: /\n' in body
    # The sitemap it names is one a crawler may fetch: Google reads no sitemap that robots.txt keeps it out of.
    assert 'Allow: /sitemap.xml$\n' in body and body.rstrip().endswith('/sitemap.xml')


def test_nightly_refreshes_every_garage_and_purges(app, client):
    other = create_user_with_garage('mary', 'mary@example.com', 'x', verified=True)
    ghost = create_user_with_garage('ghost', 'ghost@example.com', 'x')
    _db.session.flush()
    ghost.date_added = datetime.utcnow() - timedelta(days=30)
    _db.session.commit()
    for reg, gid in (('201D1', 1), ('191C2', other.garage.id)):
        car = make_car(registration=reg, garage_id=gid, year=date.today().year)
        make_event(car, date.today() - timedelta(days=340), 'Tax', expiry_date=date.today() + timedelta(days=10))
    _db.session.commit()
    assert Task.query.count() == 0

    result = app.test_cli_runner().invoke(args=['nightly'])
    assert result.exit_code == 0, result.output
    assert 'Removed 1 unconfirmed account' in result.output
    assert {t.garage_id for t in Task.query} == {1, other.garage.id}      # nobody had to open the site
    assert User.query.filter_by(email='ghost@example.com').count() == 0


def test_backup_writes_a_restorable_copy_and_prunes(tmp_path):
    db_path, uploads, dest = tmp_path / 'live.db', tmp_path / 'uploads', tmp_path / 'backups'
    con = sqlite3.connect(db_path)
    con.execute('create table car (reg text)')
    con.execute("insert into car values ('201D1')")
    con.execute('create table car_report (kind text, status text, raw_response text)')
    con.executemany('insert into car_report values (?, ?, ?)', [
        ('build_sheet', 'ready', 'MYTHICAL BLACK'), ('build_sheet', 'failed', None), ('valuation', 'ready', 'EUR 9000')])
    con.commit()
    con.close()
    (uploads / '1' / 'invoices').mkdir(parents=True)
    (uploads / '1' / 'invoices' / 'invoice_1_a.pdf').write_bytes(b'%PDF-1.4')

    for day in range(1, 5):
        files = backup.run(str(db_path), str(uploads), str(dest), keep=3, now=datetime(2026, 1, day))
    names = sorted(os.listdir(dest))
    assert len(names) == 6 and names[0] == 'garage-20260102-000000.db.gz'      # oldest pruned
    assert oct(os.stat(files[0]).st_mode)[-3:] == '600' and oct(os.stat(dest).st_mode)[-3:] == '700'

    restored = tmp_path / 'restored.db'
    restored.write_bytes(gzip.open(files[0]).read())
    assert sqlite3.connect(restored).execute('select reg from car').fetchall() == [('201D1',)]
    # A build sheet may only be held for a day, so no backup carries one.
    assert sqlite3.connect(restored).execute('select * from car_report order by rowid').fetchall() == [
        ('build_sheet', 'expired', None), ('build_sheet', 'failed', None), ('valuation', 'ready', 'EUR 9000')]
    assert b'MYTHICAL BLACK' not in restored.read_bytes() and b'MYTHICAL BLACK' in db_path.read_bytes()
    from garagesystem.cars import reports
    assert set(backup.SHORT_STAY_KINDS) == set(reports.KEEP_HOURS)
    with tarfile.open(files[1]) as tar:
        assert 'uploads/1/invoices/invoice_1_a.pdf' in tar.getnames()


def test_offsite_only_when_fully_configured():
    class Partial:
        R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY = 'https://x', 'b', 'k', ''
    class Full(Partial):
        R2_SECRET_ACCESS_KEY = 's'
    assert backup.offsite_settings(Partial) is None
    assert backup.offsite_settings(Full)['R2_BUCKET'] == 'b'


def test_a_secret_is_saved_without_being_shown_and_nothing_else_changes(tmp_path):
    import json
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'STRIPE_SECRET_KEY': 'sk_test_old', 'SMTP_PASSWORD': 'p', 'REGISTRATION_OPEN': True}))
    os.chmod(path, 0o600)
    said = []
    assert set_secret.main(['stripe_secret_key'], ask=lambda _: ' sk_live_brandnew\n', path=str(path), out=said.append) == 0
    saved = json.loads(path.read_text())
    assert saved == {'STRIPE_SECRET_KEY': 'sk_live_brandnew', 'SMTP_PASSWORD': 'p', 'REGISTRATION_OPEN': True}
    assert oct(os.stat(path).st_mode)[-3:] == '600'
    assert said == ['STRIPE_SECRET_KEY saved (a live key).'] and 'brandnew' not in said[0]

    # Under the wrong name, empty, or not a setting at all: the file stays as it was.
    for name, value in (('STRIPE_WEBHOOK_SECRET', 'sk_live_brandnew'), ('STRIPE_SECRET_KEY', ''),
                        ('STRIPE_SECRET_KEY', 'sk_live_a b'), ('STRIPE_SECRIT', 'x')):
        said.clear()
        assert set_secret.main([name], ask=lambda _: value, path=str(path), out=said.append) == 1
        assert json.loads(path.read_text()) == saved
        assert len(value) < 4 or value not in said[0]

    # The live key goes in beside the test one, and each name takes only its own kind.
    said.clear()
    assert set_secret.main(['STRIPE_TEST_SECRET_KEY'], ask=lambda _: 'sk_live_brandnew', path=str(path), out=said.append) == 1
    assert set_secret.main(['STRIPE_LIVE_SECRET_KEY'], ask=lambda _: 'sk_test_old', path=str(path), out=said.append) == 1
    assert json.loads(path.read_text()) == saved
    said.clear()
    assert set_secret.main(['STRIPE_LIVE_WEBHOOK_SECRET'], ask=lambda _: 'whsec_abc', path=str(path), out=said.append) == 0
    assert said == ['STRIPE_LIVE_WEBHOOK_SECRET saved (9 characters).']
    assert json.loads(path.read_text()) == {**saved, 'STRIPE_LIVE_WEBHOOK_SECRET': 'whsec_abc'}

    said.clear()
    assert set_secret.main(['SMTP_PASSWORD'], ask=lambda _: 'new-pass', path=str(path), out=said.append) == 0
    assert said == ['SMTP_PASSWORD saved (8 characters). Restart the site for it to take effect.']


def test_no_style_is_named_like_an_advert():
    """Ad blockers hide anything whose class starts "ad-" (a table on the
    valuation page vanished that way), so nothing on the site is named so."""
    import glob
    import re
    root = os.path.join(os.path.dirname(__file__), '..', 'garagesystem')
    files = glob.glob(os.path.join(root, 'templates', '**', '*.html'), recursive=True) + glob.glob(os.path.join(root, 'static', '*.css'))
    assert len(files) > 20
    found = {(os.path.basename(f), m) for f in files for m in re.findall(r'(?<![\w-])ads?-[a-z][\w-]*', open(f).read())}
    assert not found


def test_the_installed_sentry_takes_the_settings_it_is_given(monkeypatch):
    """The tests run without Sentry, so a version that refuses one of these would first be met on the server."""
    import sentry_sdk
    from garagesystem import create_app
    from garagesystem.config import Config
    given = {}
    monkeypatch.setattr(Config, 'SENTRY_DSN', 'https://key@sentry.example/1', raising=False)
    monkeypatch.setattr(sentry_sdk, 'init', lambda **options: given.update(options))
    create_app()
    assert given['dsn'] == 'https://key@sentry.example/1'
    # No address, so nothing can be sent; a setting it doesn't know is a TypeError.
    sentry_sdk.Client(**{**given, 'dsn': None, 'default_integrations': False})
