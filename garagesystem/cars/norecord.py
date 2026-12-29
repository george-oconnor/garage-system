"""Reports the provider has said it has nothing for.

A report fails in one of two ways. Either something was wrong just then (the
provider was down, our key or credit, a request it wouldn't take), and it is
worth asking again; or the provider answered, and has nothing for that car.
The second is kept here (NoRecord), so the garage isn't sold the same report
for the same car again. It is kept by the plate or VIN that was asked about,
so correcting a mistyped VIN puts the report back on offer, and it goes if the
provider ever does answer (the plan's own fetches still ask).
"""
from garagesystem import db
from garagesystem.models import NoRecord


def asked_by(car, kind):
    """What the provider is asked about this car by, for this report: its VIN or its plate."""
    from garagesystem.cars import reports
    return _plain(car.vin if reports.by_vin(car, kind) else car.registration)


def _plain(text):
    return (text or '').upper().replace('-', '').replace(' ', '')[:40]


def note(car, kind, nothing):
    """Keep what the provider just said of this report. The caller commits."""
    asked = asked_by(car, kind)
    row = NoRecord.query.filter_by(garage_id=car.garage_id, kind=kind.key, asked_by=asked).first()
    if nothing and row is None and asked and car.garage_id:
        db.session.add(NoRecord(garage_id=car.garage_id, kind=kind.key, asked_by=asked))
    elif not nothing and row is not None:
        db.session.delete(row)


def _known(garage_id):
    return {(kind, asked) for kind, asked in db.session.query(NoRecord.kind, NoRecord.asked_by).filter_by(garage_id=garage_id)}


def kinds_for(car):
    """The keys of the reports there is nothing to be had for, for this car."""
    from garagesystem.cars import reports
    known = _known(car.garage_id)
    return {k.key for k in reports.KINDS.values() if (k.key, asked_by(car, k)) in known} if known else set()


def kinds_for_plate(garage, registration, vin=None):
    """The same for a car that isn't in the garage, which it may have asked about before."""
    known = _known(garage.id) if garage is not None else set()
    asked = {_plain(registration), _plain(vin)} - {''}
    return {kind for kind, by in known if by in asked}


# ── Saying so ───────────────────────────────────────────────

# Why there can be nothing, for each report.
WHY = {
    'dealer_history': "We asked our supplier, and it has no main dealer records for this car. That's common for older cars, and "
                      "for cars looked after by independent garages. It doesn't mean the car wasn't serviced.",
    'build_sheet': 'We asked our supplier, and it has no build sheet for this car. Some makes and older cars '
                   "aren't covered.",
    'valuation': "We asked our supplier, and it can't put a value on this car. That happens with older, rarer and imported "
                 'cars, where too few are sold to go by.',
    'history_check': 'We asked our supplier, and it has no history under this registration.',
}
WHY['forecast'] = WHY['valuation']
NOTHING = 'We asked our supplier, and it has nothing on record for this car.'
FAULT = ('Something went wrong while it was being fetched, at our supplier or on our side. This is usually temporary, '
         'so please try again in a few hours.')


def sorry(kind):
    return f"Sorry, we couldn't get your {kind.name if kind is not None else 'report'}"


def why(kind, nothing):
    """What happened, in words for whoever ordered it, and what to do now."""
    if not nothing:
        return FAULT
    return (WHY.get(kind.key, NOTHING) if kind is not None else NOTHING) + " We won't offer it for this car again."


def not_offered(kind):
    """In place of an order form for a report there is nothing to be had for."""
    return WHY.get(kind.key, NOTHING)


def money(purchase):
    """What becomes of what was paid."""
    amount = f'€{purchase.amount_cents / 100:.2f}'
    if purchase.status == 'refunded':
        return f'You have been refunded {amount}. It goes back the way you paid, and can take 5 to 10 working days to show.'
    if purchase.status == 'refund_due':
        return f'Your {amount} will be refunded. We have been told it is owed, so there is nothing you need to do.'
    return ''
