"""A car's past, laid out for the Past life tab and the history check page:
the life chart, who kept it, how it was taxed, its tests, and its numbers."""
from datetime import date

from garagesystem.cars import cartell, inflation, reports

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


def life_chart(report, own=()):
    """The car's mileage over its whole life with what happened marked on it:
    {'line': [{'x', 'y', 'source'}], 'marks': [{'label', 'colour', 'style',
    'points': [{'x', 'y', 'what', 'detail'}]}]}. `own` adds the owner's own
    readings as (date, km). Marks sit on the line at an estimated mileage."""
    line = {p['x']: p for p in reports.readings_of(report)}
    if report.mileage:
        day = report.date_added.date().isoformat()
        line.setdefault(day, {'x': day, 'y': report.mileage, 'source': 'This check'})
    for when, km in own:
        line[when.isoformat()] = {'x': when.isoformat(), 'y': km, 'source': 'Your reading'}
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
    return {'line': line, 'marks': marks}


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
        numbers.append({'label': 'Age', 'big': _length(first, today), 'sub': f'first registered {reports.day_text(first)}'})
    new_price = ((details.get('import_export_data') or {}).get('irish_data') or {}).get('mrrp')
    if isinstance(new_price, (int, float)) and new_price > 0:
        # In today's money where the year is known, and the car's worth as a share of that.
        today_price = inflation.todays_money(new_price, first.year) if first else None
        against = today_price or new_price
        sub = [f"€{round(today_price, -2):,.0f} in today's money" if today_price else '',
               f"worth about {round(worth['retail'] / against * 100)}% of that now" if worth and worth.get('retail') else '']
        numbers.append({'label': 'Price new', 'big': f'€{new_price:,.0f}', 'sub': ' · '.join(x for x in sub if x)})
    if first and car.latest_mileage and (today - first).days > 365:
        numbers.append({'label': 'Over its life', 'big': f'{round(car.latest_mileage / ((today - first).days / 365.25)):,} km',
                        'sub': 'a year, on average'})
    guide = details.get('cartell_intelligence_guide') or {}
    owners = identity.get('number_owners')
    if isinstance(owners, int):
        usual = guide.get('average_previous_owners')
        sub = [f'{len(keepers)} keepers counting the trade' if len(keepers) > owners else '',
               f'others like it average {usual + 1:.0f}' if isinstance(usual, (int, float)) else '']
        numbers.append({'label': 'Owners', 'big': str(owners), 'sub': ' · '.join(x for x in sub if x)})
    if isinstance(guide.get('vehicle_parc_qty'), int):
        numbers.append({'label': 'Still on the road', 'big': str(guide['vehicle_parc_qty']), 'sub': 'like it in Ireland'})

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
    }


def technical(report):
    """The technical data a history check carries, for the Specification tab:
    [(heading, [(label, value)])], empty values left out."""
    details = _details(report)
    perf, tech = details.get('performance_data') or {}, details.get('technical_data') or {}
    size, tyres = details.get('dimension_capacities_data') or {}, details.get('wheel_tyre_data') or {}

    def unit(value, suffix):
        return f'{value:,} {suffix}' if isinstance(value, (int, float)) else ''

    def at_rpm(value, suffix, rpm):
        return unit(value, suffix) + (f' at {rpm:,} rpm' if unit(value, suffix) and isinstance(rpm, (int, float)) else '')

    cylinders = ' '.join(str(x) for x in (tech.get('cylinder_arrangement'), tech.get('number_cylinders')) if x)
    front, rear = tyres.get('tyre_size_front'), tyres.get('tyre_size_rear')
    sections = [
        ('Engine and drive', [
            ('Engine code', tech.get('engine_code')), ('Cylinders', cylinders), ('Valve gear', tech.get('valve_gear')),
            ('Aspiration', tech.get('aspiration')), ('Fuel delivery', tech.get('fuel_delivery')),
            ('Power', at_rpm(perf.get('power_bhp'), 'bhp', perf.get('power_rpm'))),
            ('Torque', at_rpm(perf.get('torque_nm'), 'Nm', perf.get('torque_rpm'))),
            ('Top speed', unit(perf.get('max_speed_kmh'), 'km/h')),
            ('0 to 100 km/h', unit(perf.get('acceleration_0to62_mph_seconds'), 'seconds')),
            ('Gears', tech.get('number_gears')), ('Driven wheels', perf.get('driving_axle')),
            ('Particulate filter', {True: 'Yes', False: 'No'}.get(tech.get('has_diesel_particulate_filter'), '')),
        ]),
        ('Size, wheels and tyres', [
            ('Length', unit(size.get('vehicle_length_mm'), 'mm')), ('Width', unit(size.get('vehicle_width_mm'), 'mm')),
            ('Height', unit(size.get('vehicle_height_mm'), 'mm')), ('Fuel tank', unit(size.get('fuel_capacity_litres'), 'litres')),
            ('Boot', unit(size.get('bootspace_litres'), 'litres')),
            ('Tyres', front if front == rear else ' / '.join(x for x in (front, rear) if x)),
            ('Tyre type', tyres.get('tyre_type_front')), ('Rims', tyres.get('rim_size_front_inch')),
            ('Wheels', tyres.get('wheel_type_front')),
        ]),
    ]
    return [(heading, [(label, value) for label, value in rows if value not in (None, '')]) for heading, rows in sections
            if any(value not in (None, '') for _, value in rows)]


def everything(report):
    """The whole report as plain tables, for reading top to bottom:
    [(chapter, [{'title', 'columns', 'rows', 'flags'}])]. Cartell's own page
    when we have read it; otherwise the lists in the answer we were sent."""
    page = cartell.chapters(report)
    if page:
        return page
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
