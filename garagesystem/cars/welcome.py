"""What the register told us about a car, laid out to be read: every fact in
groups (found), and the few slides that greet a car just added (slides).

The car's page and the phone app show the same of both, so the words are
made here and neither has any of its own. Only what is known is said: a
group, a slide or a line with nothing in it isn't there."""
from datetime import date, datetime, timedelta

from garagesystem.cars.facts import car_facts
from garagesystem.cars.status import tidy_caps

NEW_FOR = timedelta(days=14)        # how long what we found stays at the front of the car's page
EVENT_TYPES = {'nct': 'NCT', 'tax': 'Tax', 'insurance': 'Insurance', 'service': 'Service'}     # what each thing to add is logged as


def _day(d):
    return f'{d.day} {d:%b %Y}' if d else None


def _kg(n):
    return f'{n:,} kg' if n else None


def _taxed(basis):
    """'PRIVATE vehicle taxed on CO2 (NEDC)' as 'Private, on CO₂ (NEDC)'."""
    said = (basis or '').strip()
    if said.upper() == 'VEHICLE TAXED AS GOODS':
        return 'Goods vehicle'
    return said.replace('PRIVATE vehicle taxed on ', 'Private, on ').replace('CO2', 'CO₂').replace('C.C.', 'engine size') or None


def _county(car):
    from garagesystem.cars.utils import parse_irish_plate
    plate = parse_irish_plate(car.registration or '')
    county = str(plate.get('county') or '') if plate.get('parsed') else ''
    return None if county.startswith('Unknown') else county or None


def _engine(car, facts):
    if facts.get('engine_cc'):
        return f"{facts['engine_cc']:,} cc"
    size = str(car.engine_size or '').strip()
    return size if size not in ('', '0', '0.0', '0cc') else None


def _nct_due(car, facts):
    """The register's date, until a test has been logged here: from then on it is an old one."""
    return None if any(e.event_type == 'NCT' for e in car.service_events) else facts.get('nct_due_date')


def is_new(car, now=None):
    return bool(car.date_added) and car.date_added > (now or datetime.utcnow()) - NEW_FOR


def found(car):
    """[(group, [(label, value)])], everything the register said."""
    facts = car_facts(car)
    if not facts:
        return []
    here = facts.get('first_registered_ireland')
    colour = facts.get('colour')
    if colour and (car.color or '').strip() and colour.lower() != car.color.strip().lower():
        colour += f' (you have {car.color.strip()})'
    power = ' / '.join(x for x in (f"{facts['power_bhp']} bhp" if facts.get('power_bhp') else '',
                                   f"{facts['power_kw']} kW" if facts.get('power_kw') else '') if x)
    groups = [
        ('Its History', [
            ('First registered', _day(facts.get('first_registered'))),
            ('Registered in Ireland', _day(here)),
            ('Imported', 'Yes' if facts.get('imported') else 'No' if facts.get('imported') is False else None),
            ('Came from', tidy_caps(facts.get('country')) if facts.get('imported') else None),
            ('County', _county(car)),
            ('Owners', facts.get('owners')),
            ('Last sold', _day(facts.get('last_sold'))),
        ]),
        ('The Car', [
            ('Version', car.variant),
            ('Body', (facts.get('body_type') or '').title()),
            ('Doors', facts.get('doors')),
            ('Seats', facts.get('seats')),
            ('Colour', colour),
            ('Empty weight', _kg(facts.get('kerb_kg'))),
            ('Fully loaded', _kg(facts.get('gross_kg'))),
        ]),
        ('Engine', [
            ('Fuel', car.fuel_type),
            ('Size', _engine(car, facts)),
            ('Power', power or None),
            ('Gearbox', car.transmission),
            ('Gears', facts.get('gears')),
            ('CO₂', f"{facts['co2_gkm']} g/km" if facts.get('co2_gkm') is not None else None),
        ]),
        ('On The Road', [
            ('NCT due', _day(_nct_due(car, facts))),
            ('Taxed as', _taxed(facts.get('tax_basis'))),
        ]),
    ]
    kept = [(name, [(label, str(value)) for label, value in rows if value not in (None, '')]) for name, rows in groups]
    return [(name, rows) for name, rows in kept if rows]


def _still_to_add(car):
    """What only the owner can tell us and hasn't yet, as (key, words)."""
    kinds = {e.event_type for e in car.service_events}
    facts = car_facts(car)
    return [(key, words) for key, words, known in (
        ('mileage', 'Current mileage', car.latest_mileage),
        ('nct', 'Last test', 'NCT' in kinds or facts.get('nct_due_date')),
        ('tax', 'Motor tax renewal', 'Tax' in kinds),
        ('insurance', 'Insurance renewal', 'Insurance' in kinds),
        ('service', 'Last service', 'Service' in kinds),
    ) if not known]


def slides(car, today=None):
    """The greeting for a car just added: [] when the register gave too
    little to make one worth stopping for. Each is a dict with a key and a
    title, and what it has of: text, numbers, chips, steps, rows, todo."""
    from garagesystem.cars.tax import motor_tax_estimate
    facts = car_facts(car)
    if not facts:
        return []
    today = today or date.today()
    make, model = tidy_caps(car.make), tidy_caps(car.model)
    # "Your Defender", but "Your Saab 9-3": a number needs its make to read as a car.
    with_make = not model or any(c.isdigit() for c in model)
    out = [{'key': 'hello', 'title': 'Meet Your ' + ' '.join(x for x in (make if with_make else '', model) if x),
            'text': ' · '.join(str(x) for x in (car.year, None if with_make else make, car.variant) if x)}]

    engine = facts.get('engine_cc')
    numbers = [n for n in (
        {'label': 'Power', 'value': facts.get('power_bhp'), 'unit': 'bhp'},
        {'label': 'Engine', 'value': engine, 'unit': 'cc'},
        {'label': 'Weight', 'value': facts.get('kerb_kg'), 'unit': 'kg'},
        {'label': 'CO₂', 'value': facts.get('co2_gkm'), 'unit': 'g/km'},
    ) if n['value'] is not None]
    chips = [str(x) for x in (
        (facts.get('body_type') or '').title(), car.fuel_type, car.transmission,
        f"{facts['gears']} gears" if facts.get('gears') else None, f"{facts['doors']} doors" if facts.get('doors') else None,
        f"{facts['seats']} seats" if facts.get('seats') else None, facts.get('colour')) if x]
    if numbers:
        out.append({'key': 'numbers', 'title': 'Under The Bonnet', 'numbers': numbers, 'chips': chips})

    first, here = facts.get('first_registered'), facts.get('first_registered_ireland')
    steps = [(d, words) for d, words in (
        (first, 'First registered' + (f" in {_from(facts)}" if here and facts.get('country') else '')),
        (here, 'Came to Ireland'),
        (facts.get('last_sold'), 'Last sold'),
        (car.date_added.date() if car.date_added else today, 'Joined your garage')) if d]
    if len(steps) > 2:
        owners = facts.get('owners')
        out.append({'key': 'life', 'title': 'Its Life So Far',
                    'text': f"{owners} owner{'' if owners == 1 else 's'}" if owners else None,
                    'steps': [{'date': d.isoformat(), 'when': _day(d), 'what': words} for d, words in sorted(steps, key=lambda s: s[0])]})

    tax = motor_tax_estimate(car, facts, today)
    nct = _nct_due(car, facts)
    rows = [(label, value) for label, value in (
        ('NCT was due' if nct and nct < today else 'NCT due', _day(nct)),
        ('Motor tax', f"About €{tax['annual']:,} a year" if tax else None)) if value]
    todo = [{'key': key, 'what': words} for key, words in _still_to_add(car)]
    if rows or todo:
        out.append({'key': 'next', 'title': "What's Next", 'rows': [{'label': a, 'value': b} for a, b in rows], 'todo': todo})
    return out if len(out) > 1 else []


def _from(facts):
    where = tidy_caps(facts['country'])
    return f'the {where}' if where.startswith('United') else where
