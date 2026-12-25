"""A free report given to someone by an administrator (Admin page, Accounts).

It is used on the report's own order page, in place of paying: the page asks
for whatever the report needs (a mileage, say) as it does for anyone. It
counts once, and comes back if the report can't be had. What the report
costs the site is on the report itself, like any other."""
from datetime import datetime

from flask import current_app

from garagesystem import db
from garagesystem.models import ReportVoucher


def held(user, key):
    """The unused voucher this person has for this kind of report, or None.
    An administrator orders on the site's credit and has no use for one."""
    if user is None or not getattr(user, 'is_authenticated', False) or user.is_admin:
        return None
    return ReportVoucher.query.filter_by(user_id=user.id, kind=key, used_at=None).order_by(ReportVoucher.id).first()


def give(user, key):
    """Give this person one, unless one is already waiting for them."""
    if held(user, key) is None:
        db.session.add(ReportVoucher(user_id=user.id, kind=key))
        db.session.commit()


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
