# Hosting toomanycars.ie

How the site is run, and the steps to move it from `garage-system.georgeoc.com`
to `toomanycars.ie`. The steps marked **sudo** or **Cloudflare** can't be done
by the deploy; everything else arrives with the code.

## How it runs

| Piece | Where |
| --- | --- |
| App | gunicorn on port 8007, run by supervisor (`garage-system`), from this checkout |
| Web server | nginx, which only accepts connections carrying Cloudflare's client certificate |
| Database | SQLite, `instance/garage.db`, in WAL mode so several workers can share it |
| Uploads | `instance/uploads/<garage id>/`, private, served by the app |
| Sessions and rate limits | Redis on this server |
| Deploys | pushing to `master` runs the tests, then `deploy.sh` (backs up, migrates, restarts) |

SQLite is a deliberate choice: one server, small data, and a backup is one file.
If the site outgrows it, set `SQLALCHEMY_DATABASE_URI` to a Postgres address and
move the data; nothing in the code is SQLite-only except `scripts/backup*.py`.

## Moving to toomanycars.ie

1. **Cloudflare.** Add `toomanycars.ie` as a site and point the domain's
   nameservers at Cloudflare (at the registrar).
2. **Cloudflare, DNS.** Add proxied (orange cloud) records for `toomanycars.ie`
   and `www` pointing at this server, the same targets as
   `garage-system.georgeoc.com`.
3. **Cloudflare, SSL/TLS.** Set the mode to *Full (strict)*, turn on
   *Authenticated Origin Pulls*, and create an *Origin Certificate* for
   `toomanycars.ie` and `*.toomanycars.ie`.
4. **sudo.** Save that certificate and key as `/etc/ssl/toomanycars.ie/cert.pem`
   and `key.pem` (key readable by root only).
5. **sudo.** Install the nginx config from `deploy/`:

   ```bash
   sudo cp deploy/nginx-toomanycars-app.conf /etc/nginx/snippets/toomanycars-app.conf
   sudo cp deploy/nginx-toomanycars.conf /etc/nginx/sites-available/toomanycars
   sudo ln -s /etc/nginx/sites-available/toomanycars /etc/nginx/sites-enabled/toomanycars
   sudo rm /etc/nginx/sites-enabled/garage-system
   sudo nginx -t && sudo systemctl reload nginx
   ```

6. Check `https://toomanycars.ie/` loads. Then add to `instance/config.json`:

   ```json
   "CANONICAL_HOST": "toomanycars.ie"
   ```

   and restart (`sudo supervisorctl restart garage-system`). From then on `www`
   and the old address redirect to `https://toomanycars.ie`. Do this last: set
   before the domain works, it would redirect everyone to a dead address.
7. **Turnstile and email.** The Turnstile site key must list `toomanycars.ie`
   as a hostname. Emails link to whichever hostname the request came in on, so
   they follow automatically.

## Close the side door (sudo)

gunicorn currently listens on every network interface (`-b 0.0.0.0:8007`). If
the firewall allows port 8007, the app can be reached directly, skipping
Cloudflare, and a visitor could then fake the `CF-Connecting-IP` header that
the login and sign-up rate limits rely on. In
`/etc/supervisor/conf.d/garage-system.conf` change it to:

```
command=/home/george/garage-system/garage-system/venv/bin/gunicorn -w 3 -b 127.0.0.1:8007 run:app
```

then `sudo supervisorctl reread && sudo supervisorctl update`.

## Scheduled jobs

Add with `crontab -e` (as george):

```
15 3 * * * cd /home/george/garage-system/garage-system && venv/bin/python scripts/backup.py >> /home/george/backups/garage-system/backup.log 2>&1
45 3 * * * cd /home/george/garage-system/garage-system && FLASK_APP=run.py venv/bin/flask nightly >> /var/log/garage-system/nightly.log 2>&1
*/2 * * * * cd /home/george/garage-system/garage-system && FLASK_APP=run.py venv/bin/flask collect-reports >> /var/log/garage-system/reports.log 2>&1
```

- `scripts/backup.py` writes a checked copy of the database and a tarball of
  the uploads to `~/backups/garage-system`, keeping 14 of each.
- `flask nightly` removes what the privacy policy says is removed (accounts
  never confirmed after 7 days, old lookup records), refreshes every
  garage's whiteboard and sends the reminder emails.
- `flask collect-reports` first asks Stripe about payments made on the phone
  app's card form that the app never came back about, and delivers the paid
  ones. Then it goes back for the history checks the provider was
  still preparing when they were ordered, then notifies and emails whoever
  ordered each one. It writes a line only when it did something. The nightly
  job does the same once a night, in case this line is missing.

## Off-site backups

A backup on the same disk doesn't survive losing the server. To copy each
night's backup to a Cloudflare R2 bucket, `venv/bin/pip install boto3` and add
to `instance/config.json`:

```json
"R2_ENDPOINT": "https://<account id>.r2.cloudflarestorage.com",
"R2_BUCKET": "<bucket>",
"R2_ACCESS_KEY_ID": "...",
"R2_SECRET_ACCESS_KEY": "..."
```

Files go under `garage-system/` in the bucket and the newest 30 of each are
kept. The privacy policy says deleted data leaves backups as they are replaced,
so change the policy if you keep them longer. Name the bucket's host in
`LEGAL_HOSTING` or the policy if it differs from the server's.

## Restoring

```bash
sudo supervisorctl stop garage-system
gunzip -c ~/backups/garage-system/garage-<stamp>.db.gz > instance/garage.db
rm -f instance/garage.db-wal instance/garage.db-shm
tar -xzf ~/backups/garage-system/uploads-<stamp>.tar.gz -C instance/
sudo supervisorctl start garage-system
```

## Not done yet

- The live app still runs from the same folder as the git checkout.
