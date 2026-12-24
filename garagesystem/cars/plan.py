"""The Schedule tab: what is due, how far along each item is, and the year
ahead. Nothing here is stored; it is worked out from the schedule rows the
car page already has."""
from datetime import date

from garagesystem.cars.utils import add_months, DUE_SOON_DAYS

MAKER_NOTE = "From the manufacturer's schedule"
TONES = {'overdue': 'bad', 'due_soon': 'soon', 'ok': 'ok', 'unknown': 'none'}
GROUPS = (('attention', 'Needs attention'), ('ok', 'On track'), ('unknown', 'Not tracked yet'))


def day(d):
    return f"{d.day} {d.strftime('%b %Y')}"


def every(km, months):
    """An interval in words: '10,000 km or 12 months', '5 years'."""
    parts = []
    if km:
        parts.append(f'{km:,} km')
    if months:
        if months >= 24 and months % 12 == 0:
            parts.append(f'{months // 12} years')
        else:
            parts.append('1 month' if months == 1 else f'{months} months')
    return ' or '.join(parts)


def span(days):
    """A length of time in the largest unit that suits it: 5 months, 3 weeks."""
    days = abs(days)
    if days >= 730:
        return f'{round(days / 365.25)} years'
    if days >= 60:
        return f'{round(days / 30.44)} months'
    if days >= 14:
        return f'{round(days / 7)} weeks'
    return '1 day' if days == 1 else f'{days} days'


def when(days_left):
    if days_left is None:
        return ''
    if days_left == 0:
        return 'today'
    return f'in {span(days_left)}' if days_left > 0 else f'{span(days_left)} overdue'


def distance(km_left):
    if km_left is None:
        return ''
    return f'{km_left:,} km to go' if km_left > 0 else ('due now' if km_left == 0 else f'{-km_left:,} km over')


def row(item, st, today):
    """One schedule item, ready to draw."""
    fractions = []
    by_time = None
    if st['basis_date'] and item.interval_months:
        by_time = add_months(st['basis_date'], item.interval_months)
        total = (by_time - st['basis_date']).days
        if total > 0:
            fractions.append((today - st['basis_date']).days / total)
    if st.get('km_left') is not None and item.interval_km:
        fractions.append(1 - st['km_left'] / item.interval_km)
    pct = max(3, round(min(max(max(fractions), 0), 1) * 100)) if fractions else None

    due_date, due_mileage = st.get('due_date'), st.get('due_mileage')
    # A date that comes from the distance limit is a projection from how
    # much the car is driven, so it is shown as "about".
    about = bool(due_date and (by_time is None or due_date < by_time))
    last = ' at '.join(p for p in (
        day(st['basis_date']) if st['basis_date'] else '',
        f"{st['basis_mileage']:,} km" if st['basis_mileage'] is not None else '') if p)
    how_far = distance(st.get('km_left'))
    if about:
        due, sub = f'At {due_mileage:,} km', [how_far, f'about {day(due_date)}']
    elif due_date:
        due = day(due_date) + (f' or {due_mileage:,} km' if due_mileage is not None else '')
        sub = [when(st.get('days_left')), how_far]
    elif due_mileage is not None:
        due, sub = f'At {due_mileage:,} km', [how_far]
    else:
        due, sub = '', []
    note = (item.notes or '').strip()
    maker = note.startswith(MAKER_NOTE)
    return {
        'item': item, 'st': st, 'status': st['status'], 'tone': TONES[st['status']],
        'every': every(item.interval_km, item.interval_months), 'last': last,
        'pct': pct, 'about': about, 'due_date': due_date, 'due_mileage': due_mileage,
        'due': due, 'sub': ' · '.join(p for p in sub if p),
        'maker': maker, 'note': '' if maker else note,
    }


TIP_COLOURS = {'ok': '#1f8a55', 'soon': '#d97706', 'bad': '#d92d20'}     # as the dots in the month cells


def _thing(when_due, name, kind, today, overdue=None, detail='', href=''):
    days = (when_due - today).days
    late = days < 0 if overdue is None else overdue
    return {'date': when_due, 'name': name, 'kind': kind, 'detail': detail, 'href': href, 'days': days,
            'when': when(days), 'tone': 'bad' if late else ('soon' if days <= DUE_SOON_DAYS else 'ok')}


def schedule_view(car, insights, schedule, check_tax=None, today=None):
    """Everything the Schedule tab shows. `schedule` is the car page's list of
    (item, status) pairs; `check_tax` is the tax expiry date a history check
    reported, used as the Tax tile uses it: when no tax event is on file."""
    today = today or date.today()
    rows = [row(item, st, today) for item, st in schedule]
    rows.sort(key=lambda r: (r['due_date'] or date.max,
                             r['st'].get('km_left') if r['st'].get('km_left') is not None else 10**9,
                             not r['item'].is_service, r['item'].name.lower()))
    by_group = {'attention': [r for r in rows if r['status'] in ('overdue', 'due_soon')],
                'ok': [r for r in rows if r['status'] == 'ok'],
                'unknown': [r for r in rows if r['status'] == 'unknown']}
    by_group['attention'].sort(key=lambda r: r['status'] != 'overdue')

    # The dated things ahead: schedule items, plus the test and renewals the
    # status tiles already know about.
    things = [_thing(r['due_date'], r['item'].name, 'service' if r['item'].is_service else 'item', today,
                     overdue=r['status'] == 'overdue',
                     detail=(('around then, ' if r['about'] else '') + f"at {r['due_mileage']:,} km"
                             if r['due_mileage'] is not None else ''))
              for r in rows if r['due_date']]
    nct = insights.get('nct') or {}
    if nct.get('due_date'):
        things.append(_thing(nct['due_date'], 'Commercial test' if nct.get('commercial') else 'NCT', 'test', today,
                             overdue=nct.get('overdue'),
                             detail='estimated' if nct.get('estimated') else ''))
    for key, name in (('motor_tax', 'Motor tax runs out'), ('insurance', 'Insurance renewal')):
        renewal = insights.get(key)
        if renewal:
            things.append(_thing(renewal['expiry_date'], name, 'renewal', today, overdue=renewal['expired']))
    if not insights.get('motor_tax') and isinstance(check_tax, date):
        things.append(_thing(check_tax, 'Motor tax runs out', 'renewal', today))
    things.sort(key=lambda t: t['date'])

    horizon = add_months(today.replace(day=1), 12)
    months = []
    for n in range(12):
        first = add_months(today.replace(day=1), n)
        due = [t for t in things if (t['date'].year, t['date'].month) == (first.year, first.month) and t['date'] >= today]
        months.append({'label': first.strftime('%b'), 'year': first.year, 'name': first.strftime('%B %Y'), 'things': due,
                       # For the hover card: each thing with its dot, its day and how far off it is.
                       'tips': [{'colour': TIP_COLOURS[t['tone']], 'name': t['name'],
                                 'detail': f"{t['date'].day} {t['date']:%b} · {t['when']}"} for t in due]})
    service = next((r for r in rows if r['item'].is_service), None)
    return {
        'rows': rows,
        'groups': [{'key': key, 'title': title, 'rows': by_group[key]} for key, title in GROUPS if by_group[key]],
        'counts': {'overdue': sum(r['status'] == 'overdue' for r in rows),
                   'soon': sum(r['status'] == 'due_soon' for r in rows),
                   'ok': len(by_group['ok']), 'unknown': len(by_group['unknown'])},
        'late': [t for t in things if t['date'] < today],
        'ahead': [t for t in things if today <= t['date'] < horizon],
        'later': [t for t in things if t['date'] >= horizon],
        'months': months,
        'maker_items': sum(r['maker'] for r in rows),
        # For "the same day as the last service", offered when setting when
        # untracked items were last done.
        'last_service': ({'date': service['st']['basis_date'], 'mileage': service['st']['basis_mileage']}
                         if service and service['st']['basis_date'] else None),
    }
