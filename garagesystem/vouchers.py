"""A free report given to someone by an administrator (Admin page, Accounts).

It is used on the report's own order page, in place of paying: the page asks
for whatever the report needs (a mileage, say) as it does for anyone. It
counts once, and comes back if the report can't be had. What the report
costs the site is on the report itself, like any other."""
from datetime import datetime

from flask import current_app

from garagesystem import db
from garagesystem.models import ReportGift, ReportVoucher, User


def held(user, key):
    """The unused voucher this person has for this kind of report, or None.
    An administrator orders on the site's credit and has no use for one."""
    if user is None or not getattr(user, 'is_authenticated', False) or user.is_admin:
        return None
    return ReportVoucher.query.filter_by(user_id=user.id, kind=key, used_at=None).order_by(ReportVoucher.id).first()


def waiting(user):
    """Every unused one of theirs, oldest first, for the app to tell them of."""
    if user.is_admin:
        return []
    return ReportVoucher.query.filter_by(user_id=user.id, used_at=None).order_by(ReportVoucher.id).all()


def give(user, key):
    """Give this person one, unless one is already waiting for them. Returns
    the new one, or None."""
    if held(user, key) is not None:
        return None
    voucher = ReportVoucher(user_id=user.id, kind=key)
    db.session.add(voucher)
    db.session.commit()
    return voucher


def set_aside(email, key):
    """Give one to whoever has this address: straight away if they have an
    account and have confirmed it, or else once they do. Returns the user
    if it is theirs already, or None if it is waiting for them."""
    email = email.strip().lower()
    user = User.query.filter(db.func.lower(User.email) == email).first()
    if user is not None and user.is_verified:
        given = None if user.is_admin else give(user, key)
        if given is not None:
            tell(given)
        return user
    if ReportGift.query.filter_by(email=email, kind=key).first() is None:
        db.session.add(ReportGift(email=email, kind=key))
        db.session.commit()
    return None


def hand_over(user):
    """This person has just confirmed their address: whatever was set aside
    for it is theirs. Returns the names of the reports they now have free."""
    from garagesystem.cars import reports
    names = []
    for gift in ReportGift.query.filter_by(email=user.email.strip().lower()).order_by(ReportGift.id).all():
        if gift.kind in reports.KINDS:
            names.append(reports.KINDS[gift.kind].name)
            if held(user, gift.kind) is None:
                db.session.add(ReportVoucher(user_id=user.id, kind=gift.kind))
        db.session.delete(gift)
    db.session.commit()
    return names


def tell(voucher):
    """Say so on their phones. Returns how many it reached; never raises,
    since the gift stands whether or not anyone hears of it."""
    from garagesystem import push
    from garagesystem.cars import reports
    user = voucher.user
    if not user.gift_push or not push.configured() or not any(d.push_token for d in user.devices):
        return 0
    cars = [c for c in user.garage.cars if not c.watching] if user.garage else []
    data = {'gift': voucher.id, **({'car_id': cars[0].id} if len(cars) == 1 else {})}
    try:
        with push._client() as client:
            return push.to_user(client, user, f"You've been gifted a free {reports.KINDS[voucher.kind].name}",
                                'Open your car in Too Many Cars to get it.', data)
    except push.PushError as e:
        current_app.logger.error(f'push: {e}')
        return 0


def take_back(user, key):
    ReportVoucher.query.filter_by(user_id=user.id, kind=key, used_at=None).delete()
    db.session.commit()


def _free(voucher_id):
    ReportVoucher.query.filter_by(id=voucher_id).update({'used_at': None, 'report_id': None})
    db.session.commit()


def use(voucher, car, kind, user):
    """Order the report on a voucher. Returns (report, error), as
    reports.order does. Pressing the button twice orders one report."""
    from garagesystem.cars import reports
    from garagesystem.cars.utils import compute_car_insights
    voucher_id = voucher.id
    taken = ReportVoucher.query.filter_by(id=voucher_id, used_at=None).update({'used_at': datetime.utcnow()})
    db.session.commit()
    if not taken:
        return None, 'That free report has been used.'

    def keep(report):
        if report.status != 'failed':
            ReportVoucher.query.filter_by(id=voucher_id).update({'report_id': report.id})

    try:
        report, error = reports.order(car, kind, user, annual_km=compute_car_insights(car).get('annual_mileage'),
                                      paid=True, before_commit=keep)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('voucher %s: ordering the report broke', voucher_id)
        report, error = None, 'Something went wrong on our side.'
    if report is None or report.status == 'failed':
        _free(voucher_id)
    return report, error


def report_failed(report):
    """A report still being prepared when it was ordered has come back
    failed: the voucher is theirs to use again."""
    voucher = ReportVoucher.query.filter_by(report_id=report.id).first()
    if voucher is not None:
        _free(voucher.id)
