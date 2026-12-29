"""History checks that weren't ready when they were ordered.

The provider answers an order at once and finishes the finance queries
afterwards, usually within 20 seconds but longer when someone there has to
look. The order itself waits a few seconds; after that this job goes back for
the report until it is ready, and then tells whoever ordered it, on their
phone and by email.

`flask collect-reports` does it, from cron every two minutes (docs/hosting.md).
The nightly job does it too, so a report is still collected if that line is
missing, only later.

One that comes back failed, or that the provider hasn't finished by the time
it throws it away (reports.COLLECT_FOR), is refunded as it would be if its
page were open, and the person is told that instead.
"""
from datetime import datetime, timedelta

from flask import current_app, url_for

from garagesystem import db
from garagesystem.cars import norecord, reports
from garagesystem.mail import send_email
from garagesystem.models import CarReport, Purchase, User

# (while the order is younger than this, ask no more often than this). The
# first is a little under the two minutes between runs, so every run asks.
PACE = ((timedelta(minutes=20), timedelta(minutes=1)),
        (timedelta(hours=2), timedelta(minutes=9)),
        (timedelta(days=2), timedelta(minutes=59)))
# An email that won't go is tried again for this long.
KEEP_TRYING = timedelta(days=1)


def _pause(age):
    return next((pause for limit, pause in PACE if age < limit), PACE[-1][1])


def _take(report, now):
    """Claim this report's turn to be asked for, so two runs at once don't
    both ask. False if it isn't due yet or another run has it."""
    due = db.or_(CarReport.asked_at.is_(None), CarReport.asked_at <= now - _pause(now - report.date_added))
    taken = CarReport.query.filter(CarReport.id == report.id, CarReport.status == 'pending', due).update(
        {'asked_at': now}, synchronize_session=False)
    db.session.commit()
    return bool(taken)


def _claim(report, was, becomes):
    """Move what is still to be sent on by one step. Only one caller can."""
    moved = CarReport.query.filter(CarReport.id == report.id, CarReport.tell == was).update(
        {'tell': becomes}, synchronize_session=False)
    db.session.commit()
    return bool(moved)


def run(now=None):
    """Go back for every unfinished report that is due, then send whatever is
    to be sent. Returns counts: asked, ready, failed, told."""
    now = now or datetime.utcnow()
    did = {'asked': 0, 'ready': 0, 'failed': 0, 'told': 0}
    if reports.configured():
        waiting = CarReport.query.filter(CarReport.status == 'pending', CarReport.kind.in_(reports.COLLECTED))
        for (report_id,) in waiting.order_by(CarReport.id).with_entities(CarReport.id).all():
            try:
                _collect(db.session.get(CarReport, report_id), now, did)
            except Exception:
                db.session.rollback()
                current_app.logger.exception('collect: asking again failed for report %s', report_id)
    for (report_id,) in CarReport.query.filter(CarReport.tell.isnot(None)).with_entities(CarReport.id).all():
        try:
            did['told'] += _tell(db.session.get(CarReport, report_id), now)
        except Exception:
            db.session.rollback()
            current_app.logger.exception('collect: telling of report %s failed', report_id)
    return did


def said(did):
    return f"{did['asked']} asked for, {did['ready']} ready, {did['failed']} failed, {did['told']} told"


def _collect(report, now, did):
    if report is None or not _take(report, now):
        return
    did['asked'] += not reports.too_late(report, now)
    reports.check_again(report, waits=(), tell=True, now=now)
    if report.status == 'ready':
        did['ready'] += 1
        from garagesystem.cars import cartell
        cartell.ensure_page(report)
    elif report.status == 'failed':
        did['failed'] += 1


# ── Telling whoever ordered it ──────────────────────────────

def _words(report, user):
    """(headline, what else there is to say) for how a report came out."""
    name = reports.KINDS[report.kind].name
    if report.status == 'ready':
        return f'Your {name} is ready', ''
    headline = f"Your {name} couldn't be fetched"
    bought = Purchase.query.filter_by(report_id=report.id).first()
    if bought is not None and bought.status in ('refunded', 'refund_due'):
        return headline, norecord.money(bought)
    from garagesystem import vouchers
    if vouchers.held(user, report.kind) is not None:
        return headline, f'Your free {name} is still yours to use.'
    return headline, ''


def _tell(report, now):
    """Send what is still to be sent about this report. True once the email has gone."""
    if report.status == 'failed':
        from garagesystem import payments
        payments.report_failed(report)      # does nothing if it has been done
    user = db.session.get(User, report.user_id) if report.user_id else None
    if user is None or report.status not in ('ready', 'failed'):
        report.tell = None
        db.session.commit()
        return False
    headline, more = _words(report, user)
    if report.tell == 'all' and _claim(report, 'all', 'email'):
        _push(report, user, headline, more)
    if not _claim(report, 'email', None):
        return False
    if report.status == 'ready' and not user.report_emails:
        return False        # one that failed is always emailed: it says what became of their money
    if _email(report, user, headline, more):
        return True
    if report.asked_at is not None and report.asked_at > now - KEEP_TRYING:
        report.tell = 'email'
        db.session.commit()
    else:
        current_app.logger.error('collect: the email about report %s was never sent', report.id)
    return False


def _push(report, user, headline, more):
    from garagesystem import push
    if not user.report_push or not push.configured() or not any(d.push_token for d in user.devices):
        return
    car = report.car
    data = {'car_id': car.id, 'kind': 'report', 'name': reports.KINDS[report.kind].name}
    if report.status == 'ready':        # there is nothing to open in one that failed
        data['report_id'] = report.id
    try:
        with push._client() as client:
            push.to_user(client, user, headline, f'{car.make} {car.model} ({car.registration})' + (f'. {more}' if more else ''), data)
    except push.PushError as e:
        current_app.logger.error(f'push: {e}')


def _email(report, user, headline, more):
    from garagesystem.reminders import site_url
    base_url = site_url()
    if base_url is None:
        current_app.logger.error('collect: no site address is configured (CANONICAL_HOST or SITE_URL)')
        return False
    car, name = report.car, reports.KINDS[report.kind].name
    with current_app.test_request_context(base_url=base_url):
        if report.status == 'ready':
            label, link = f'Read your {name}', url_for('cars.view_report', car_id=car.id, report_id=report.id, _external=True)
        else:
            label, link = 'Open the car', url_for('cars.view_car', car_id=car.id, _external=True)
    happened = 'is ready' if report.status == 'ready' else "couldn't be fetched"
    lines = [f'Hi {user.display_name},', f'Your {name} for the {car.make} {car.model} ({car.registration}) {happened}.']
    if report.status == 'failed':
        kind = reports.KINDS[report.kind]
        lines.append(f"We're sorry about that. {norecord.why(kind, report.kind in norecord.kinds_for(car))}")
    if more:
        lines.append(more)
    app_name = current_app.config.get('APP_NAME', 'Too Many Cars')
    return send_email(user.email, f'{app_name}: {headline[0].lower()}{headline[1:]}', '\n\n'.join(lines + [link]) + '\n', link=(label, link))
