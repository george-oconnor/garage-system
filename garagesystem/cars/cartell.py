"""Cartell's web copy of a history check.

The history check we buy through One Auto comes back with a link to Cartell's
own page for the report. That page holds things the API answer leaves out:
the sale history, who the car passed between, colour and body type changes,
and Cartell's year-by-year timeline. We read the page once, keep its tables
with the report, and build the car's past from them. Reading it costs nothing:
it is the report already paid for.
"""
import json
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

import requests
from flask import current_app

from garagesystem import db

RETRY_AFTER = timedelta(days=1)


class _Tables(HTMLParser):
    """Collects every table on the page, with the chapter heading above it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chapter, self.tables, self.open, self.row, self.cell, self.h2, self.skip = '', [], [], None, None, None, 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style'):
            self.skip += 1
        elif tag == 'h2':
            self.h2 = []
        elif tag == 'table':
            self.open.append({'chapter': self.chapter, 'rows': []})
        elif tag == 'tr' and self.open:
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = {'text': [], 'head': tag == 'th', 'alert': 'alert' in (attrs.get('class') or '').split()}

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
        elif tag == 'h2' and self.h2 is not None:
            self.chapter, self.h2 = ' '.join(''.join(self.h2).split()), None
        elif tag in ('td', 'th') and self.cell is not None and self.row is not None:
            self.cell['text'] = ' '.join(''.join(self.cell['text']).split())
            self.row.append(self.cell)
            self.cell = None
        elif tag == 'tr' and self.row is not None and self.open:
            if self.row:
                self.open[-1]['rows'].append(self.row)
            self.row = None
        elif tag == 'table' and self.open:
            self.tables.append(self.open.pop())

    def handle_data(self, data):
        if self.skip:
            return
        if self.h2 is not None:
            self.h2.append(data)
        if self.cell is not None:
            self.cell['text'].append(data)


def parse_page(text):
    """The page's tables as [{'chapter', 'title', 'columns', 'rows', 'flags'}].
    `flags` lists the [row, column] of cells Cartell marked as doubtful."""
    parser = _Tables()
    parser.feed(text)
    tables = []
    for found in parser.tables:
        rows, title, columns = found['rows'], '', []
        if rows and len(rows[0]) == 1 and rows[0][0]['head']:
            title, rows = rows[0][0]['text'], rows[1:]
        if rows and len(rows[0]) > 1 and all(c['head'] for c in rows[0]):
            columns, rows = [c['text'] for c in rows[0]], rows[1:]
        if not rows:
            continue
        tables.append({
            'chapter': found['chapter'], 'title': title, 'columns': columns,
            'rows': [[c['text'] for c in row] for row in rows],
            'flags': [[r, c] for r, row in enumerate(rows) for c, cell in enumerate(row) if cell['alert']],
        })
    return tables


def _url(report):
    url = (report.result.get('report_details') or {}).get('car_history_check_report_public_url') or ''
    parts = urlparse(url)
    host = (parts.hostname or '').lower()
    # Only ever Cartell's own site, over https.
    return url if parts.scheme == 'https' and (host == 'cartell.ie' or host.endswith('.cartell.ie')) else None


def ensure_page(report):
    """Read Cartell's page for this report if we have not got it yet. Tries
    at most once a day, and never raises: the report works without it."""
    if report.kind != 'history_check' or report.status != 'ready':
        return
    if not current_app.config.get('CARTELL_PAGE_FETCH', not current_app.testing):
        return
    kept = report.result.get('cartell_page') or {}
    if kept.get('tables'):
        return
    try:
        if kept.get('tried') and datetime.fromisoformat(kept['tried']) > datetime.utcnow() - RETRY_AFTER:
            return
    except ValueError:
        pass
    url = _url(report)
    if not url:
        return
    page = {'tried': datetime.utcnow().isoformat(timespec='seconds')}
    try:
        answer = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=12)
        if answer.status_code == 200:
            page['tables'] = parse_page(answer.text)
        else:
            page['error'] = f'HTTP {answer.status_code}'
    except requests.RequestException as error:
        page['error'] = type(error).__name__
    try:
        data = json.loads(report.raw_response)
        data['result']['cartell_page'] = page
        report.raw_response = json.dumps(data)
        db.session.commit()
    except (ValueError, KeyError, TypeError):
        db.session.rollback()


def tables(report, chapter=None):
    found = (report.result.get('cartell_page') or {}).get('tables') or []
    return [t for t in found if chapter is None or t['chapter'] == chapter]


def _table(report, chapter, title):
    return next((t for t in tables(report, chapter) if t['title'].lower() == title.lower()), None)


def _day(text):
    try:
        return datetime.strptime((text or '').strip()[:10], '%d-%m-%Y').date()
    except ValueError:
        return None


def swapped(sold, recorded):
    """A sale date with its day and month the other way round, when that is
    what makes it fit: a real date on the day the sale was recorded or up to
    two months before. 12-01-2007 recorded on 06-12-2007 was 1 Dec 2007,
    typed as month then day."""
    if sold is None or recorded is None or sold.day > 12 or sold.day == sold.month:
        return None
    other = date(sold.year, sold.day, sold.month)
    return other if timedelta(0) <= recorded - other <= timedelta(days=62) else None


def keepers(report, today=None):
    """Everyone the car has passed through, oldest first, from the sale
    history: [{'start', 'end' (None for the current keeper), 'type' (Private,
    Garage, Company or Unknown), 'sale' ('Private to garage'), 'held',
    'doubt', 'fixed' (the sale date with day and month put right),
    'inferred' (the type comes from the next sale's record)}]. Garages and companies in the trade are in here, which is why
    there are more keepers than registered owners."""
    sales = _table(report, 'Owner History', 'Sale History')
    if not sales:
        return []
    kinds = {_day(row[1]): row[0] for row in (_table(report, 'Owner History', 'Sale Type History') or {'rows': []})['rows']
             if len(row) > 1}
    found = []
    for index, row in enumerate(sales['rows']):
        if len(row) < 3:
            continue
        sold, recorded = _day(row[0]), _day(row[2])
        # A sale date Cartell doubts (before the car existed, say) is read with its day and month the
        # other way round if that makes it fit; failing that it gives way to the day it was recorded.
        doubt = [index, 0] in sales['flags']
        fixed = swapped(sold, recorded) if doubt else None
        start = fixed or (recorded if doubt and recorded else (sold or recorded))
        if start is None:
            continue
        sale = kinds.get(recorded, '')
        kind = sale.rsplit(' to ', 1)[-1].strip().capitalize() if sale else 'Unknown'
        seller = sale.split(' to ', 1)[0].strip().lower() if ' to ' in sale else ''
        found.append({'start': start, 'sold': sold, 'recorded': recorded, 'held': row[1], 'doubt': doubt, 'fixed': fixed,
                      'seller': seller.capitalize() if seller in ('private', 'garage', 'company') else '',
                      'bought_from': {'private': 'a private owner', 'garage': 'a garage', 'company': 'a company'}.get(seller, ''),
                      'type': kind if kind in ('Private', 'Garage', 'Company') else 'Unknown',
                      'sale': sale.capitalize() if sale and sale.lower() != 'unknown' else ''})
    found.sort(key=lambda k: (k['recorded'] or k['start'], k['start']))
    for keeper, following in zip(found, found[1:] + [None]):
        keeper['end'] = max(following['start'], keeper['start']) if following else None
        # "Private to garage" on the next sale says who this keeper was, when its own sale did not.
        keeper['inferred'] = bool(following and keeper['type'] == 'Unknown' and following['seller'])
        if keeper['inferred']:
            keeper['type'] = following['seller']
    return found


def changes(report):
    """What has changed about the car itself, oldest first:
    [{'date', 'what' ('Colour'), 'value' ('Black'), 'first' (True for the
    value it started with)}]."""
    found = []
    for table in tables(report, 'Vehicle History'):
        if [c.lower() for c in table['columns']] != ['change date', 'value']:
            continue
        rows = sorted((r for r in ((_day(row[0]), row[1]) for row in table['rows'] if len(row) > 1) if r[0]),
                      key=lambda r: r[0])
        for index, (when, value) in enumerate(rows):
            found.append({'date': when, 'what': table['title'].capitalize(), 'value': value.capitalize(), 'first': index == 0})
    return sorted(found, key=lambda c: c['date'])


def flagged(report):
    """The rows Cartell highlights: [{'chapter', 'title', 'cells': [{'name',
    'text', 'marked'}]}]. It highlights a date that does not fit and a long
    gap between tests or tax discs."""
    found = []
    for table in tables(report):
        for row in sorted({r for r, c in table['flags']}):
            cells = table['rows'][row]
            names = table['columns'] if len(table['columns']) == len(cells) else [''] * len(cells)
            found.append({'chapter': table['chapter'], 'title': table['title'] or table['chapter'],
                          'cells': [{'name': name.lower(), 'text': cell, 'marked': [row, column] in table['flags']}
                                    for column, (name, cell) in enumerate(zip(names, cells)) if cell]})
    return found


def _say(day):
    return f'{day.day} {day:%b %Y}'


def _about(start, end):
    months = max(1, round((end - start).days / 30.44))
    return f"{months} month{'' if months == 1 else 's'}"


def _minus(text):
    """'-5 Months' as words: 'minus 5 months'."""
    return text.strip().lower().replace('-', 'minus ')


def _before(rows, column, when):
    """The newest date in a column that is earlier than `when`."""
    earlier = [d for d in (_day(r[column]) for r in rows if len(r) > column) if d and d < when]
    return max(earlier) if earlier else None


def _late_test(rows, row, first):
    when = _day(rows[row][0])
    if when is None:
        return None
    before = _before(rows, 0, when)
    rule = ''
    if first:
        rule = (' A car over ten years old is tested every year.' if (when - first).days >= 3653
                else ' A car under ten years old is tested every two years.')
    if before is None:
        return {'head': f'NCT pass, {when:%b %Y}',
                'text': f'It passed on {_say(when)}. Cartell gives the interval as {rows[row][1].lower()}.{rule}'}
    return {'head': f'Long gap before the {when:%b %Y} NCT',
            'text': f'It passed on {_say(when)}, {_about(before, when)} after the pass before it on {_say(before)}.{rule}'}


def _tax_gap(rows, row, first):
    expires, recorded = _day(rows[row][0]), _day(rows[row][1])
    if expires is None or recorded is None:
        return None
    before = _before(rows, 0, expires)
    if before is None:
        since = f', about {_about(first, recorded)} after the car was first registered' if first and recorded > first else ''
        return {'head': 'First tax disc on record',
                'text': f'The earliest tax on record was taken out on {_say(recorded)}{since}. Nothing before that is on record.'}
    if recorded <= before:
        return None
    years = str(before.year) if before.year == recorded.year else f'{before.year} to {recorded.year}'
    return {'head': f'Gap in motor tax, {years}',
            'text': f'Tax ran out on {_say(before)} and was next taken out on {_say(recorded)}, about {_about(before, recorded)} '
                    'later. The car may have been off the road, or untaxed, in between.'}


def _odd_sale(rows, row, flags, first):
    def backwards(index):
        return 0 <= index < len(rows) and [index, 1] in flags and rows[index][1].strip().startswith('-')

    sold, recorded = _day(rows[row][0]), _day(rows[row][2])
    if [row, 0] in flags and sold:
        why = f', which is before the car was first registered ({_say(first)})' if first and sold < first else ''
        knock = next((rows[i][1].strip().lower() for i in (row + 1, row - 1) if backwards(i)), '')
        fixed = swapped(sold, recorded)
        if fixed:
            also = f' The same slip is why Cartell shows the keeper before as having the car for {_minus(knock)}.' if knock else ''
            return {'head': 'A sale date with the day and month swapped',
                    'text': f'Cartell has one sale as {_say(sold)}{why}. Read the other way round it is {_say(fixed)}, '
                            f'which fits: the sale was recorded on {_say(recorded)}. This page uses {_say(fixed)}.{also}'}
        used = f' It was recorded on {_say(recorded)}, so that is the date this page uses.' if recorded else ''
        also = (f' Because of it, Cartell also shows the keeper before as having the car for {_minus(knock)}.') if knock else ''
        return {'head': "A sale date that can't be right" if why else "A sale date that doesn't fit",
                'text': f'One sale is dated {_say(sold)}{why}.{used}{also}'}
    if backwards(row):
        if any([i, 0] in flags for i in (row - 1, row + 1)):
            return {}    # said with the sale date that caused it
        return {'head': 'Sale dates out of order',
                'text': f'One keeper shows as having the car for {_minus(rows[row][1])}, which means two sale dates are out of order.'}
    return None


def explained(report, first=None):
    """What Cartell highlights, said in plain words: [{'head', 'text'}].
    It highlights a long gap between tests or between tax discs, and a sale
    date that does not fit. `first` is the day the car was first registered.
    Anything it highlights that is not one of those is shown as it prints it."""
    found = []
    for table in tables(report):
        rows, flags, title = table['rows'], table['flags'], (table['title'] or '').lower()
        for row in sorted({r for r, c in flags}):
            cells, note = rows[row], None
            if title == 'nct pass dates' and len(cells) >= 2:
                note = _late_test(rows, row, first)
            elif title == 'tax dates' and len(cells) >= 3:
                note = _tax_gap(rows, row, first)
            elif title == 'sale history' and len(cells) >= 3:
                note = _odd_sale(rows, row, flags, first)
            if note is None:
                names = table['columns'] if len(table['columns']) == len(cells) else [''] * len(cells)
                note = {'head': (table['title'] or table['chapter']).capitalize(),
                        'text': ' · '.join(f'{name.lower()} {cell}'.strip() for name, cell in zip(names, cells) if cell)}
            if note:
                found.append(note)
    return found


def chapters(report):
    """The whole page, for showing as it is: [(chapter, [tables])]."""
    grouped = []
    for table in tables(report):
        if not grouped or grouped[-1][0] != table['chapter']:
            grouped.append((table['chapter'], []))
        grouped[-1][1].append(table)
    return grouped


def spans(starts, end, begin=None):
    """Lay dated starts along a bar from the first start (or `begin`) to
    `end`: each {'start', ...} gains 'left' and 'width' in percent and 'end'."""
    starts = sorted(starts, key=lambda s: s['start'])
    if not starts:
        return []
    begin = begin or starts[0]['start']
    whole = max((end - begin).days, 1)
    for item, following in zip(starts, starts[1:] + [None]):
        stop = item.get('end') or (following['start'] if following else end)
        item['until'] = stop if following or item.get('end') else None
        item['left'] = round(max((item['start'] - begin).days, 0) / whole * 100, 2)
        item['width'] = round(max((stop - item['start']).days, 0) / whole * 100, 2)
    return starts


def year_ticks(begin, end, every=5):
    """Year labels for under a bar: [{'year', 'left'}]."""
    whole = max((end - begin).days, 1)
    first = begin.year + (1 if (begin.month, begin.day) != (1, 1) else 0)
    years = [y for y in range(first, end.year + 1) if y % every == 0] or [end.year]
    return [{'year': y, 'left': round((date(y, 1, 1) - begin).days / whole * 100, 2)} for y in years]
