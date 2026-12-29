"""What a paid plan fetches for its cars without being asked: the maker's
service schedule once, the NCT date from the register every so often, and a
valuation every so often (how often is on the tier, garagesystem/tiers.py).

The nightly job does the fetching (`flask nightly`). Every fetch costs the
site money, so nothing happens until PLAN_EXTRAS_ON is switched on (Admin
page), and three things bound the spend:

  * a daily limit of its own (PLAN_EXTRAS_DAILY_CAP_EUR);
  * a yearly allowance for each garage, sized by its tier, so swapping cars
    in and out doesn't earn more than the plan covers;
  * a membership paid by the month gets its schedules (the dearest fetch)
    one a month, not all on the first night;
  * a fetch that failed isn't tried again for RETRY_DAYS.

PlanFetch is the record all three are counted from. It is kept apart from the
car's own reports because those go when the car is deleted."""
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func

from garagesystem import db
from garagesystem.models import Car, CarReport, Garage, PlanFetch

RETRY_DAYS = 90
SCHEDULE_EVERY_DAYS = 30  # between schedules, for a membership paid by the month
PENDING_DAYS = 14         # how long a report the provider is still preparing is asked after
VALUES = ('valuation', 'forecast', 'history_check')   # every one of these says what the car is worth


def switched_on():
    from garagesystem.cars import reports
    return bool(current_app.config.get('PLAN_EXTRAS_ON')) and reports.configured()


def cap_cents():
    return int(round(float(current_app.config.get('PLAN_EXTRAS_DAILY_CAP_EUR', 5)) * 100))


def spent_today_cents(now=None):
    midnight = (now or datetime.utcnow()).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.session.query(func.coalesce(func.sum(PlanFetch.cost_cents), 0)).filter(
        PlanFetch.date_added >= midnight).scalar() or 0


def covers(garage):
    """The tier whose extras this garage gets, or None. A tier set by hand
    counts; a membership bought with Stripe's test keys doesn't, nor one that
    has lapsed (its tier drops to free when Stripe says so)."""
    from garagesystem import memberships, tiers
    tier = tiers.of(garage)
    if not tier.fetch_cars:
        return None
    if garage.stripe_subscription_id and not (garage.stripe_live and memberships.has_membership(garage)):
        return None
    return tier


def _days(months):
    return timedelta(days=round(months * 30.44))


def allowance(tier):
    """Fetches of each kind a garage on this tier gets in a year."""
    return {'schedule': tier.fetch_cars,
            'refresh': tier.fetch_cars * 12 // tier.recheck_months,
            'valuation': tier.fetch_cars * 12 // tier.value_months}


def used(garage, now):
    """Fetches of each kind this garage has had in the past year."""
    got = dict(db.session.query(PlanFetch.kind, func.count(PlanFetch.id)).filter(
        PlanFetch.garage_id == garage.id, PlanFetch.status != 'failed',
        PlanFetch.date_added >= now - timedelta(days=365)).group_by(PlanFetch.kind).all())
    return {kind: got.get(kind, 0) for kind in ('schedule', 'refresh', 'valuation')}


def schedule_held(garage, now):
    """Whether this garage has had its schedule for the month."""
    if garage.sub_interval != 'month':
        return False
    last = db.session.query(func.max(PlanFetch.date_added)).filter(
        PlanFetch.garage_id == garage.id, PlanFetch.kind == 'schedule', PlanFetch.status != 'failed').scalar()
    return last is not None and last > now - timedelta(days=SCHEDULE_EVERY_DAYS)


def _fetched(car, kind, failed):
    """When this garage last had this kind fetched for this registration."""
    query = db.session.query(func.max(PlanFetch.date_added)).filter(
        PlanFetch.garage_id == car.garage_id, PlanFetch.registration == car.registration, PlanFetch.kind == kind)
    return query.filter((PlanFetch.status == 'failed') if failed else (PlanFetch.status != 'failed')).scalar()


def _latest(car, kinds, statuses=('ready',)):
    return max((r.date_added for r in car.reports if r.kind in kinds and r.status in statuses), default=None)


def due(car, tier, now):
    """The kinds to fetch for this car tonight, cheapest first."""
    from garagesystem.cars import reports
    kinds = []

    def wanted(kind, last, every):
        tried = _fetched(car, kind, failed=True)
        if tried and tried > now - timedelta(days=RETRY_DAYS):
            return
        last = max(filter(None, (last, _fetched(car, kind, failed=False))), default=None)
        if last is None or (every is not None and last <= now - every):
            kinds.append(kind)

    if not _latest(car, ('refresh',), ('pending',)):
        # Looking the car up by its plate when it was added read the register too.
        wanted('refresh', _latest(car, ('refresh',)) or (car.date_added if car.lookup_data else None),
               _days(tier.recheck_months))
    if car.latest_mileage and not _latest(car, VALUES, ('pending',)):
        wanted('valuation', _latest(car, VALUES), _days(tier.value_months))
    # Only while it is sold: the plans don't promise it otherwise (reports.PRICE_CENTS).
    if 'schedule' in reports.PRICE_CENTS and (car.vin or '').strip() and not _latest(car, ('schedule',), ('ready', 'pending')):
        wanted('schedule', None, None)
    return kinds


def _fetch(garage, car, kind, now):
    """Order one report and record it. Returns what it cost."""
    from garagesystem.cars import reports
    registration, car_id = car.registration, car.id
    try:
        report, error = reports.order(car, kind, None, paid=True)
        status, cost = (report.status, report.cost_cents) if report is not None else ('failed', 0)
        if report is not None and status == 'ready' and kind.key == 'schedule':
            reports.import_schedule(car, report)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('plan extras: %s failed for car %s', kind.key, car_id)
        status, cost = 'failed', 0
    db.session.add(PlanFetch(garage_id=garage.id, registration=registration, kind=kind.key, status=status, cost_cents=cost,
                             date_added=now))
    db.session.commit()
    return status, cost


def _finish_pending(car, now):
    """Ask again for a report the provider was still preparing when it was
    fetched, and put a schedule to work once it's in."""
    from garagesystem.cars import reports
    for report in list(car.reports):
        if report.status != 'pending' or report.user_id is not None or report.kind == 'history_check':
            continue
        if report.date_added < now - timedelta(days=PENDING_DAYS):
            continue
        try:
            reports.check_again(report)
            if report.status == 'ready' and report.kind == 'schedule':
                reports.import_schedule(car, report)
        except Exception:
            db.session.rollback()
            current_app.logger.exception('plan extras: asking again failed for report %s', report.id)


def run(now=None, dry=False):
    """Fetch what is due, for every garage on a plan that includes it.
    Returns {'skipped': why} or {'fetched', 'failed', 'cents', 'stopped'}.
    dry: fetch nothing and say what a night with no daily limit would fetch,
    whether or not the switch is on."""
    from garagesystem import tiers
    from garagesystem.cars import reports
    if not (reports.configured() if dry else switched_on()):
        return {'skipped': 'switched off'}
    now = now or datetime.utcnow()
    done = {'fetched': 0, 'failed': 0, 'cents': 0, 'stopped': False}
    cap, spent = (None if dry else cap_cents()), spent_today_cents(now)
    for garage in Garage.query.order_by(Garage.id).all():
        tier = covers(garage)
        if tier is None:
            continue
        left = {kind: most - used(garage, now)[kind] for kind, most in allowance(tier).items()}
        held = False        # dry runs record nothing, so remember a month's schedule here
        shut = tiers.locked_ids(garage)
        for car in Car.query.filter_by(garage_id=garage.id, watching=False).order_by(Car.id).all():
            if car.id in shut:
                continue
            if not dry:
                _finish_pending(car, now)
            for key in due(car, tier, now):
                if left[key] <= 0 or (key == 'schedule' and (held or schedule_held(garage, now))):
                    continue
                kind = reports.KINDS[key]
                if cap is not None and spent + kind.cost_cents > cap:
                    done['stopped'] = True
                    return done
                status, cost = ('ready', kind.cost_cents) if dry else _fetch(garage, car, kind, now)
                spent += cost
                done['cents'] += cost
                if status == 'failed':
                    done['failed'] += 1
                else:
                    done['fetched'] += 1
                    left[key] -= 1
                    held = held or (key == 'schedule' and garage.sub_interval == 'month')
    return done


def summary(now=None):
    """For the Admin page: what is waiting to be fetched, and what the past
    30 days of fetching came to."""
    now = now or datetime.utcnow()
    since, waiting = now - timedelta(days=30), run(now, dry=True)
    count, cents = db.session.query(func.count(PlanFetch.id), func.coalesce(func.sum(PlanFetch.cost_cents), 0)).filter(
        PlanFetch.status != 'failed', PlanFetch.date_added >= since).one()
    return {'on': switched_on(), 'count': count, 'cents': cents or 0,
            'due': waiting.get('fetched', 0), 'due_cents': waiting.get('cents', 0)}
