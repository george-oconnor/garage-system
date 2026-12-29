"""Membership tiers: what a garage gets for what it pays.

The rule (agreed 24 Dec 2026): free is one car and everything you type in
yourself; paid is more cars and the things the site fetches for you.

Each garage has a tier (Garage.tier). The limits here apply only while
TIERS_ENFORCED is on (Admin page); with it off every garage behaves as the
site did before tiers. Site administrators are never limited.

A tier is bought as a membership through Stripe (garagesystem/memberships.py),
or set by hand by an administrator on the Admin page.
"""
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from flask import current_app, flash, redirect, request, url_for
from flask_login import current_user

MB = 1024 * 1024


@dataclass(frozen=True)
class Tier:
    key: str
    name: str
    month_cents: int
    year_cents: int
    cars: int | None            # None = no limit
    history_pdf: bool
    members: bool
    lookups: int                # plate lookups when adding a car...
    lookup_days: int | None     # ...in this many days; None = ever
    upload_mb: int
    report_discount: int        # percent off one-off reports, except the History Check
    # What the site fetches for the plan's cars unasked (garagesystem/extras.py):
    recheck_months: int | None  # the NCT date is read from the register again this often
    value_months: int | None    # and the car is valued again this often
    fetch_cars: int             # for up to this many cars a year; 0 = the plan fetches nothing
    includes: tuple             # the lines on the pricing page: (words, whether the site does it).
                                # A line is marked "Soon" there until it really does: False isn't
                                # built, and 'extras' is built but waits for PLAN_EXTRAS_ON.


TIERS = {t.key: t for t in (
    Tier('free', 'One Car', 0, 0, 1, False, False, 3, None, 200, 0, None, None, 0, (
        ('One car, looked up from its registration', True),
        ('Service history, mileage, fuel and running costs', True),
        ('Your own service schedule', True),
        ('NCT, tax and insurance reminders by email', True),
        ('Documents and certificates', True),
        ('Whiteboard and parts shelf', True),
    )),
    Tier('few', 'A Few', 399, 3500, 5, True, False, 10, 30, 2048, 0, 6, 12, 5, (
        ('Up to five cars', True),
        ('Everything in One Car', True),
        ('History PDF to hand to a buyer', True),
        ('NCT date re-checked twice a year', 'extras'),
        ("Each car's value checked once a year", 'extras'),
    )),
    Tier('many', 'Too Many', 799, 6900, None, True, True, 30, 30, 10240, 20, 3, 6, 10, (
        ('As many cars as you have', True),
        ('Everything in A Few', True),
        ('NCT date re-checked every three months', 'extras'),
        ("Each car's value checked twice a year", 'extras'),
        ('Share your garage with other people', True),
        ('20% off reports, except the History Check', True),
    )),
)}
ORDER = ('free', 'few', 'many')
FREE, TOP = TIERS['free'], TIERS['many']


def enforced():
    return bool(current_app.config.get('TIERS_ENFORCED'))


def built(flag):
    """Whether a line on the pricing page is something the site does today."""
    if flag == 'extras':
        from garagesystem import extras
        return extras.switched_on()
    return bool(flag)


def of(garage):
    """The tier a garage is on."""
    return TIERS.get(getattr(garage, 'tier', None) or 'free', FREE)


def limits_for(user, garage):
    """The tier whose limits apply to this person in this garage: their
    garage's, or the top one while tiers aren't enforced or for an admin."""
    if not enforced() or getattr(user, 'is_admin', False) or garage is None:
        return TOP
    return of(garage)


def current():
    from garagesystem.tenancy import current_garage
    return limits_for(current_user, current_garage())


def next_up(tier):
    """The tier above this one, or None at the top."""
    place = ORDER.index(tier.key)
    return TIERS[ORDER[place + 1]] if place + 1 < len(ORDER) else None


def saving(garage):
    """The first tier above this garage's that takes more off reports, when
    the person looking could buy it, or None. It is what a report could have
    cost them, so it is only said while discounts are really given."""
    if garage is None or not enforced() or not can_buy():
        return None
    now = of(garage)
    return next((TIERS[k] for k in ORDER[ORDER.index(now.key) + 1:] if TIERS[k].report_discount > now.report_discount), None)


def more_lookups(garage):
    """What the next tier up gives by way of plate lookups, in words, for
    someone who has used theirs. None at the top, or when plans aren't sold."""
    if garage is None or not enforced() or not can_buy():
        return None
    higher = next_up(of(garage))
    if higher is None:
        return None
    return f'{higher.name} comes with {higher.lookups} every {higher.lookup_days} days.'


def can_buy():
    """Whether the person looking can pay for a tier (memberships.py)."""
    from garagesystem import memberships
    return memberships.open_to(current_user)


# ── The limits ──────────────────────────────────────────────

def room_for_a_car(garage=None):
    from garagesystem.models import Car
    from garagesystem.tenancy import current_garage
    garage = garage or current_garage()
    limit = limits_for(current_user, garage).cars
    return limit is None or Car.query.filter_by(garage_id=garage.id, watching=False).count() < limit


# ── More cars than the plan covers ──────────────────────────
#
# A garage whose plan ended, or was changed for a smaller one, can hold more
# cars than it now pays for. As many as the plan covers stay open; the rest
# are locked: they are still listed, with what is held for them named but
# hidden, nothing can be added or changed, and nothing is said of what is due.
# Nothing is deleted, the person's download still has all of it, and a bigger
# plan opens them again as they were. Without this a month's membership would
# buy any number of cars for good.
#
# The cars longest in the garage stay open unless the owner swaps one for
# another. A car swapped in stays for good, so each place is chosen once and
# cars can't take turns in it. A change of plan starts that afresh
# (choose_again). The lock itself is where rows are fetched (tenancy.py).

CHOICE_DAYS = 30        # a choice newer than this outlasts even a change of plan
_KEPT = datetime(2000, 1, 1)        # open without having been swapped in


def _by_right(garage):
    """The garage's own cars, those with the first claim to stay open first."""
    from garagesystem.models import Car
    cars = Car.query.filter_by(garage_id=garage.id, watching=False).all()
    return sorted(cars, key=lambda c: (c.opened_at is None, -(c.opened_at or _KEPT).timestamp(), c.id))


def car_limit(garage, tier=None):
    """How many cars stay open in this garage whoever is looking, or None for
    all: on the tier it has, or on another one it might move to."""
    if garage is None or not enforced() or any(m.role == 'owner' and m.user.is_admin for m in garage.members):
        return None
    return (tier or of(garage)).cars


def locked_ids(garage):
    limit = car_limit(garage)
    return frozenset() if limit is None else frozenset(c.id for c in _by_right(garage)[limit:])


def locked(car):
    return car is not None and not car.watching and car.id in locked_ids(car.garage)


def locked_words(car):
    tier = of(car.garage)
    return f"{tier.name} covers {'one car' if tier.cars == 1 else f'{tier.cars} cars'}, so this one is locked."


def hidden(car):
    """What is held for a locked car and not shown: [(what, how much of it)]."""
    def many(n, one, more):
        return f'{n:,} {one if n == 1 else more}' if n else None
    papers = sum(bool(e.invoice_filename) + bool(e.nct_cert_filename) for e in car.service_events)
    rows = [('Mileage', many(len(car.mileage_logs), 'reading', 'readings')),
            ('Service History', many(len(car.service_events), 'event', 'events')),
            ('Fuel', many(len(car.fuel_logs), 'fill-up', 'fill-ups')),
            ('Documents', many(papers, 'document', 'documents')),
            ('Schedule', many(len(car.schedule_items), 'item', 'items')),
            ('Whiteboard', many(len(car.open_tasks), 'job', 'jobs'))]
    return [('Details', None)] + [row for row in rows if row[1]]


def swappable(garage):
    """The open cars that one of the locked ones could take the place of."""
    limit = car_limit(garage)
    return [] if limit is None else [c for c in _by_right(garage)[:limit] if c.opened_at in (None, _KEPT)]


def choose_again(garage):
    """The plan has changed: which cars stay open can be chosen anew. A choice just made
    stands, or going up a plan and straight back down would be a way to keep swapping."""
    since = datetime.utcnow() - timedelta(days=CHOICE_DAYS)
    for car in garage.cars:
        if car.opened_at is not None and car.opened_at <= since:
            car.opened_at = None


def swap(car, instead_of):
    """Open a locked car and lock an open one in its place. Whether it was done."""
    from garagesystem import db
    garage = car.garage
    if not locked(car) or instead_of is None or instead_of.id not in {c.id for c in swappable(garage)}:
        return False
    for other in _by_right(garage)[:car_limit(garage)]:
        other.opened_at = other.opened_at or _KEPT      # the others stay as they are
    instead_of.opened_at = None
    car.opened_at = datetime.utcnow()
    db.session.commit()
    return True


def needs_upgrade(what, garage=None):
    """Send someone who has reached their tier's limit to the pricing page,
    saying what they ran into. Returns the redirect."""
    from garagesystem.tenancy import current_garage
    tier = of(garage or current_garage())
    higher = next_up(tier)
    if what == 'car':
        cars = 'one car' if tier.cars == 1 else f'{tier.cars} cars'
        message = f'{tier.name} covers {cars}.'
    else:
        message = f"The History PDF isn't part of {tier.name}."
    if higher:
        message += f' {higher.name} is the next step up.'
    flash(message, 'info')
    return redirect(url_for('main.pricing'))


def storage_used(garage_id):
    """Bytes of uploads a garage holds."""
    from garagesystem.uploads import upload_root
    total = 0
    for folder, _, files in os.walk(os.path.join(upload_root(), str(int(garage_id)))):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def check_upload_room():
    """Before any request that carries a file: refuse it when the garage's
    uploads are already at its tier's size. Registered as a before_request."""
    if request.method != 'POST' or not current_user.is_authenticated or not enforced():
        return None
    if not any(getattr(f, 'filename', '') for f in request.files.values()):
        return None
    from garagesystem.tenancy import current_garage
    garage = current_garage()
    tier = limits_for(current_user, garage)
    if garage is None or storage_used(garage.id) < tier.upload_mb * MB:
        return None
    size = f'{tier.upload_mb // 1024} GB' if tier.upload_mb >= 1024 else f'{tier.upload_mb} MB'
    flash(f"Your uploads have reached the {size} that comes with {tier.name}, so that file wasn't saved.", 'warning')
    from urllib.parse import urlparse
    back = urlparse(request.referrer or '')
    return redirect(back.path if back.netloc == request.host and back.path.startswith('/') else url_for('main.pricing'))


def pricing_open():
    """The pricing page is public once tiers are enforced; before that only
    administrators see it."""
    return enforced() or (current_user.is_authenticated and current_user.is_admin)
