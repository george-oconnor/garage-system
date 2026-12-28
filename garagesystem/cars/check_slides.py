"""A full History Check told as a few slides: the verdict first, then who has
had the car, its mileage, its tests, what it is worth and what deserves a
second look.

Like the slides that greet a new car (cars.welcome), the words are made here
and the report's page and the phone app show the same. Only what the check
really says is said: a slide with nothing in it isn't there, and a question
the check left open is never answered as if it were clear."""
from datetime import date, datetime

from garagesystem.cars import past as pasts, reports
from garagesystem.cars.status import tidy_caps
from garagesystem.cars.welcome import NEW_FOR
from garagesystem.units import distance_unit, number

# Lighter than the report page's: these are drawn on dark blue.
KEEPERS = {'Private': '#5cc0f5', 'Garage': '#fbbf4d', 'Company': '#c4a5fb', 'Unknown': '#a8b4c2'}
TESTS = {'nct': ('NCT', '#5cc0f5'), 'cvrt': ('Commercial test', '#fbbf4d')}
MOST_NOTES = 4


def _many(n, one):
    return f"{n} {one}{'' if n == 1 else 's'}"


def is_new(report, now=None):
    return report.date_added > (now or datetime.utcnow()) - NEW_FOR


def _verdict(found):
    """The three questions a check is bought for."""
    asked = (('Finance owed', found['finance'], 'None', 'Yes', 'Finance Is Owed On It'),
             ('Written off', found['written_off'], 'Never', 'Yes', 'It Has Been Written Off'),
             ('Mileage', found['mileage_wrong'], 'Consistent', "Doesn't add up", "Its Mileage Doesn't Add Up"))
    bad = [title for _, flag, _, _, title in asked if flag]
    if all(flag is None for _, flag, *_ in asked):
        return None
    if bad:
        title, tone = bad[0] if len(bad) == 1 else f'{len(bad)} Things To Know First', 'bad'
    elif all(flag is False for _, flag, *_ in asked):
        title, tone = 'The Big Three Are Clear', 'good'
    else:
        title, tone = 'What The Check Says', None
    return {'key': 'verdict', 'title': title, 'tone': tone, 'checks': [
        {'label': label, 'value': 'Not stated' if flag is None else worse if flag else good,
         'tone': None if flag is None else 'bad' if flag else 'good'} for label, flag, good, worse, _ in asked]}


def _owners(found, past, guide):
    owners, keepers = found['owners'], past['keepers']
    if not owners and len(keepers) < 2:
        return None
    usual = guide.get('average_previous_owners')
    slide = {'key': 'owners', 'title': 'Who Has Had It'}
    if owners:
        slide['numbers'] = [{'label': 'Owner' if owners == 1 else 'Owners', 'value': owners, 'unit': ''}]
        if isinstance(usual, (int, float)) and round(usual) >= 1:
            slide['text'] = f'Cars like it average {usual:.0f}'
    if len(keepers) > 1:
        slide['bar'] = [{'label': k['type'], 'colour': KEEPERS[k['type']], 'left': k['left'], 'width': k['width'],
                         'when': k['when'], 'length': k['length']} for k in keepers]
        slide['ticks'] = [{'label': str(t['year']), 'left': t['left']} for t in past['ticks']]
        slide['legend'] = [{'label': kind, 'colour': KEEPERS[kind]} for kind in past['keeper_types']]
        longest = max(keepers, key=lambda k: ((k['end'] or past['end']) - k['start']).days)
        slide['rows'] = [{'label': 'Kept longest', 'value': longest['length']},
                         {'label': 'Last changed hands', 'value': f"{keepers[-1]['start']:%b %Y}"}]
    return slide


def _mileage(report, past):
    line = [(date.fromisoformat(p['x']), p['y']) for p in (pasts.life_chart(report) or {}).get('line') or []]
    if len(line) < 2 or not line[-1][1]:
        return None
    (begin, _), (end, km) = line[0], line[-1]
    days, most = max((end - begin).days, 1), max(y for _, y in line)
    age = (end - past['begin']).days
    return {'key': 'mileage', 'title': 'The Road So Far',
            'numbers': [{'label': f'On {_many(len(line), "reading")}', 'value': number(km), 'unit': distance_unit()}],
            'text': f'About {round(number(km) / (age / 365.25), -2):,.0f} {distance_unit()} a year' if age > 365 else None,
            # Where each reading sits across and up the chart, 0 to 100.
            'chart': [{'date': day.isoformat(), 'km': y, 'x': round((day - begin).days / days * 100, 2),
                       'y': round(y / most * 100, 2)} for day, y in line],
            'ticks': [{'label': str(begin.year), 'left': 0}, {'label': str(end.year), 'left': 100}]}


def _tests(past, today):
    if not past['passes']:
        return None
    passed = [t['year'] for t in past['tests'] if t['kind']]
    # A car isn't tested until it is four; the year still running isn't missed until it is over.
    begin = min(passed[0], past['begin'].year + 4)
    years = [t for t in past['tests'] if t['year'] >= begin and (t['kind'] or t['year'] < today.year)]

    def in_date(year):
        """Whether a year with no pass was covered by the one before: a car under ten is tested every two years."""
        after = [t for t in past['test_list'] if t['date'].year > year]
        before = [t for t in past['test_list'] if t['date'].year < year]
        if not before:
            return False
        return not after[-1]['long'] if after else year == before[0]['date'].year + 1 and year < past['begin'].year + 10
    squares = [{'year': t['year'], 'what': TESTS[t['kind']][0] if t['kind'] else 'Not due' if in_date(t['year']) else None,
                'colour': TESTS[t['kind']][1] if t['kind'] else None} for t in years]
    legend = [{'label': TESTS[kind][0], 'colour': TESTS[kind][1]} for kind, *_ in past['test_kinds']]
    if any(s['what'] is None for s in squares):
        legend.append({'label': 'No test in date', 'colour': None})
    return {'key': 'tests', 'title': 'Put To The Test',
            'numbers': [{'label': 'Test passed' if past['passes'] == 1 else 'Tests passed', 'value': past['passes'], 'unit': ''}],
            'text': f"The last in {past['test_list'][0]['date']:%B %Y}",
            'years': squares, 'legend': legend if len(legend) > 1 else []}


def _worth(car, report, found, past):
    # The car's own page may have averaged this with a valuation: the same figure is given here.
    figures = reports.worth(car) if reports.latest(car, 'history_check') is report else None
    if not figures or figures['source'] == 'range':        # with no one figure for the car, this report's own
        figures = {'retail': found['retail'], 'trade': found['trade']}
    numbers = [{'label': label, 'value': round(value), 'unit': '', 'prefix': '€'} for label, value in (
        ('From a dealer', figures['retail']), ('As a trade-in', figures['trade'])) if isinstance(value, (int, float)) and value > 0]
    if not numbers:
        return None
    new = next((n for n in past['numbers'] if n['label'] == 'Price new'), None)
    rows = [{'label': f"New in {past['begin'].year}", 'value': new['big']}] if new else []
    if new and new['aside']:
        rows.append({'label': "New, in today's money", 'value': new['aside'].replace(' today', '')})
    return {'key': 'worth', 'title': "What It's Worth", 'numbers': numbers, 'rows': rows}


def _notes(past):
    heads = [n['head'] for n in past['notes']]
    if not heads:
        return None
    shown = heads if len(heads) <= MOST_NOTES + 1 else heads[:MOST_NOTES]
    more = len(heads) - len(shown)
    return {'key': 'notes', 'title': 'One Thing To Note' if len(heads) == 1 else 'A Few Things To Note',
            'text': 'It is not a finding against the car' if len(heads) == 1 else 'None is a finding against the car',
            'points': shown + ([f'And {more} more in the report'] if more else [])}


def slides(car, report, today=None):
    """[] for a check that isn't ready or says too little. Each is a dict
    with a key and a title, and what it has of: tone, text, numbers, checks,
    bar, chart, years, ticks, legend, rows, points."""
    found = reports.check_summary(car, report)
    if found is None:
        return []
    today = today or date.today()
    past = pasts.past_life(car, report, today=today)
    details = pasts.details_of(report)
    make, model = tidy_caps(car.make), tidy_caps(car.model)
    with_make = not model or any(c.isdigit() for c in model)
    age = next((n['big'] for n in past['numbers'] if n['label'] == 'Age'), None)
    hello = {'key': 'hello', 'title': ('The Story Of This ' if car.watching else 'The Story Of Your ')
             + (' '.join(x for x in (make if with_make else '', model) if x) or 'Car'),
             'text': ' · '.join(x for x in (age, _many(found['owners'], 'owner') if found['owners'] else None,
                                            _many(past['passes'], 'test') + ' passed' if past['passes'] else None) if x)}
    told = [s for s in (_verdict(found), _owners(found, past, details.get('cartell_intelligence_guide') or {}),
                        _mileage(report, past), _tests(past, today), _worth(car, report, found, past), _notes(past)) if s]
    return [{k: v for k, v in s.items() if v not in (None, '', [])} for s in [hello] + told] if told else []
