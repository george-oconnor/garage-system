"""A person's own account: exporting their data, deleting it, and the
housekeeping the privacy policy promises (templates/legal/privacy.html).

If you change what is stored, or for how long, change the policy too.
"""
import json
import os
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO

from flask import current_app

from garagesystem import db, uploads
from garagesystem.models import GarageInvite, GarageMember, Purchase, User, VehicleLookup

# An account whose email is never confirmed is removed after this long.
# How long a home-page lookup stays tied to the visitor who made it.
VISITOR_KEY_DAYS = 2
UNVERIFIED_ACCOUNT_DAYS = 7


def _row(obj, exclude=()):
    out = {}
    for column in obj.__table__.columns:
        if column.name in exclude:
            continue
        value = getattr(obj, column.name)
        out[column.name] = value.isoformat() if isinstance(value, (datetime, date)) else value
    return out


def export_data(user):
    """Everything held about the user and their own garage, as plain dicts.
    A garage they were only invited to is its owner's to export."""
    garage = user.own_garage
    data = {
        'exported_at': datetime.utcnow().isoformat(),
        'account': _row(user, exclude=('password',)),
        'registration_lookups': [
            _row(l, exclude=('raw_response',))
            for l in VehicleLookup.query.filter_by(user_id=user.id).order_by(VehicleLookup.date_added)
        ],
    }
    data['purchases'] = [_row(p) for p in Purchase.query.filter_by(user_id=user.id).order_by(Purchase.date_added)]
    data['free_reports'] = [_row(v) for v in user.vouchers]
    data['reminder_emails_sent'] = [
        {'about': r.source_key, 'stage': r.stage, 'sent_at': r.sent_at.isoformat()} for r in user.reminders_sent
    ]
    if garage is None:
        return data
    data['garage'] = _row(garage)
    data['garage']['members'] = [
        {'name': m.user.full_name or m.user.display_name, 'role': m.role, 'date_added': m.date_added.isoformat()} for m in garage.members
    ]
    data['cars'] = []
    for car in garage.cars:
        entry = _row(car, exclude=('lookup_data',))
        entry['mileage_logs'] = [_row(m) for m in car.mileage_logs]
        entry['fuel_logs'] = [_row(f) for f in car.fuel_logs]
        entry['schedule_items'] = [_row(s) for s in car.schedule_items]
        entry['events'] = []
        for event in car.service_events:
            e = _row(event)
            e['line_items'] = [_row(i) for i in event.line_items]
            e['schedule_item_ids'] = [s.id for s in event.schedule_items]
            entry['events'].append(e)
        data['cars'].append(entry)
    data['shelf'] = [_row(s) for s in garage.stock_items]
    data['whiteboard'] = []
    for task in garage.tasks:
        t = _row(task)
        t['parts'] = [_row(p) for p in task.parts]
        data['whiteboard'].append(t)
    return data


def export_zip(user):
    """A zip of data.json plus every uploaded file, as a BytesIO."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('data.json', json.dumps(export_data(user), indent=2, ensure_ascii=False))
        z.writestr('README.txt', (
            'Your data, exported on request.\n\n'
            'data.json holds your account, cars, events, mileage, fuel, schedule, shelf and whiteboard.\n'
            'uploads/ holds the photos, invoices and NCT certificates you uploaded; their names match\n'
            'the image_custom, invoice_filename, nct_cert_filename and certificate_filename fields in data.json.\n'
        ))
        garage = user.own_garage
        if garage is not None:
            root = os.path.join(uploads.upload_root(), str(garage.id))
            for folder, _dirs, files in os.walk(root):
                for name in sorted(files):
                    path = os.path.join(folder, name)
                    z.write(path, os.path.join('uploads', os.path.relpath(path, root)))
    buf.seek(0)
    return buf


def deletion_blocker(user):
    """Why this account can't be deleted right now, or None."""
    if user.is_admin and User.query.filter(User.is_admin.is_(True), User.id != user.id).count() == 0:
        return "This is the site's only administrator account, so it can't be deleted."
    return None


def delete_account(user):
    """Delete the user. A garage they were the only member of goes too, with
    its cars, history, shelf, whiteboard and uploaded files; a shared garage
    stays, and is handed to its longest-standing other member if this user
    owned it. Commits. Returns the ids of the garages deleted."""
    deleted_garages = []
    for membership in list(user.memberships):
        garage = membership.garage
        others = [m for m in garage.members if m.user_id != user.id]
        if not others:
            VehicleLookup.query.filter_by(garage_id=garage.id).update({'garage_id': None})
            deleted_garages.append(garage.id)
            db.session.delete(garage)
        elif membership.role == 'owner' and not any(m.role == 'owner' for m in others):
            others[0].role = 'owner'
    # Keep the lookup record (it's what stops a registration being paid for
    # twice) but cut its tie to the person.
    VehicleLookup.query.filter_by(user_id=user.id).update({'user_id': None})
    GarageInvite.query.filter_by(invited_by=user.id).update({'invited_by': None})
    db.session.delete(user)
    db.session.commit()
    for garage_id in deleted_garages:
        uploads.delete_garage_uploads(garage_id)
    return deleted_garages


def purge_stale_data(now=None):
    """Housekeeping the privacy policy promises: remove accounts that never
    confirmed their email, and lookup records too old to be reused. Returns
    (accounts removed, lookups removed). Commits."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=UNVERIFIED_ACCOUNT_DAYS)
    stale = User.query.filter(User.email_verified_at.is_(None), User.date_added < cutoff).all()
    for user in stale:
        delete_account(user)
    keep_days = max(int(current_app.config.get('VEHICLE_LOOKUP_CACHE_DAYS', 180)), 30)
    lookups = VehicleLookup.query.filter(VehicleLookup.date_added < now - timedelta(days=keep_days)).delete()
    # A visitor's scrambled address is only needed to count their lookups in a day.
    VehicleLookup.query.filter(VehicleLookup.visitor_key.isnot(None),
                               VehicleLookup.date_added < now - timedelta(days=VISITOR_KEY_DAYS)).update(
        {VehicleLookup.visitor_key: None}, synchronize_session=False)
    # Memberships left without a user by any earlier manual clean-up.
    GarageMember.query.filter(~GarageMember.user_id.in_(db.session.query(User.id))).delete(synchronize_session=False)
    db.session.commit()
    return len(stale), lookups
