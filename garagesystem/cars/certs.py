"""Test certificates: reading the odometer history printed on them.

An NCT certificate prints the reading taken at the test and up to three
earlier ones, each with its date; the commercial test's Certificate of
Roadworthiness prints the current reading and up to two earlier ones. Those
are the only place a car's test readings come out, so when a certificate is
uploaded its readings are logged in the car's mileage history.

Text comes from the PDF itself where it has any; a scan or a photo is read
with tesseract when the server has it. Uploads are untrusted, so the PDF is
only ever opened by pypdf and tesseract only ever sees a picture Pillow has
re-encoded.
"""
import io
import re
import shutil
import subprocess
import time
from datetime import date

from flask import current_app

from garagesystem import uploads
from garagesystem.models import MileageLog
from garagesystem.units import dist

MILES_TO_KM = 1.609344
MAX_PAGES = 6            # a certificate is one page, a report with its certificate three
MAX_SIDE = 2600          # pixels on the long side handed to tesseract
OCR_SECONDS = 15         # for the whole document: a request has 30
SAME_READING_KM = 3      # a reading this close to one already logged ...
SAME_READING_DAYS = 10   # ... within this many days is the same reading

_MONTHS = {m: i for i, m in enumerate(
    ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}
_NUMBER = r'(?<![\d,.])(\d{1,3}(?:[,. ]\d{3})+|\d{3,7})'
_READING = re.compile(_NUMBER + r'\s*(kilometres|kilometers|kms|km|miles|mls|mi)(?![A-Za-z])', re.I)
# A scanner's own text can take a printed dash for an underscore.
_DATE = re.compile(r'(?<!\d)(\d{1,2})\s?[-/._]\s?(\d{1,2}|[A-Za-z]{3,9})\s?[-/._]\s?((?:19|20)\d{2})(?!\d)')
_ODOMETER = re.compile(r'od[o0]m[ea]t', re.I)
FOLLOWING_LINES = 6      # a table of readings under an "Odometer" heading
# The commercial certificate's table: a row of dates over a row of readings with
# no unit, each figure after its own label ("Date/Dáta", "Reading/Léamh").
_DATE_LABEL = re.compile(r'\bDate\b', re.I)
_READING_LABEL = re.compile(r'\bReading(?!s)', re.I)
_PLAIN_READING = re.compile(_NUMBER + r'(?!\d)(?:\s*(miles|mls|mi)\b)?', re.I)
ROW_GAP = 3              # the row of readings is at most this many lines below its dates
_VERDICT = re.compile(r'(?:NCT\s+Report|TEST\s+RESULT)\s*:?\s*(PASS|FAIL)', re.I)
_CERTIFICATE = re.compile(r'NCT\s+CERTIFICATE|CERTIFICATE\s+OF\s+ROADWORTHINESS', re.I)
_NOT_ONE = re.compile(r'NOT\s+AN?\s+(?:NCT\s+)?CERTIFICATE', re.I)      # a pass statement says so of itself
SAME_TEST_DAYS = 2       # a test already logged this close to a reading's date is that test


def _day(match):
    day, month, year = match.group(1), match.group(2), int(match.group(3))
    month = int(month) if month.isdigit() else _MONTHS.get(month[:3].lower())
    try:
        return date(year, month, int(day))
    except (TypeError, ValueError):
        return None


def _km(number, unit):
    value = int(re.sub(r'\D', '', number))
    return round(value * MILES_TO_KM) if (unit or '').lower().startswith('m') else value


def _columns(lines, at):
    """The commercial certificate's table, when its row of dates is line `at`:
    [(date, km)] in the order printed, the certificate's own test first, with
    None for a column that couldn't be read. [] when the line isn't one."""
    if _READING_LABEL.search(lines[at]):    # an NCT certificate has each reading and its date on one line
        return []
    margin, *cells = _DATE_LABEL.split(lines[at])
    days = [_DATE.search(cell) for cell in cells]
    # The row starts with its label; "CRW expiry date" and "Place and date of test" don't.
    if not any(days) or re.search(r'[^\W\d_]{3}', margin):
        return []
    for line in lines[at + 1:at + 1 + ROW_GAP]:
        values = [_PLAIN_READING.search(cell) for cell in _READING_LABEL.split(line)[1:]]
        if not any(values):
            continue
        if len(values) != len(days):        # a label was lost, so which goes with which is a guess
            return []
        pairs = [(_day(d) if d else None, _km(*v.groups()) if v else None) for d, v in zip(days, values)]
        return [pair if None not in pair else None for pair in pairs]
    return []


def readings_in(text):
    """Dated odometer readings found in a certificate's text, oldest first:
    [(date, km)]. A reading counts when it sits on a line that says
    "odometer", or in the few lines under one, and has a date beside it or,
    on a commercial certificate, in the row above it.
    Miles are turned into km."""
    found, since_heading = {}, FOLLOWING_LINES + 1
    lines = text.splitlines()
    for at, line in enumerate(lines):
        heading = bool(_ODOMETER.search(line))
        since_heading = 0 if heading else since_heading + 1
        if since_heading > FOLLOWING_LINES:
            continue
        for day, value in filter(None, _columns(lines, at)):
            found.setdefault(day, value)
        dates = [(m.start(), _day(m)) for m in _DATE.finditer(line)]
        dates = [(start, day) for start, day in dates if day is not None]
        for reading in _READING.finditer(line):
            if not dates:
                break
            value = _km(*reading.groups())
            # The date that goes with a reading is the one just after it, else the nearest.
            after = [d for d in dates if d[0] >= reading.end()]
            _, day = min(after or dates, key=lambda d: abs(d[0] - reading.end()))
            found.setdefault(day, value)
    return sorted(found.items())


def _heads_certificate(line):
    return bool(_CERTIFICATE.search(line)) and not _NOT_ONE.search(line)


def holds_certificate(text):
    """Whether this paperwork is, or includes, the certificate itself."""
    return any(_heads_certificate(line) for line in text.splitlines())


def results_in(text):
    """How the test on each dated reading went, where the paperwork says:
    {date: 'Pass' or 'Fail'}. A test report says so at its head. A certificate
    is itself a pass for its own test; the earlier tests it lists could have
    gone either way, so those are left out."""
    found, verdict = {}, None
    lines = text.splitlines()
    for at, line in enumerate(lines):
        said = _VERDICT.search(line)
        if said:
            verdict = said.group(1).capitalize()
        elif _heads_certificate(line):
            verdict = 'certificate'
        columns = _columns(lines, at) if verdict == 'certificate' else []
        if columns:
            if columns[0]:
                found.setdefault(columns[0][0], 'Pass')
            verdict = None
        if verdict is None or not _ODOMETER.search(line) or not _READING.search(line):
            continue
        day = next((d for d in (_day(m) for m in _DATE.finditer(line)) if d is not None), None)
        if day is None:
            continue
        if verdict == 'certificate':
            found.setdefault(day, 'Pass')
            verdict = None                  # the lines after it are earlier tests
        else:
            found[day] = verdict
    return found


# ── Getting the text out of an upload ───────────────────────

def _ocr(image, seconds=OCR_SECONDS):
    """Text of one picture, by tesseract. '' when it can't be read."""
    tesseract = shutil.which('tesseract')
    if tesseract is None or seconds <= 1:
        return ''
    try:
        image = image.convert('L')
        if max(image.size) > MAX_SIDE:
            image.thumbnail((MAX_SIDE, MAX_SIDE))
        png = io.BytesIO()
        image.save(png, format='PNG')
        done = subprocess.run([tesseract, 'stdin', 'stdout', '--psm', '6'], input=png.getvalue(),
                              capture_output=True, timeout=seconds)
        return done.stdout.decode('utf-8', 'replace')
    except Exception as exc:        # a picture we can't read is not an error for the user
        current_app.logger.info(f'Certificate OCR failed: {exc}')
        return ''


def text_of(path):
    """All the text we can get from an uploaded certificate (PDF or photo)."""
    from PIL import Image
    if not path.lower().endswith('.pdf'):
        try:
            with Image.open(path) as image:
                return _ocr(image)
        except Exception:
            return ''
    try:
        from pypdf import PdfReader
        pages = list(PdfReader(path).pages)[:MAX_PAGES]
    except Exception as exc:
        current_app.logger.info(f'Certificate PDF unreadable: {exc}')
        return ''
    text = []
    for page in pages:
        # Layout mode keeps a reading and its date on one line, as printed.
        try:
            text.append(page.extract_text(extraction_mode='layout') or '')
        except Exception:
            try:
                text.append(page.extract_text() or '')
            except Exception:
                text.append('')
    if readings_in('\n'.join(text)):
        return '\n'.join(text)
    # No readings in the PDF's own text: it is a scan, so read the page pictures.
    stop = time.monotonic() + OCR_SECONDS
    for page in pages:
        try:
            pictures = list(page.images)[:2]
        except Exception:
            continue
        for picture in pictures:
            try:
                with Image.open(io.BytesIO(picture.data)) as image:
                    text.append(_ocr(image, stop - time.monotonic()))
            except Exception:
                continue
    return '\n'.join(text)


# ── Logging what a certificate says ─────────────────────────

def is_commercial(car, event):
    """Whether this test is the commercial one (CVRT), whose certificate
    arrives in the post some days after the pass statement."""
    from garagesystem.cars.facts import car_facts
    if 'cvrt' in (event.title or '').lower() or 'commercial' in (event.title or '').lower():
        return True
    return 'GOODS' in (car_facts(car).get('tax_basis') or '').upper()


def wants_certificate(car, event):
    """A passed test with no certificate on file. The certificate is what
    lists the readings from the tests before, so it is worth asking for: a
    commercial test's comes by post after the pass statement, and an NCT's is
    a separate page from the test report."""
    if event.event_type != 'NCT' or event.nct_result != 'Pass' or event.certificate_filename:
        return False
    return is_commercial(car, event) or not (event.certificate_in_report and event.nct_cert_filename)


def awaiting_certificate(car):
    """The car's latest passed test, when its certificate hasn't been added."""
    passes = [e for e in car.service_events if e.event_type == 'NCT' and e.nct_result == 'Pass']
    latest = max(passes, key=lambda e: e.date, default=None)
    return latest if latest is not None and wants_certificate(car, latest) else None


def log_readings(car, event, readings, today=None):
    """Add the readings a certificate gave that the mileage history doesn't
    have yet. Returns (added [(date, km)], left out [(date, km)]): a reading is
    left out when it can't be right, running backwards against what is known."""
    today = today or date.today()
    known = sorted((log.date, log.mileage) for log in car.mileage_logs)
    added, left_out = [], []
    for day, km in readings:
        if day > today or day.year < 1980 or not 0 < km < 3_000_000:
            left_out.append((day, km))
            continue
        if any(abs(km - have) <= SAME_READING_KM and abs((day - when).days) <= SAME_READING_DAYS
               for when, have in known):
            continue
        before = max((have for when, have in known if when < day), default=None)
        after = min((have for when, have in known if when > day), default=None)
        if (before is not None and km < before - SAME_READING_KM) or (after is not None and km > after + SAME_READING_KM):
            left_out.append((day, km))
            continue
        car.mileage_logs.append(MileageLog(
            car_id=car.id, mileage=km, date=day, certificate_event_id=event.id,
            notes=f"From the {'commercial test' if is_commercial(car, event) else 'NCT'} certificate"))
        known = sorted(known + [(day, km)])
        added.append((day, km))
    if added and (car.current_mileage is None or max(km for _, km in added) > car.current_mileage):
        car.current_mileage = max(km for _, km in added)
    return added, left_out


def add_missing_tests(car, event, readings, results, today=None):
    """Each dated reading on test paperwork is a test the car sat. Where the
    owner has the car's records for that day but no test logged at it, log the
    test for them. Tests from before their time are left to Past life.
    Returns the events created."""
    from garagesystem import db
    from garagesystem.events.routes import _sync_mileage_log
    from garagesystem.models import ServiceEvent
    today = today or date.today()
    start = car.records_start
    tests = [e for e in car.service_events if e.event_type == 'NCT']
    created = []
    for day, km in readings:
        if day > today or (start is not None and day < start):
            continue
        # Only a reading that made it into the mileage history is trusted.
        if not any(log.date == day and abs(log.mileage - km) <= SAME_READING_KM for log in car.mileage_logs):
            continue
        if any(abs((e.date - day).days) <= SAME_TEST_DAYS
               or (e.mileage_at_event is not None and abs(e.mileage_at_event - km) <= SAME_READING_KM
                   and abs((e.date - day).days) <= SAME_READING_DAYS)       # the same test, logged a few days out
               for e in tests):
            continue
        test = ServiceEvent(
            car_id=car.id, event_type='NCT', provider_type='ThirdParty', date=day, mileage_at_event=km,
            title='CVRT Test' if is_commercial(car, event) else 'NCT Test', nct_result=results.get(day))
        car.service_events.append(test)
        db.session.flush()
        _sync_mileage_log(car, test)
        tests.append(test)
        created.append(test)
    return created


def read_into_history(car, event, filename):
    """Read one uploaded test document: log its readings and any test it
    shows that isn't logged. Returns (added, left out, tests created), the
    first two as log_readings gives them; None when no dated reading could be
    found in it."""
    path = uploads.existing_path(car.garage_id, uploads.NCT_CERTS, filename) if filename else None
    text = text_of(path) if path else ''
    if filename and filename == event.nct_cert_filename:
        event.certificate_in_report = holds_certificate(text)
    readings = readings_in(text)
    if not readings:
        return None
    added, left_out = log_readings(car, event, readings)
    return added, left_out, add_missing_tests(car, event, readings, results_in(text))


def told(result):
    """What to tell the owner after read_into_history: [(message, flash category)]."""
    from garagesystem.cars.reports import day_text
    said = []
    for readings, category, one, many in (
            (result[0] if result else [], 'success', 'Added a reading from it to the mileage history: ',
             'Added {} readings from it to the mileage history: '),
            (result[1] if result else [], 'warning', "A reading on it doesn't fit the others and was left out: ",
             "{} readings on it don't fit the others and were left out: ")):
        if readings:
            said.append(((one if len(readings) == 1 else many.format(len(readings)))
                         + ', '.join(f'{dist(km)} on {day_text(day)}' for day, km in readings) + '.', category))
    tests = result[2] if result and len(result) > 2 else []
    if tests:
        said.append((('Logged a test you had no event for: ' if len(tests) == 1 else f'Logged {len(tests)} tests you had no event for: ')
                     + ', '.join(day_text(t.date) + {'Pass': ' (passed)', 'Fail': ' (failed)'}.get(t.nct_result, '') for t in tests) + '.', 'success'))
    return said
