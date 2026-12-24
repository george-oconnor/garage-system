"""Full service history PDF, for selling the car or for your own records.

The report itself is rendered with xhtml2pdf, like the single-event PDF.
Uploaded NCT certificates (and optionally garage invoices) are then appended
after it as their original pages, with a bookmark for each.
"""
from datetime import date as _date
from io import BytesIO

from flask import render_template, current_app
from pypdf import PdfWriter
from xhtml2pdf import pisa

from garagesystem import uploads
from garagesystem.cars.utils import compute_car_insights, schedule_item_status
from garagesystem.events.utils import _link_callback

# Characters the PDF's built-in fonts cannot draw, and what to print instead.
PLAIN = str.maketrans({'₂': '2', '″': '"', '′': "'", '→': 'to', '≤': '<=', '≥': '>=', '\u2011': '-', '\u202f': ' '})
REPORT_ORDER = ('history_check', 'refresh', 'valuation', 'forecast', 'build_sheet', 'schedule', 'dealer_history')


def _attachments(car, include_certs, include_invoices):
    """(event, label, path) for each attached PDF that exists on disk, oldest first."""
    found = []
    for e in sorted(car.service_events, key=lambda e: e.date):
        if include_certs and e.event_type == 'NCT' and e.nct_cert_filename:
            path = uploads.existing_path(car.garage_id, uploads.NCT_CERTS, e.nct_cert_filename)
            if path:
                result = f' ({e.nct_result})' if e.nct_result else ''
                found.append((e, f"NCT certificate {e.date.strftime('%d/%m/%Y')}{result}", path))
        if include_certs and e.event_type == 'NCT' and (e.certificate_filename or '').endswith('.pdf'):
            path = uploads.existing_path(car.garage_id, uploads.NCT_CERTS, e.certificate_filename)
            if path:
                found.append((e, f"Test certificate {e.date.strftime('%d/%m/%Y')}", path))
        if include_invoices and e.invoice_filename:
            path = uploads.existing_path(car.garage_id, uploads.INVOICES, e.invoice_filename)
            if path:
                found.append((e, f"Invoice: {e.title} {e.date.strftime('%d/%m/%Y')}", path))
    return found


def has_past(car):
    """Whether there is anything to print about the car before its owner had it."""
    from garagesystem.cars import past, reports
    return reports.check_summary(car) is not None or bool(past.earlier_tests(car))


def ready_reports(car):
    """The newest finished report of each kind the car has, in reading order."""
    from garagesystem.cars import reports
    found = [reports.latest(car, key) for key in REPORT_ORDER if key in reports.KINDS]
    return [r for r in found if r is not None]


def _yes_no(flag, yes='Yes', no='No'):
    return yes if flag is True else no if flag is False else 'Not stated'


def past_section(car, today):
    """The car's life before its owner, for the PDF: {'source', 'facts'
    [(label, value)], 'keepers', 'tests', 'tax', 'readings', 'adverts'} or None.
    From the history check where there is one, otherwise from the earlier
    tests printed on certificates the owner uploaded."""
    from garagesystem.cars import past, reports
    check = reports.check_summary(car)
    start = car.records_start or today
    readings = [(_date.fromisoformat(p['x']), p['y'], p['source']) for p in reports.earlier_readings(car, start)]
    if check is None:
        if not readings:
            return None
        return {'source': 'From the test certificates on file', 'facts': [], 'keepers': [], 'tests': [], 'tax': [],
                'readings': readings[::-1], 'adverts': []}
    life = past.past_life(car, check['report'], today=today)
    facts = [(n['label'], n['big'] + (f" ({n['sub']})" if n['sub'] else '')) for n in life['numbers']]
    facts += [('Finance owed', _yes_no(check['finance'])), ('Written off', _yes_no(check['written_off'])),
              ('Mileage', _yes_no(check['mileage_wrong'], "Doesn't add up", 'Adds up'))]
    return {
        'source': f"From the Cartell history check of {reports.day_text(check['report'].date_added)}",
        'facts': facts,
        'keepers': [(k['when'], k['type'] + (' (you)' if k['you'] else ''), k['length']) for k in life['keepers']][::-1],
        'tests': [(t['date'], t['name'], t['until']) for t in life['test_list']],
        'tax': [(e['when'], e['label']) for e in life['eras']][::-1],
        'readings': readings[::-1],
        'adverts': [(a['when'], a['title'], a['price']) for a in life['adverts']],
    }


def report_sections(car):
    """Each of the car's reports as something the PDF can print:
    [{'name', 'date', 'kind', ...what that kind of report holds}]."""
    from garagesystem.cars import past, reports
    sections = []
    for report in ready_reports(car):
        section = {'name': reports.KINDS[report.kind].name, 'date': report.date_added, 'kind': report.kind,
                   'mileage': report.mileage}
        try:
            if report.kind == 'history_check':
                found = reports.check_summary(car, report) or {}
                section['facts'] = [
                    ('Finance owed', _yes_no(found.get('finance'))), ('Written off', _yes_no(found.get('written_off'))),
                    ('Mileage', _yes_no(found.get('mileage_wrong'), "Doesn't add up", 'Adds up')),
                    ('Owners', found.get('owners') or '—')]
                section['chapters'] = past.everything(report)
            elif report.kind == 'refresh':
                section['groups'] = reports.register_sections(report)
            elif report.kind in ('valuation', 'forecast'):
                section['value'] = reports.valuation_figures(report)
                section['valued_as'] = report.result.get('vehicle_desc')
            elif report.kind == 'schedule':
                section['schedule'] = reports.schedule_rows(report)
            elif report.kind == 'dealer_history':
                section['visits'] = reports.history_rows(report)
            elif report.kind == 'build_sheet':
                section['built'] = reports.build_facts(report)
        except Exception as exc:      # one odd report shouldn't cost the whole document
            current_app.logger.warning(f'Report {report.id} left out of the history PDF: {exc}')
            continue
        sections.append(section)
    return sections


def generate_history_pdf(car, include_costs=True, include_certs=True, include_invoices=False,
                         include_past=False, include_reports=False):
    """Return a BytesIO with the full history PDF, or None on error."""
    try:
        today = _date.today()
        insights = compute_car_insights(car, today)
        schedule = [(item, schedule_item_status(item, car, insights['annual_mileage'], today))
                    for item in car.schedule_items]
        events = sorted(car.service_events, key=lambda e: e.date, reverse=True)
        past_events = [e for e in events if e.date <= today]
        nct_events = [e for e in past_events if e.event_type == 'NCT']
        attachments = _attachments(car, include_certs, include_invoices)

        html = render_template(
            'upkeep/history_pdf.html', car=car, insights=insights, schedule=schedule,
            events=past_events, nct_events=nct_events,
            mileage_logs=sorted(car.mileage_logs, key=lambda l: l.date, reverse=True),
            attachments=attachments, attached_ids={e.id for e, _l, _p in attachments},
            include_costs=include_costs, today=today,
            past=past_section(car, today) if include_past else None,
            reports=report_sections(car) if include_reports else [],
        )
        report = BytesIO()
        status = pisa.CreatePDF(src=html.translate(PLAIN), dest=report, link_callback=_link_callback)
        if status.err:
            current_app.logger.error(f'xhtml2pdf error (history PDF): {status.err}')
            return None
        report.seek(0)

        if not attachments:
            return report

        writer = PdfWriter()
        writer.append(report, outline_item='Service history')
        for _event, label, path in attachments:
            try:
                writer.append(path, outline_item=label)
            except Exception as exc:  # a damaged or encrypted upload shouldn't sink the report
                current_app.logger.warning(f'Could not append {path} to history PDF: {exc}')
        out = BytesIO()
        writer.write(out)
        out.seek(0)
        return out
    except Exception as exc:
        current_app.logger.exception(f'History PDF generation failed: {exc}')
        return None
