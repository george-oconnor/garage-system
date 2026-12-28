"""The four status tiles at the top of a car's page: test, tax, service and
insurance. Each says how long is left in plain words, and how much of the
current cycle remains as a bar."""
from datetime import date

from garagesystem.units import dist

DUE_SOON_DAYS = 30
DUE_SOON_KM = 1000


def tidy_caps(text):
    """'LAND ROVER RANGE ROVER' reads better as 'Land Rover Range Rover'.
    Only touches text stored all in capitals, and leaves short words (BMW,
    MG) and ones with digits (I30) alone."""
    if not text or not text.isupper():
        return text
    return ' '.join(w if len(w) <= 3 or any(c.isdigit() for c in w) else w.capitalize() for w in text.split(' '))


def _left(days):
    if days < 0:
        return 'Overdue'
    if days == 0:
        return 'Today'
    if days <= 120:
        return f"{days} day{'' if days == 1 else 's'}"
    months = round(days / 30.44)
    return f'{months} months' if months < 24 else f'{months // 12} years'


def _tone(days):
    return 'bad' if days < 0 else ('soon' if days <= DUE_SOON_DAYS else 'ok')


def _pct(left, whole):
    if not whole or whole <= 0 or left is None:
        return None
    return max(3, min(100, round(left / whole * 100)))


def _day(d):
    return f'{d.day} {d:%b %Y}'


def _ago(days):
    return 'Today' if days == 0 else ('Yesterday' if days == 1 else f'{days} days ago')


def _tile(label, big, sub='', tone='none', pct=None, href=None, link=None, price=None, external=False):
    """`price` is what the thing costs, shown at the top right of the tile:
    {'text', 'amount', 'yearly', 'note' (where an estimate comes from)}."""
    return {'label': label, 'big': big, 'sub': sub, 'tone': tone, 'pct': pct, 'href': href, 'link': link,
            'price': price, 'external': external}


BOOK_TEST = {'nct': 'https://www.ncts.ie/', 'cvrt': 'https://www.cvrt.ie/'}


def _test(insights, facts, today, certificate_href=None, result_href=None):
    """`certificate_href` is where to add the certificate when the latest passed
    commercial test has only its pass statement on file, and `result_href`
    where to say how a test logged without a result went."""
    ask = {'href': certificate_href, 'link': 'Add the certificate'} if certificate_href else {}
    nct = insights.get('nct')
    goods = 'GOODS' in (facts.get('tax_basis') or '').upper() or bool(nct and nct.get('commercial'))
    label = 'Commercial test' if goods else 'NCT'
    if not nct:
        return _tile(label, 'Not known', 'Log the last test to track it')
    # A test that has been sat but whose result was never typed in: ask for it
    # before saying anything about the next one.
    waiting = nct.get('awaiting_result')
    if waiting:
        days = (today - waiting['date']).days
        when = _ago(days) if days <= 14 else f"On {_day(waiting['date'])}"
        return _tile(label, 'Tested', f'{when} · no result logged', 'soon',
                     href=result_href, link='Add the result' if result_href else None)
    # A test that needs doing and isn't booked: point at where to book it.
    booked = nct.get('booked_date')
    book = {} if booked else {'href': BOOK_TEST['cvrt' if goods else 'nct'], 'link': 'Book now', 'external': True}
    if nct['status'] == 'retest_required':
        sub = f"Failed {_day(nct['basis_date'])}" + (f' · booked {booked.day} {booked:%b}' if booked else '')
        return _tile(label, 'Retest needed', sub, 'bad', **book)
    if nct['status'] == 'unknown' or not nct.get('due_date'):
        return _tile(label, 'Not known', 'Log the last test', 'none', **book)
    due, basis = nct['due_date'], nct.get('basis_date')
    days = (due - today).days
    pct = _pct(days, (due - basis).days if basis else 365)
    if basis and days >= 0 and 0 <= (today - basis).days <= 14:
        return _tile(label, 'Passed', f'{_ago((today - basis).days)} · next by {_day(due)}', 'ok', pct, **ask)
    sub = ('Was due ' if days < 0 else 'Due ') + _day(due)
    if nct.get('booked_date'):
        sub += f" · booked {nct['booked_date'].day} {nct['booked_date']:%b}"
    elif nct.get('estimated'):
        sub += ' (estimated)'
    elif nct.get('from_lookup'):
        sub += ' · from the register'
    return _tile(label, _left(days), sub, _tone(days), pct, **(book if _tone(days) in ('bad', 'soon') else ask))


def _renewal(label, renewal, today, add_href, estimate=None, fallback=None, cost=None):
    """A tax or insurance tile. `fallback` is (expiry date, where it came
    from) for when no event with a valid-until date has been logged."""
    # What a year costs: the figure on record where a check gave one, otherwise our estimate.
    price = None
    if cost:
        price = {'text': f'€{cost:,.0f} a year', 'amount': cost, 'yearly': True, 'note': ''}
    elif estimate:
        price = {'text': f"About €{estimate['annual']:,} a year", 'amount': estimate['annual'], 'yearly': True,
                 'note': f"An estimate, based on: {estimate['basis']}"}
    if renewal:
        days, expiry = renewal['days_left'], renewal['expiry_date']
        start = renewal['event'].date if renewal.get('event') is not None else None
        # Insurance: the premium is what the renewal you logged cost, a year's worth when it ran about a year.
        paid = getattr(renewal.get('event'), 'total_cost', None)
        if price is None and label == 'Insurance' and paid and paid > 0:
            yearly = bool(start and 330 <= (expiry - start).days <= 400)
            price = {'text': f'€{paid:,.0f}' + (' a year' if yearly else ''), 'amount': paid, 'yearly': yearly, 'note': ''}
        sub = ('Ran out ' if days < 0 else 'Runs out ') + _day(expiry)
        return _tile(label, _left(days), sub, _tone(days),
                     _pct(days, (expiry - start).days if start else 365), price=price)
    if fallback and fallback[0]:
        days = (fallback[0] - today).days
        sub = ('Ran out ' if days < 0 else 'Runs out ') + f'{_day(fallback[0])} · {fallback[1]}'
        return _tile(label, _left(days), sub, _tone(days), _pct(days, 365), price=price)
    return _tile(label, 'Not set', href=add_href, link='Add your renewal date', price=price)


def _service(car, insights, today):
    service = insights.get('next_service')
    if not service:
        return _tile('Next service', 'Not set', href='#schedule', link='Set the service interval')
    due, latest = service.get('due_date'), car.latest_mileage
    km_left = service['due_mileage'] - latest if service.get('due_mileage') and latest else None
    days = (due - today).days if due else None
    if service.get('booked'):
        return _tile('Next service', 'Booked', f'for {_day(due)}' if due else '', 'ok')
    if service.get('overdue') or (km_left is not None and km_left <= 0) or (days is not None and days < 0):
        by = f'Was due {_day(due)}' if due else ''
        return _tile('Next service', 'Overdue', by, 'bad', 3)
    item = car.service_item
    soon = (km_left is not None and km_left <= DUE_SOON_KM) or (days is not None and days <= DUE_SOON_DAYS)
    if km_left is not None:
        return _tile('Next service', dist(km_left), f'or by {_day(due)}' if due else '', 'soon' if soon else 'info',
                     _pct(km_left, item.interval_km if item is not None else None))
    return _tile('Next service', _left(days), f'by {_day(due)}', 'soon' if soon else 'info',
                 _pct(days, (item.interval_months or 12) * 30.44 if item is not None else 365))


def status_tiles(car, insights, facts, add_event_href, tax_estimate=None, check_tax=None, today=None, tax_cost=None,
                 certificate_href=None, result_href=None):
    """`check_tax` is the tax expiry date a history check reported, if any,
    `tax_cost` what it said a year's tax costs, `certificate_href` where to
    add a commercial test certificate that hasn't been uploaded yet, and
    `result_href` where to add the result of a test logged without one."""
    today = today or date.today()
    return [
        _test(insights, facts, today, certificate_href, result_href),
        _renewal('Motor tax', insights.get('motor_tax'), today, add_event_href,
                 estimate=tax_estimate, fallback=(check_tax, 'from the history check'), cost=tax_cost),
        _service(car, insights, today),
        _renewal('Insurance', insights.get('insurance'), today, add_event_href),
    ]
