"""Back up the database and the uploaded files. Run nightly from cron.

Each run writes

    garage-YYYYMMDD-HHMMSS.db.gz        a consistent copy of the SQLite database, without the report
                                        answers the site may only hold for a day
    uploads-YYYYMMDD-HHMMSS.tar.gz      every garage's photos, invoices and certs

to BACKUP_DIR (default ~/backups/garage-system), checks the database copy, and
keeps the newest BACKUP_KEEP of each.

If R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are set in
instance/config.json, both files are also uploaded to that Cloudflare R2 bucket
under garage-system/, each upload is checked by size, and the bucket keeps the
newest BACKUP_KEEP_OFFSITE of each. Needs `pip install boto3`.

Exit codes: 0 ok, 1 the local backup failed, 2 the local backup worked but the
off-site copy failed. Failures go to Sentry when SENTRY_DSN is set.

The privacy policy tells people deleted data leaves backups as they're replaced,
so don't raise the keep counts without changing the policy.

    venv/bin/python scripts/backup.py
"""
import gzip
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

OFFSITE_PREFIX = 'garage-system/'
DB_PREFIX, UPLOADS_PREFIX = 'garage-', 'uploads-'
# Report answers the site is licensed to hold for a day at most (the keys of
# KEEP_HOURS in garagesystem/cars/reports.py). A backup outlives that, so the
# copy is made without them.
SHORT_STAY_KINDS = ('build_sheet',)


def leave_out_short_stays(copy):
    """Wipe the short-stay answers from a database copy and reclaim the space,
    so nothing of them is left in the file."""
    marks = ', '.join('?' * len(SHORT_STAY_KINDS))
    try:
        with copy:
            copy.execute(f"UPDATE car_report SET status = 'expired' WHERE status = 'ready' AND kind IN ({marks})",
                         SHORT_STAY_KINDS)
            copy.execute(f'UPDATE car_report SET raw_response = NULL WHERE kind IN ({marks})', SHORT_STAY_KINDS)
    except sqlite3.OperationalError:
        return    # a database from before reports existed
    copy.execute('VACUUM')


def backup_database(db_path, dest, stamp):
    """Copy the live database with SQLite's online backup, check it, gzip it."""
    out = os.path.join(dest, f'{DB_PREFIX}{stamp}.db.gz')
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, 'copy.db')
        src = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        dst = sqlite3.connect(copy)
        try:
            with dst:
                src.backup(dst)
            leave_out_short_stays(dst)
            result = dst.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            dst.close()
            src.close()
        if result != 'ok':
            raise RuntimeError(f'database copy failed its integrity check: {result}')
        with open(copy, 'rb') as f_in, gzip.open(out + '.part', 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
    os.replace(out + '.part', out)
    return out


def backup_uploads(uploads_dir, dest, stamp):
    out = os.path.join(dest, f'{UPLOADS_PREFIX}{stamp}.tar.gz')
    with tarfile.open(out + '.part', 'w:gz') as tar:
        if os.path.isdir(uploads_dir):
            tar.add(uploads_dir, arcname='uploads')
    os.replace(out + '.part', out)
    return out


def prune(dest, prefix, keep):
    files = sorted(f for f in os.listdir(dest) if f.startswith(prefix) and not f.endswith('.part'))
    for old in files[:-keep] if keep > 0 else []:
        os.remove(os.path.join(dest, old))
    return files[-keep:]


def run(db_path, uploads_dir, dest, keep=14, now=None):
    """The local backup. Returns the two files written."""
    os.makedirs(dest, mode=0o700, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).strftime('%Y%m%d-%H%M%S')
    files = [backup_database(db_path, dest, stamp), backup_uploads(uploads_dir, dest, stamp)]
    for f in files:
        os.chmod(f, 0o600)
    prune(dest, DB_PREFIX, keep)
    prune(dest, UPLOADS_PREFIX, keep)
    return files


def offsite_settings(config):
    keys = ('R2_ENDPOINT', 'R2_BUCKET', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY')
    values = {k: getattr(config, k, '') for k in keys}
    return values if all(values.values()) else None


def upload_offsite(settings, files, keep):
    import boto3
    from botocore.config import Config as BotoConfig
    client = boto3.client(
        's3', endpoint_url=settings['R2_ENDPOINT'], region_name='auto',
        aws_access_key_id=settings['R2_ACCESS_KEY_ID'], aws_secret_access_key=settings['R2_SECRET_ACCESS_KEY'],
        config=BotoConfig(retries={'max_attempts': 3}),
    )
    bucket = settings['R2_BUCKET']
    for path in files:
        key = OFFSITE_PREFIX + os.path.basename(path)
        client.upload_file(path, bucket, key)
        if client.head_object(Bucket=bucket, Key=key)['ContentLength'] != os.path.getsize(path):
            raise RuntimeError(f'{key} is a different size in the bucket')
    for prefix in (DB_PREFIX, UPLOADS_PREFIX):
        keys, token = [], None
        while True:
            kwargs = {'Bucket': bucket, 'Prefix': OFFSITE_PREFIX + prefix}
            if token:
                kwargs['ContinuationToken'] = token
            page = client.list_objects_v2(**kwargs)
            keys += [o['Key'] for o in page.get('Contents', [])]
            token = page.get('NextContinuationToken')
            if not token:
                break
        for old in sorted(keys)[:-keep]:
            client.delete_object(Bucket=bucket, Key=old)


def _report(message, config):
    print(f'!! {message}', file=sys.stderr)
    if getattr(config, 'SENTRY_DSN', ''):
        try:
            import sentry_sdk
            sentry_sdk.init(dsn=config.SENTRY_DSN, environment=config.SENTRY_ENVIRONMENT)
            sentry_sdk.capture_message(f'Backup: {message}', level='error')
            sentry_sdk.flush(5)
        except Exception:
            pass


def main():
    from garagesystem.config import Config
    uri = Config.SQLALCHEMY_DATABASE_URI
    if not uri.startswith('sqlite:///'):
        print('==> Database is not SQLite; this script only backs up SQLite')
        return 1
    try:
        files = run(uri[len('sqlite:///'):], Config.UPLOAD_DIR, Config.BACKUP_DIR, keep=Config.BACKUP_KEEP)
    except Exception as exc:
        _report(f'local backup failed: {exc}', Config)
        return 1
    for f in files:
        print(f'==> Wrote {f} ({os.path.getsize(f) // 1024} KB)')
    settings = offsite_settings(Config)
    if not settings:
        print('==> No off-site bucket configured; local copy only')
        return 0
    try:
        upload_offsite(settings, files, Config.BACKUP_KEEP_OFFSITE)
    except Exception as exc:
        _report(f'off-site copy failed: {exc}', Config)
        return 2
    print(f'==> Copied to {settings["R2_BUCKET"]}/{OFFSITE_PREFIX}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
