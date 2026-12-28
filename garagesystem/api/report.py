"""A report a car holds, laid out for the phone app to draw on its own screen.

The report's page (templates/cars/report.html) decides what is said and in
what order, but for a History Check's fact cards, which come sooner here; this
says the same as a list of plain blocks, so the app needs no knowledge of any
one kind of report. Each block is {'kind', 'title', 'note', 'rows', ...}:

  tiles    a few headline figures: rows of {title, value, detail, tone}
  facts    label and value pairs: rows of {title, value, tone, note}
  rows     a list: rows of {title, detail, value, when, pill, tone, colour,
           group, note, link, lists: [{title, items}]}
  notes    things to read: rows of {title, detail}
  figures  a valuation: rows of {title, value}, and `scale`, the six figures
           along a bar as {title, value, colour, at (0 to 100), on}
  chart    mileage over the car's life: `line` of {date, km, source} and
           `marks` of {title, colour, points: [{date, km, what, detail}]}
  table    a chapter of the provider's own tables: `tables` of {title,
           columns, groups: [{title, rows, flags}]}
  text     a sentence, in `note`

`strip` on a block is a square for each year: {label, tone}. `open` false
means the block starts folded away. A tone is good, bad, warn or absent.
Everything is text ready to show: the app formats nothing.
"""
from datetime import date as _date
from itertools import groupby

from garagesystem.cars import check_slides, past as pasts, reports
from garagesystem.cars.reports import day_text


def _euro(n):
    return f'€{int(n):,}' if isinstance(n, (int, float)) and not isinstance(n, bool) else None


def _said(value):
    """A value as text, or None for one there is nothing to say about."""
    return None if value is None or value == '' else str(value)


def _block(kind, title=None, rows=None, note=None, **more):
    block = {'kind': kind, 'title': title, 'note': note, 'rows': [_trim(r) for r in rows or []]}
    block.update({k: v for k, v in more.items() if v is not None})
    return block


def _trim(row):
    return {k: v for k, v in row.items() if v not in (None, '', [])}


def _facts(title, pairs, note=None):
    rows = [{'title': label, 'value': _said(value)} for label, value in pairs if _said(value)]
    return _block('facts', title, rows, note) if rows else None


def _months(n):
    return f"{int(n)} month{'' if int(n) == 1 else 's'} after the last"


def _yes(flag):
    return 'Yes' if flag is True else ('No' if flag is False else None)


def _cap(text):
    return str(text or '').capitalize() or None


def document(car, report, kind, refunded=None):
    """The whole answer for one report: what it is, anything to say before
    its contents (`notice`), and its blocks."""
    doc = {
        'id': report.id, 'car_id': car.id, 'key': report.kind, 'name': kind.name,
        'date': report.date_added.date().isoformat(), 'mileage': report.mileage, 'status': report.status,
        'notice': None, 'lead': None, 'blocks': [], 'action': None, 'link': None, 'footnote': None,
        'slides': [], 'greet': False,
    }
    if report.status == 'pending':
        doc['notice'] = {'text': 'The provider is still preparing this report. It usually takes under a minute.'}
    elif report.status == 'failed':
        text = 'This report could not be fetched' + (f': {report.error}' if report.error else '') + '.'
        if refunded is not None:
            text += f' You have been refunded €{refunded:.2f}.'
        doc['notice'] = {'text': text, 'tone': 'bad'}
    elif report.status == 'expired':
        hours = reports.KEEP_HOURS.get(report.kind, 24)
        doc['notice'] = {'text': f'This report was yours to read for {hours} hours and is no longer held.'}
    elif report.status == 'ready':
        _LAYOUTS.get(report.kind, lambda *a: None)(doc, car, report)
        doc['blocks'] = [b for b in doc['blocks'] if b]
    return doc


def _register(doc, car, report):
    doc['lead'] = (f'Everything the vehicle register holds for this registration, as of '
                   f'{day_text(report.date_added)}. Your own entries on the car were not changed.')
    doc['blocks'] = [_facts(heading, pairs) for heading, pairs in reports.register_sections(report)]
    if not any(doc['blocks']):
        doc['notice'] = {'text': 'The register returned no details.'}


def _valuation(doc, car, report):
    value = reports.valuation_figures(report)
    now, future = value['now'], value['future']
    if not now:
        doc['notice'] = {'text': 'The provider had no valuation for this car.'}
        return
    described = report.result.get('vehicle_desc')
    doc['lead'] = (f'Valued as {described}. ' if described else '') + 'A guide from Brego market data, not an offer.'
    for heading, figures in (('Today', now), ('In a Year', future)):
        if not figures:
            continue
        doc['blocks'].append(_block(
            'figures', heading,
            [{'title': 'To buy from a dealer', 'value': _euro(figures.get('retail_average')) or '—'},
             {'title': 'As a trade-in', 'value': _euro(figures.get('trade_average')) or '—'}],
            f"at {figures['mileage']:,} km" if isinstance(figures.get('mileage'), int) else None,
            scale=[{'title': p['label'], 'value': _euro(p['value']), 'colour': p['colour'], 'at': p['pct'],
                    'on': bool(p['shown'])} for p in figures.get('points') or []]))
    mine, later = now.get('retail_average'), (future or {}).get('retail_average')
    if isinstance(mine, (int, float)) and isinstance(later, (int, float)):
        doc['blocks'].append(_block('text', note=f'Expected to lose about {_euro(mine - later)} over the year.'))
    first = reports.checks_value(car)
    if first:
        rows = []
        for label, ours, theirs in (('To buy from a dealer', now.get('retail_average'), first['retail']),
                                    ('As a trade-in', now.get('trade_average'), first['trade'])):
            if isinstance(ours, (int, float)) and isinstance(theirs, (int, float)):
                rows.append({'title': label, 'detail': f'This valuation {_euro(ours)} · History check {_euro(theirs)}',
                             'value': 'The same' if ours == theirs
                             else f"{_euro(abs(ours - theirs))} {'higher' if ours > theirs else 'lower'}"})
        if rows:
            doc['blocks'].append(_block('rows', 'Beside Your History Check', rows,
                                        f"History check of {day_text(first['report'].date_added)}"))


def _schedule(doc, car, report):
    rows = reports.schedule_rows(report)
    if not rows:
        doc['notice'] = {'text': "The manufacturer's schedule for this car came back empty."}
        return
    doc['action'] = {'label': "Add to This Car's Schedule",
                     'about': 'Sets the regular service interval and adds the other items. '
                              'Items you already have are left alone.'}
    shown = []
    for row in rows:
        tasks, parts = row['tasks'], row['parts']
        lists = []
        if tasks and row['tasks_new']:
            lists.append({'title': f'Jobs and checks ({len(tasks)})',
                          'items': [f"{t.get('task_action') or ''}: {t.get('task_description') or ''}".strip(': ')
                                    for t in tasks]})
        if parts:
            lists.append({'title': 'Parts', 'items': [
                str(p.get('part_desc'))
                + (f" (maker's number {p['oe_part_number']})" if p.get('oe_part_number') else '')
                + (': ' + ', '.join(str(b) for b in p['brands']) if isinstance(p.get('brands'), list) and p['brands'] else '')
                for p in parts]})
        shown.append({'title': row['interval'] or 'Service', 'pill': 'Service' if row['regular'] else None,
                      'detail': row['name'], 'value': f"{row['hours']} h labour" if row['hours'] else None,
                      'note': 'The same jobs and checks as above.' if tasks and not row['tasks_new'] else None,
                      'lists': lists})
    doc['blocks'].append(_block('rows', None, shown))


def _dealer_history(doc, car, report):
    visits = reports.history_rows(report)
    if not visits:
        doc['notice'] = {'text': 'The manufacturer has no dealer services on record for this car.'}
        return
    doc['action'] = {'label': "Add These to the Car's Events", 'about': 'Dates that already have a service are skipped.'}
    doc['blocks'].append(_block('rows', None, [
        {'when': day_text(v['date']), 'title': v['garage'] or 'Dealer service',
         'detail': ' · '.join(x for x in (v['address'], ', '.join(v['items'])) if x),
         'value': f"{v['mileage']:,} km" if v['mileage'] else None} for v in visits]))


def _build_sheet(doc, car, report):
    built = reports.build_facts(report)
    left = reports.time_left(report)
    doc['lead'] = ('How the car left the factory. It may differ from the car today: a respray or a changed '
                   'gearbox shows on the register, not here.')
    doc['blocks'].append(_facts('As Built at the Factory', built['rows'], f'Here for another {left}' if left else None))
    options = [o for o in report.result.get('options') or [] if isinstance(o, dict)]
    rows = [{'title': str(o.get('factory_desc') or '').capitalize()
             + (f": {o['additional_desc']}" if o.get('additional_desc') else ''),
             'value': _said(o.get('factory_code'))} for o in options]
    doc['blocks'].append(_block('rows', 'Factory Options', rows,
                                f'{len(options)} listed, as the manufacturer wrote them' if options
                                else 'No options were listed.'))


# ── The History Check ───────────────────────────────────────

def _verdict(bad, good_word, bad_word):
    if bad is None:
        return {'value': 'Not stated'}
    return {'value': bad_word, 'tone': 'bad'} if bad else {'value': good_word, 'tone': 'good'}


def _year(year):
    return "'%02d" % (year % 100)


def _history_check(doc, car, report):
    outer = report.result.get('report_details') or {}
    details = outer.get('report_details') or {}
    doc['slides'], doc['greet'] = check_slides.slides(car, report), check_slides.is_new(report)
    findings = reports.check_summary(car, report)
    past = pasts.past_life(car, report, reports.worth(car))
    # On a phone there is no side column for the fact cards, so they come before the long lists.
    cards = [b for b in _check_facts(details) if b]
    facts = [b for b in cards if b['kind'] == 'facts']
    if past and findings:
        _past(doc, car, report, findings, past, facts)
    else:
        doc['blocks'] += facts
    doc['blocks'] += [b for b in cards if b['kind'] != 'facts']
    if outer.get('car_history_check_report_public_url'):
        doc['link'] = {'label': "Open It on Cartell's Site", 'url': outer['car_history_check_report_public_url']}
    if outer.get('car_history_check_report_id'):
        doc['footnote'] = f"Cartell report {outer['car_history_check_report_id']}"
    everything = pasts.everything(report)
    if everything:
        doc['blocks'].append(_block('text', 'Everything in the Report', note=None if past and past['has_page'] else (
            "Cartell's own copy of this report, with the sale history, could not be read just now and will be "
            'tried again tomorrow. These are the lists in the answer we were sent.')))
    for chapter, tables in everything:
        doc['blocks'].append(_block('table', chapter, open=False, tables=[
            {'title': t.get('title') or None, 'columns': list(t.get('columns') or []),
             'groups': [{'title': (g.get('title') or None) if t.get('groups') else None,
                         'rows': [[str(cell) for cell in row] for row in g.get('rows') or []],
                         'flags': [list(f) for f in g.get('flags') or []]}
                        for g in (t.get('groups') or [t])]} for t in tables]))


def _past(doc, car, report, check, past, facts):
    """The past-life view's blocks, with the fact cards after the headline figures."""
    blocks = doc['blocks']
    blocks.append(_block('tiles', None, [
        dict(_verdict(check['finance'], 'None', 'Yes'), title='Finance owed'),
        dict(_verdict(check['written_off'], 'Never', 'Yes'), title='Written off'),
        dict(_verdict(check['mileage_wrong'], 'Consistent', "Doesn't add up"), title='Mileage',
             detail=f"{check['readings']} readings" if check['readings'] else None),
        {'title': 'Tests passed', 'value': str(past['passes']), 'detail': f"since {past['begin'].year}"}]))
    if past['notes']:
        count = len(past['notes'])
        blocks.append(_block(
            'notes', f"Cartell highlights {count} {'thing' if count == 1 else 'things'} in this report.",
            [{'title': n['head'], 'detail': n['text']} for n in past['notes']],
            'None is a finding against the car. Each is a gap or a date worth a second look.', open=False))
    if past['numbers']:
        blocks.append(_block('tiles', None, [{'title': n['label'], 'value': n['big'], 'detail': n['aside']}
                                             for n in past['numbers']]))
    blocks += facts
    life = pasts.life_chart(report)
    if life and life['line']:
        blocks.append(_block(
            'chart', 'Its Life in One Picture',
            line=[{'date': p['x'], 'km': p['y'], 'source': p.get('source')} for p in life['line']],
            marks=[{'title': m['label'], 'colour': m['colour'],
                    'points': [{'date': p['x'], 'km': p['y'], 'what': p['what'], 'detail': p['detail'] or None}
                               for p in m['points']]} for m in life['marks']]))

    # Who has had it, newest first
    keepers = past['keepers']
    rows = []
    for index, k in enumerate(reversed(keepers)):
        said = k['type'] + (' (going by the next sale)' if k.get('inferred') else '')
        if index == len(keepers) - 1:
            said += ' · first registered'
        elif k.get('bought_from'):
            said += f" · bought from {k['bought_from']}"
        if k.get('doubt'):
            said += ' · sale date corrected' if k.get('fixed') else ' · Cartell doubts the sale date'
        rows.append({'title': k['when'], 'pill': 'You' if k.get('you') else None, 'detail': said, 'value': k['length'],
                     'colour': k['colour'], 'tone': 'warn' if k.get('doubt') and not k.get('fixed') else None,
                     'note': k.get('doubt_why') if k.get('doubt') else None})
    owners = check['owners'] or 'registered'
    blocks.append(_block('rows', 'Who Has Had It', rows, (
        "From Cartell's sale history. Garages and companies in the trade are listed too, so there are more keepers "
        f'here than the {owners} owners on the register.') if keepers else (
        f"The register counts {check['owners'] or 'an unknown number of'} owners. The date each one bought the car "
        "is on Cartell's own copy of the report, which could not be read just now.")))

    # Tests
    both = len(past['test_kinds']) > 1
    blocks.append(_block(
        'rows', 'Test History',
        [{'title': t['name'], 'detail': f"{t['said']} {day_text(t['date'])}",
          'value': _months(t['gap']) if t['gap'] else None, 'pill': 'Long gap' if t['gap'] and t['long'] else None,
          'tone': 'warn' if t['gap'] and t['long'] else None} for t in past['test_list']],
        ('A new car is not tested for its first four years.' + (
            ' It has both kinds because its tax class changed: private cars take the NCT, goods vehicles the '
            'commercial test.' if both else '')) if past['test_list'] else 'No test passes on record.',
        strip=[{'label': _year(t['year']), 'tone': 'good' if t['kind'] else None} for t in past['tests']]
        if past['test_list'] else None))

    # Tax
    tax = past['tax']
    if tax and tax['discs']:
        blocks.append(_block(
            'rows', 'Tax History',
            [{'title': f"Taxed to {day_text(d['expires'])}",
              'detail': f"Recorded {day_text(d['recorded'])}" if d['recorded'] else None,
              'value': _months(d['gap']) if d['gap'] else None, 'pill': 'Gap' if d['gap'] and d['long'] else None,
              'tone': 'warn' if d['gap'] and d['long'] else None} for d in tax['discs']],
            'Gaps are counted from the day one disc ran out to the day the next did.',
            strip=[{'label': _year(y['year']),
                    'tone': {'full': 'good', 'part': 'warn'}.get(y['state'])} for y in tax['years']]))

    # How it has been used
    rows = [{'title': e['label'], 'detail': e['when'], 'value': e['length'], 'colour': e['colour']}
            for e in reversed(past['eras'])]
    for what, steps in groupby(sorted(past['changes'], key=lambda c: c['what']), key=lambda c: c['what']):
        steps = list(steps)
        rows.append({'title': what, 'pill': 'Changed' if len(steps) > 1 else 'Original',
                     'tone': 'warn' if len(steps) > 1 else None,
                     'detail': ' → '.join(s['value'] + ('' if s['first'] else f" ({day_text(s['date'])})") for s in steps)})
    if rows:
        blocks.append(_block('rows', 'How It Has Been Used', rows))

    # Adverts
    rows = [{'title': f"This car, {a['when']}" if a['when'] else 'This car',
             'detail': ' · '.join(x for x in (str(a['title']).capitalize(), a['status']) if x), 'value': a['price']}
            for a in past['adverts']]
    rows += [{'group': 'Others like it', 'title': a['title'],
              'detail': ' · '.join(x for x in (a['status'], f"seen {a['when']}" if a['when'] else '') if x),
              'value': a['price'], 'link': a['url']} for a in past['similar']]
    if rows:
        blocks.append(_block('rows', 'Adverts', rows))

    # Every date in the check, by year
    rows = [{'group': str(year), 'when': f"{e['date'].day} {e['date']:%b}", 'title': e['what'], 'detail': e['detail']}
            for year, entries in reports.timeline_by_year(report) for e in entries]
    if rows:
        blocks.append(_block('rows', 'Timeline', rows, 'Every date in the check', open=False))


def _check_facts(d, today=None):
    """The plain fact cards of a history check (templates/cars/_check_facts.html)."""
    today = (today or _date.today()).isoformat()
    ident, status, fin = d.get('vehicle_identity') or {}, d.get('vehicle_status') or {}, d.get('finance_data') or {}
    imp = (d.get('import_export_data') or {}).get('irish_data') or {}
    nct, tax, wo, mil = d.get('nct_details') or {}, d.get('tax_details') or {}, d.get('miaftr') or {}, d.get('mileage') or {}
    blocks = [
        _facts('Identity and Owners', [
            ('First registered', day_text(ident.get('first_registration_date'))),
            ('Registered in Ireland', day_text(ident.get('first_registration_ireland_date'))),
            ('Owners', ident.get('number_owners')), ('Last sold', day_text(ident.get('last_sold_date'))),
            ('Owner type', _cap(status.get('owner_type'))), ('Country of origin', ident.get('country_of_origin')),
            ('Imported', _yes(imp.get('is_imported'))), ('Imported from', imp.get('imported_from_country')),
            ('Previous registration', imp.get('prior_vrm'))]),
        _facts('Finance and Write-Off', [
            ('Finance check', fin.get('finance_check_result')), ('Finance company', fin.get('finance_company')),
            ('Finance type', fin.get('finance_type')), ('Finance started', day_text(fin.get('finance_start_date'))),
            ('Write-off record', wo.get('miaftr_ireland')), ('Damage level', wo.get('miaftr_damage_level')),
            ('Recovered category', wo.get('recovered_category'))]),
    ]

    # One test date: the commercial test for a goods vehicle, the NCT for a private car.
    tax_class = str(tax.get('vehicle_taxation_class') or status.get('vehicle_taxation_class_desc') or '')
    nct_due = _said(nct.get('nct_due_date'))
    cvrt_due = _said((d.get('cvrt_details') or {}).get('cvrt_expiry_date'))
    goods = 'goods' in tax_class.lower() or 'commercial' in tax_class.lower()
    commercial = bool(cvrt_due and (goods or not nct_due or (not tax_class and cvrt_due > nct_due)))
    due, other = (cvrt_due, nct_due) if commercial else (nct_due, cvrt_due)
    state = str(status.get('roadworthiness_test_status') or '').lower()
    # The date is the newest the check holds and can be behind, so one that has passed isn't called "due".
    behind = bool(due and due < today)
    tips = []
    if behind and state == 'current':
        tips.append(f'The check lists the test as current, but the newest test in its records ran to {day_text(due)}. '
                    'A pass since then has most likely not reached those records yet.')
    if other and other != due:
        if commercial:
            tips.append('This is the commercial test (CVRT)'
                        + (f', which the car takes because it is taxed as {tax_class.lower()}' if goods else '')
                        + f'. The check also holds an NCT date of {day_text(other)}, from when it was tested as a private car.')
        else:
            tips.append('This is the NCT'
                        + (f', which the car takes because it is taxed as {tax_class.lower()}' if tax_class else '')
                        + f'. The check also holds a commercial test (CVRT) date of {day_text(other)}, from when it '
                          'was tested as a goods vehicle.')
    rows = []
    if due:
        rows.append({'title': 'Last test valid to' if behind and state == 'current' else 'Test ran out' if behind else 'Test due',
                     'value': f"{day_text(due)} · {'Commercial test' if commercial else 'NCT'}",
                     'tone': 'bad' if behind and state != 'current' else None, 'note': ' '.join(tips) or None})
    annual = tax.get('annual_tax_euro')
    rows += [{'title': label, 'value': _said(value)} for label, value in (
        ('Test status', _cap(status.get('roadworthiness_test_status'))), ('Taxed', _yes(status.get('is_taxed'))),
        ('Tax expires', day_text(tax.get('tax_expiry_date'))),
        ('Annual tax', f'€{int(annual)}' if isinstance(annual, (int, float)) and not isinstance(annual, bool) else None),
        ('Tax class', _cap(tax_class))) if _said(value)]
    if rows:
        blocks.append(_block('facts', 'Tests and Tax', rows))

    readings = [m for m in mil.get('mileage_data_items') or [] if isinstance(m, dict)]
    blocks.append(_block('rows', 'Mileage Readings', [
        {'title': (f"{m['mileage_observed']:,}" if isinstance(m.get('mileage_observed'), (int, float)) else '—')
         + f" {m.get('mileage_unit') or ''}".rstrip(),
         'detail': _cap(m.get('source_of_mileage_observation')),
         'value': day_text(m.get('date_of_mileage_observation'))} for m in readings],
        None if readings else 'No readings on record.'))
    owners = [o for o in d.get('owner_history_items') or [] if isinstance(o, dict)]
    if owners:
        blocks.append(_block('rows', 'Owner History', [
            {'title': _cap(o.get('owner_type') or 'Owner'),
             'detail': f"{day_text(o.get('date_purchased'))} to {day_text(o.get('date_sold')) or 'now'}",
             'value': f"{o['ownership_duration_months']} months"
             if isinstance(o.get('ownership_duration_months'), (int, float)) else None} for o in owners]))
    return blocks


_LAYOUTS = {'refresh': _register, 'valuation': _valuation, 'forecast': _valuation, 'schedule': _schedule,
            'dealer_history': _dealer_history, 'build_sheet': _build_sheet, 'history_check': _history_check}
