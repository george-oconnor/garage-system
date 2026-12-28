"""A car's past, laid out for the Past life tab and the history check page:
the life chart, who kept it, how it was taxed, its tests, and its numbers."""
from datetime import date

from garagesystem.cars import cartell, inflation, reports
from garagesystem.cars.utils import add_months
from garagesystem.units import MPG_PER_L100, dist, economy_unit, in_miles

KEEPER_COLOURS = {'Private': '#1c91d4', 'Garage': '#f59e0b', 'Company': '#7c3aed', 'Unknown': '#a8b4c2'}
TAX_COLOURS = {'Private': '#1c91d4', 'Hackney': '#f59e0b', 'Goods': '#7c3aed'}
TAX_NAMES = {'Hackney': 'Taxi (hackney)'}
TEST_NAMES = {'nct': 'NCT', 'cvrt': 'Commercial test (CVRT)'}
# The marks on the life chart: (kind, legend, colour, Chart.js point style)
MARKS = (('sold', 'Registered or sold', '#198754', 'star'), ('test', 'Test passed', '#0dcaf0', 'triangle'),
         ('tax', 'Tax class changed', '#6c757d', 'rect'), ('change', 'Colour or body changed', '#f59e0b', 'rectRot'),
         ('ad', 'Advertised', '#7c3aed', 'circle'), ('check', 'History checked', '#94a3b8', 'crossRot'))


def _details(report):
    return (report.result.get('report_details') or {}).get('report_details') or {}


details_of = _details      # the plain details of a check, for the templates


def _length(start, end):
    days = (end - start).days
    if days < 60:
        return f"{days} day{'' if days == 1 else 's'}"
    if days < 730:
        return f'{round(days / 30.44)} months'
    years = days / 365.25
    return f'{years:.0f} years' if years >= 10 or abs(years - round(years)) < .15 else f'{years:.1f} years'


def _months(start, end):
    """'Apr 2012 to Apr 2022', 'Jan 2024' when it began and ended in one
    month, 'Feb 2026 to now' when it has not ended."""
    if end is None:
        return f'{start:%b %Y} to now'
    return f'{start:%b %Y}' if (start.year, start.month) == (end.year, end.month) else f'{start:%b %Y} to {end:%b %Y}'


def test_history(report, first=None):
    """Every roadworthiness pass in a history check, NCT and commercial test
    together, newest first: [{'date', 'kind' ('nct' or 'cvrt'), 'name',
    'said' (what the date is), 'until' (commercial tests), 'gap' (months
    since the NCT before), 'long' (the gap is longer than the rules allow)}].
    `first` is the day the car was first registered: a car under ten years
    old is tested every two years, an older one every year."""
    details = _details(report)
    found = []
    for test in (details.get('nct_details') or {}).get('nct_pass_dates_list') or []:
        when = reports._iso((test or {}).get('test_date'))
        if when is None:
            continue
        gap = test.get('interval_months') if isinstance(test.get('interval_months'), (int, float)) else None
        allowed = 24 if first and (when - first).days < 3653 else 12
        found.append({'date': when, 'kind': 'nct', 'name': TEST_NAMES['nct'], 'said': 'Passed', 'until': None,
                      'gap': gap, 'long': bool(gap and gap > allowed + 3)})
    for recorded, until in reports.commercial_tests(details):
        found.append({'date': recorded, 'kind': 'cvrt', 'name': TEST_NAMES['cvrt'], 'said': 'Passed', 'until': until,
                      'gap': None, 'long': False})
    found.sort(key=lambda t: t['date'], reverse=True)
    # A commercial test is yearly. Its gap is counted from the test before
    # it, whichever kind that was, so both kinds read the same way.
    for test, before in zip(found, found[1:]):
        if test['kind'] == 'cvrt':
            test['gap'] = round((test['date'] - before['date']).days / 30.44)
            test['long'] = test['gap'] > 12 + 3
    return found


def _span(start, end, what):
    """One uncovered stretch. `what` is 'No tax' or 'No test'; the hover
    reads "No test for 10 months" with the dates under it."""
    months = round((end - start).days / 30.44)
    length = f"{months} month{'' if months == 1 else 's'}" if months < 24 else f'{months / 12:.1f} years'.replace('.0 ', ' ')
    return {'from': start.isoformat(), 'to': end.isoformat(), 'title': f'{what} for {length}',
            'detail': f'{reports.day_text(start)} to {reports.day_text(end)}'}


def gaps(report, since=None):
    """The stretches a history check leaves uncovered, for two thin lanes
    along the foot of the life chart: [{'label', 'colour', 'spans':
    [{'from', 'to', 'title', 'detail'}]}], a group left out when it has none.

    Untaxed: a disc lasts twelve months at most, so when one ran out more
    than twelve months after the one before, the months in between had no
    tax. Untested: a pass that came later than the rules allow after the
    pass before it, from the day the car fell due to the day it passed.
    Both are what the records show, not proof the car was on the road."""
    details = _details(report)
    first = reports._iso((details.get('vehicle_identity') or {}).get('first_registration_date'))
    discs = tax_history(report, since or first or date(1900, 1, 1))['discs']
    untaxed = []
    for disc, before in zip(discs, discs[1:]):
        start, end = before['expires'], add_months(disc['expires'], -12)
        if disc['untaxed'] >= 2 and start < end and (since is None or end > since):
            untaxed.append(_span(start, end, 'No tax'))
    tests = test_history(report, first)
    untested = []
    for test, before in zip(tests, tests[1:]):
        if not test['long']:
            continue
        allowed = 24 if test['kind'] == 'nct' and first and (test['date'] - first).days < 3653 else 12
        start = before['until'] or add_months(before['date'], allowed)
        if start < test['date']:
            untested.append(_span(start, test['date'], 'No test'))
    found = [{'label': 'No tax on record', 'colour': '#d92d20', 'spans': untaxed[::-1]},
             {'label': 'No test in date', 'colour': '#d97706', 'spans': untested[::-1]}]
    return [group for group in found if group['spans']]


def earlier_tests(car):
    """Odometer readings from tests before the owner had the car, taken off a
    certificate they uploaded, newest first: [{'date', 'km', 'since' (the
    distance covered since the reading before, in words)}]."""
    start = car.records_start
    logs = sorted((l for l in car.mileage_logs if l.certificate_event_id and start and l.date < start), key=lambda l: l.date)
    rows = []
    for before, log in zip([None] + logs, logs):
        since = ''
        if before is not None and log.mileage >= before.mileage:
            months = max(round((log.date - before.date).days / 30.44), 1)
            span = 'a year' if months == 12 else f'{months} months'
            since = f'{dist(log.mileage - before.mileage)} in {span}'
        rows.append({'date': log.date, 'km': log.mileage, 'since': since})
    return rows[::-1]


def life_chart(report, own=()):
    """The car's mileage over its whole life with what happened marked on it:
    {'line': [{'x', 'y', 'source'}], 'marks': [{'label', 'colour', 'style',
    'points': [{'x', 'y', 'what', 'detail'}]}], 'gaps': see gaps()}. `own` adds the owner's own
    readings as (date, km) or (date, km, where it came from). Marks sit on the line at an
    estimated mileage."""
    line = {p['x']: p for p in reports.readings_of(report)}
    if report.mileage:
        day = report.date_added.date().isoformat()
        line.setdefault(day, {'x': day, 'y': report.mileage, 'source': 'This check'})
    for when, km, *source in own:
        line[when.isoformat()] = {'x': when.isoformat(), 'y': km, 'source': source[0] if source else 'Your reading'}
    line = [line[day] for day in sorted(line)]
    anchors = [(date.fromisoformat(p['x']), p['y']) for p in line]

    def at(when):
        if not anchors:
            return 0
        if when <= anchors[0][0]:
            return anchors[0][1]
        for (d1, y1), (d2, y2) in zip(anchors, anchors[1:]):
            if d1 <= when <= d2:
                return round(y1 + (y2 - y1) * ((when - d1).days / max((d2 - d1).days, 1)))
        return anchors[-1][1]

    events = reports.history_timeline(report)
    marks = []
    for kind, label, colour, style in MARKS:
        points = [{'x': e['date'].isoformat(), 'y': at(e['date']), 'what': e['what'], 'detail': e['detail']}
                  for e in reversed(events) if e['kind'] == kind or (kind == 'sold' and e['kind'] == 'reg')]
        if points:
            marks.append({'label': label, 'colour': colour, 'style': style, 'points': points})
    return {'line': line, 'marks': marks, 'gaps': gaps(report, anchors[0][0] if anchors else None)}


def past_life(car, report, worth=None, today=None):
    """Everything the Past life tab draws, from one history check."""
    today = today or date.today()
    details = _details(report)
    identity = details.get('vehicle_identity') or {}
    first = reports._iso(identity.get('first_registration_date'))
    begin = first or date(car.year or today.year, 1, 1)

    # Who kept it
    keepers = cartell.keepers(report, today)
    for index, keeper in enumerate(keepers):
        keeper['colour'] = KEEPER_COLOURS[keeper['type']]
        keeper['length'] = _length(keeper['start'], keeper['end'] or today)
        keeper['when'] = _months(keeper['start'], keeper['end'])
        keeper['you'] = index == len(keepers) - 1
        if keeper['doubt']:
            sold, recorded, fixed = keeper.get('sold'), keeper.get('recorded'), keeper.get('fixed')
            why = ', which is before the car was first registered' if sold and first and sold < first else ''
            if fixed:
                keeper['doubt_why'] = (
                    f"Cartell has this sale as {reports.day_text(sold)}{why}. The day and month look swapped: read as "
                    f"{reports.day_text(fixed)} it fits, since the sale was recorded on {reports.day_text(recorded)}. "
                    f"This page uses {reports.day_text(fixed)}.")
            else:
                keeper['doubt_why'] = (
                    (f"Cartell's records date this sale {reports.day_text(sold)}{why}, so it marks the date as one that "
                     "does not fit. " if sold else 'Cartell marks the date of this sale as one that does not fit. ')
                    + (f'This page uses the day the sale was recorded instead: {reports.day_text(recorded)}.' if recorded else ''))
    cartell.spans(keepers, today, begin)

    # How it was taxed
    eras = []
    for change in (details.get('tax_class_changes') or {}).get('tax_class_timeline') or []:
        start = reports._iso(change.get('tax_class_change_date'))
        name = str(change.get('vehicle_taxation_class') or '').capitalize()
        if start and name:
            eras.append({'start': start, 'label': TAX_NAMES.get(name, name), 'colour': TAX_COLOURS.get(name, '#a8b4c2')})
    eras.sort(key=lambda e: e['start'])
    if eras and eras[0]['start'] > begin:
        eras.insert(0, {'start': begin, 'label': 'Not on record', 'colour': '#d5dde6'})
    for era, following in zip(eras, eras[1:] + [None]):
        era['length'] = _length(era['start'], following['start'] if following else today)
        era['when'] = _months(era['start'], following['start'] if following else None)
    cartell.spans(eras, today, begin)

    # Tests passed: one list of both kinds, and a square for each year
    passes = test_history(report, first)
    by_year = {}
    for test in reversed(passes):
        by_year.setdefault(test['date'].year, []).append(test)
    tests = [{'year': year, 'kind': by_year[year][-1]['kind'] if year in by_year else None,
              'what': ' and '.join(dict.fromkeys(t['name'] for t in by_year.get(year, [])))}
             for year in range(begin.year, today.year + 1)]

    # Its numbers
    numbers = []
    if first:
        numbers.append({'label': 'Age', 'big': _length(first, today), 'sub': f'first registered {reports.day_text(first)}', 'aside': ''})
    new_price = ((details.get('import_export_data') or {}).get('irish_data') or {}).get('mrrp')
    if isinstance(new_price, (int, float)) and new_price > 0:
        # In today's money, where the year is known.
        today_price = inflation.todays_money(new_price, first.year) if first else None
        numbers.append({'label': 'Price new', 'big': f'€{new_price:,.0f}',
                        'sub': f"€{round(today_price, -2):,.0f} in today's money" if today_price else '',
                        'aside': f'€{round(today_price, -2):,.0f} today' if today_price else ''})
    if first and car.latest_mileage and (today - first).days > 365:
        numbers.append({'label': 'Over its life', 'big': dist(car.latest_mileage / ((today - first).days / 365.25)),
                        'sub': 'a year, on average', 'aside': 'a year'})
    guide = details.get('cartell_intelligence_guide') or {}
    owners = identity.get('number_owners')
    if isinstance(owners, int):
        usual = guide.get('average_previous_owners')
        numbers.append({'label': 'Owners', 'big': str(owners),
                        'sub': (f'Average across others like it is {usual:.0f} owners'
                                if isinstance(usual, (int, float)) else ''),
                        'aside': f'others average {usual:.0f}' if isinstance(usual, (int, float)) else ''})
    # The answer also carries `vehicle_parc_qty`, "the number of vehicles of this type in operation
    # in Ireland". Cartell's own report does not print it and nothing says how narrow "this type"
    # is (29 for a 2007 Range Rover), so it is not shown.

    def listing(item, day_key):
        price = item.get('advertised_price')
        url = str(item.get('vehicle_details_page_url') or '')
        return {'title': item.get('advert_heading') or 'Advert', 'price': f'€{price:,.0f}' if isinstance(price, (int, float)) else '',
                'when': reports.day_text(item.get(day_key)), 'status': item.get('advert_status') or item.get('source') or '',
                'url': url if url.startswith('https://') else ''}

    return {
        'report': report, 'begin': begin, 'end': today, 'numbers': numbers,
        'keepers': keepers, 'keeper_types': [t for t in KEEPER_COLOURS if any(k['type'] == t for k in keepers)],
        'keeper_colours': KEEPER_COLOURS, 'eras': eras, 'ticks': cartell.year_ticks(begin, today),
        'changes': [c for c in cartell.changes(report)], 'tests': tests, 'passes': len(passes), 'test_list': passes,
        'test_kinds': [(kind, name, sum(1 for t in passes if t['kind'] == kind)) for kind, name in TEST_NAMES.items()
                       if any(t['kind'] == kind for t in passes)],
        'adverts': [listing(i, 'first_seen_date') for i in details.get('previous_listings_list') or [] if isinstance(i, dict)],
        'similar': [listing(i, 'last_seen_date') for i in details.get('similar_listings_list') or [] if isinstance(i, dict)],
        'has_page': bool(cartell.tables(report)), 'flagged': cartell.flagged(report),
        'notes': cartell.explained(report, first),
        'tax': tax_history(report, begin, today),
        'tax_now': details.get('tax_details') or {},
    }


def _plain(value):
    return '' if value is None or str(value).strip().upper() in ('', 'N/A') else str(value).strip()


def fuel_economy(report):
    """Official fuel figures from Cartell's page: [(cycle, litres per 100 km,
    miles per gallon)]. Cartell prints "N/A" for mpg; it is worked out here."""
    found = []
    for table in cartell.tables(report, 'Environmental'):
        columns = [c.lower().replace(' ', '') for c in table['columns']]
        if 'l/100km' not in columns:
            continue
        for row in table['rows']:
            try:
                litres = float(row[columns.index('l/100km')])
            except (ValueError, IndexError):
                continue
            if litres > 0:
                found.append((row[0].capitalize(), litres, round(MPG_PER_L100 / litres, 1)))
    return found


def technical(report):
    """The technical data a history check carries, for the Specification tab:
    [(heading, [(label, value)])], empty values left out. It describes the
    model, not this one car."""
    details = _details(report)
    perf, tech = details.get('performance_data') or {}, details.get('technical_data') or {}
    size, tyres = details.get('dimension_capacities_data') or {}, details.get('wheel_tyre_data') or {}

    def unit(value, suffix):
        return f'{value:,} {suffix}' if isinstance(value, (int, float)) else ''

    def both(value, suffix, other, other_suffix, rpm=None):
        text = unit(value, suffix)
        if text and isinstance(other, (int, float)):
            text += f' ({other:,} {other_suffix})'
        return text + (f' at {rpm:,} rpm' if text and isinstance(rpm, (int, float)) else '')

    def pair(first, second):
        return ' · '.join(str(x) for x in (first, second) if x)

    speed = [(perf.get('max_speed_kmh'), 'km/h'), (perf.get('max_speed_mph'), 'mph')]
    if in_miles() and isinstance(speed[1][0], (int, float)):
        speed.reverse()                 # both are shown, their own unit first

    def used(litres, mpg):
        both_ways = (f'{litres:g} L/100km', f'{mpg:g} mpg')
        first, second = both_ways[::-1] if economy_unit() == 'mpg' else both_ways
        return f'{first} ({second})'

    cylinders = ' '.join(str(x) for x in (tech.get('cylinder_arrangement'), tech.get('number_cylinders')) if x)
    sections = [
        ('Performance', [
            ('Power', both(perf.get('power_bhp'), 'bhp', perf.get('power_kw'), 'kW', perf.get('power_rpm'))),
            ('Torque', both(perf.get('torque_nm'), 'Nm', perf.get('torque_lbft'), 'lb ft', perf.get('torque_rpm'))),
            ('Top speed', both(*speed[0], *speed[1])),
            ('0 to 100 km/h', unit(perf.get('acceleration_0to62_mph_seconds'), 'seconds')),
            ('Driven wheels', perf.get('driving_axle')), ('Drive type', perf.get('drive_type_desc')),
        ]),
        ('Engine and gearbox', [
            ('Engine code', tech.get('engine_code')), ('Cylinders', cylinders),
            ('Valves per cylinder', tech.get('valves_per_cylinder')), ('Valve gear', tech.get('valve_gear')),
            ('Bore', unit(tech.get('engine_bore_mm'), 'mm')), ('Stroke', unit(tech.get('engine_stroke_mm'), 'mm')),
            ('Aspiration', tech.get('aspiration')), ('Fuel system', tech.get('fuel_delivery')),
            ('Particulate filter', {True: 'Yes', False: 'No'}.get(tech.get('has_diesel_particulate_filter'), '')),
            ('Gears', tech.get('number_gears')),
        ]),
        ('Fuel economy', [(cycle, used(litres, mpg)) for cycle, litres, mpg in fuel_economy(report)]),
        ('Size and capacity', [
            ('Length', unit(size.get('vehicle_length_mm'), 'mm')), ('Width', unit(size.get('vehicle_width_mm'), 'mm')),
            ('Height', unit(size.get('vehicle_height_mm'), 'mm')), ('Fuel tank', unit(size.get('fuel_capacity_litres'), 'litres')),
            ('Boot', unit(size.get('bootspace_litres'), 'litres')),
            ('Head room, front', unit(size.get('head_room_front_mm'), 'mm')), ('Head room, rear', unit(size.get('head_room_rear_mm'), 'mm')),
            ('Hip room, front', unit(size.get('hip_room_front_mm'), 'mm')), ('Hip room, rear', unit(size.get('hip_room_rear_mm'), 'mm')),
            ('Shoulder room, front', unit(size.get('shoulder_room_front_mm'), 'mm')),
            ('Shoulder room, rear', unit(size.get('shoulder_room_rear_mm'), 'mm')),
        ]),
        ('Wheels and tyres', [
            ('Front tyres', pair(tyres.get('tyre_size_front'), tyres.get('tyre_type_front'))),
            ('Rear tyres', pair(tyres.get('tyre_size_rear'), tyres.get('tyre_type_rear'))),
            ('Front wheels', pair(tyres.get('rim_size_front_inch'), tyres.get('wheel_type_front'))),
            ('Rear wheels', pair(tyres.get('rim_size_rear_inch'), tyres.get('wheel_type_rear'))),
        ]),
    ]
    return [(heading, [(label, value) for label, value in rows if value not in (None, '')]) for heading, rows in sections
            if any(value not in (None, '') for _, value in rows)]


def equipment(report):
    """What the model came with as standard, as the history check lists it:
    [(heading, [(item, value)])]. Options fitted to this one car are not in
    it, which is why it can disagree with the car."""
    details = _details(report)
    groups = (('Equipment', 'equipment_data_list'), ('Lights and brakes', 'lights_brakes_data_list'),
              ('Safety and comfort', 'safety_comfort_data'))
    found = []
    for heading, key in groups:
        rows = [(str(i.get('item')), _plain(i.get('item_value'))) for i in details.get(key) or []
                if isinstance(i, dict) and i.get('item')]
        rows = [(item, value) for item, value in rows if value]
        if rows:
            found.append((heading, rows))
    return found


def tax_history(report, begin, today=None):
    """Motor tax on record, for a card like the test history:
    {'discs': [{'expires', 'recorded', 'gap' (months since the disc before
    ran out), 'long'}] newest first, 'years': [{'year', 'months', 'state'
    ('full', 'part' or 'none')}], 'gaps'}.

    The gap is counted from one expiry to the next, as Cartell does: tax can
    be paid late and still cover the time since the last disc, so the day it
    was recorded says nothing about a gap. A disc lasts twelve months at
    most, so anything over that between expiries went untaxed."""
    today = today or date.today()
    discs = []
    for disc in _details(report).get('tax_dates_list') or []:
        expires = reports._iso((disc or {}).get('tax_expiry_date'))
        if expires is None:
            continue
        gap = disc.get('tax_interval_months')
        discs.append({'expires': expires, 'recorded': reports._iso(disc.get('tax_recorded_date')),
                      'gap': gap if isinstance(gap, (int, float)) else None})
    discs.sort(key=lambda d: d['expires'], reverse=True)
    covered = set()
    for disc, before in zip(discs, discs[1:] + [None]):
        if before is None:
            disc['gap'] = None          # nothing earlier to measure from
        elif disc['gap'] is None:
            disc['gap'] = round((disc['expires'] - before['expires']).days / 30.44)
        disc['long'] = bool(disc['gap'] and disc['gap'] > 12 + 3)
        disc['untaxed'] = max(0, int(disc['gap']) - 12) if disc['gap'] else 0
        year, month = disc['expires'].year, disc['expires'].month
        for _ in range(int(min(disc['gap'] or 12, 12))):
            if (year, month) >= (begin.year, begin.month):
                covered.add((year, month))
            year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    years = []
    for year in range(begin.year, today.year + 1):
        possible = [m for m in range(1, 13) if (begin.year, begin.month) <= (year, m)]
        months = sum((year, m) in covered for m in possible)
        years.append({'year': year, 'months': months,
                      'state': 'none' if not months else 'full' if months == len(possible) else 'part'})
    return {'discs': discs, 'years': years, 'gaps': sum(d['long'] for d in discs)}


def _tidy(tables):
    """Cartell's tables, made readable: mpg worked out where it prints
    "N/A" beside a litres figure, and a run of small tables that share their
    columns (its timeline has one per year) joined into one table with a
    heading row for each."""
    tidied = []
    for table in tables:
        table = dict(table, rows=[list(row) for row in table['rows']])
        columns = [c.lower().replace(' ', '') for c in table['columns']]
        if 'mpg' in columns and 'l/100km' in columns:
            for row in table['rows']:
                try:
                    litres = float(row[columns.index('l/100km')])
                except (ValueError, IndexError):
                    continue
                if litres > 0 and not _plain(row[columns.index('mpg')]):
                    row[columns.index('mpg')] = f'{MPG_PER_L100 / litres:.1f}'
        tidied.append(table)
    shared = tidied[0]['columns'] if tidied else []
    if len(tidied) >= 3 and shared and all(t['columns'] == shared for t in tidied):
        return [{'title': '', 'columns': shared, 'rows': [], 'flags': [],
                 'groups': [{'title': t['title'], 'rows': t['rows'], 'flags': t['flags']} for t in tidied]}]
    return tidied


def everything(report):
    """The whole report as plain tables, for reading top to bottom:
    [(chapter, [{'title', 'columns', 'rows', 'flags'}])]. Cartell's own page
    when we have read it; otherwise the lists in the answer we were sent."""
    page = cartell.chapters(report)
    if page:
        return [(chapter, _tidy(tables)) for chapter, tables in page]
    details = _details(report)

    def table(title, columns, rows):
        rows = [[('' if cell is None else str(cell)) for cell in row] for row in rows]
        return {'title': title, 'columns': columns, 'rows': rows, 'flags': []} if rows else None

    def pairs(title, items):
        return table(title, [], [(i.get('item'), i.get('item_value')) for i in items or [] if isinstance(i, dict)])

    day = reports.day_text
    nct = details.get('nct_details') or {}
    chapters = [
        ('Tests', [
            table('NCT passes', ['Passed', 'Months since the last'],
                  [(day(t.get('test_date')), t.get('interval_months')) for t in nct.get('nct_pass_dates_list') or []]),
            table('NCT due dates', ['Due'], [(day(d),) for d in nct.get('nct_schedule_list') or []]),
            table('Commercial tests', ['Recorded', 'Valid to'],
                  [(day(recorded), day(until)) for recorded, until in reports.commercial_tests(details)]),
        ]),
        ('Tax', [
            table('Tax class changes', ['Changed', 'Class'],
                  [(day(c.get('tax_class_change_date')), str(c.get('vehicle_taxation_class') or '').capitalize())
                   for c in (details.get('tax_class_changes') or {}).get('tax_class_timeline') or []]),
            table('Tax discs', ['Ran out', 'Recorded', 'Months'],
                  [(day(t.get('tax_expiry_date')), day(t.get('tax_recorded_date')), t.get('tax_interval_months'))
                   for t in details.get('tax_dates_list') or []]),
        ]),
        ('Technical', [table(heading, [], rows) for heading, rows in technical(report)]),
        ('Equipment', [pairs('Equipment', details.get('equipment_data_list')),
                       pairs('Lights and brakes', details.get('lights_brakes_data_list')),
                       pairs('Safety and comfort', details.get('safety_comfort_data'))]),
        ('Warranty', [table('When new', ['Cover', 'Months', 'Km', 'Now'],
                            [(name.replace('_', ' ').capitalize(), w.get('warranty_months'),
                              f"{w['warranty_km']:,}" if isinstance(w.get('warranty_km'), int) else '', w.get('warranty_expiry_date'))
                             for name, w in (details.get('warranty_data') or {}).items() if isinstance(w, dict)])]),
        ('Previous checks', [table('', ['Date', 'Check', 'Asked by'],
                                   [(day(s.get('date_of_search')), s.get('type_of_search'), s.get('customer_type'))
                                    for s in details.get('previous_searches_list') or []])]),
    ]
    return [(name, [t for t in tables if t]) for name, tables in chapters if any(tables)]
