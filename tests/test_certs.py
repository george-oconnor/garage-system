"""Test certificates: the commercial test's certificate is asked for, and the
earlier odometer readings printed on a certificate go into the mileage history."""
from datetime import date
from io import BytesIO

import pytest
from reportlab.pdfgen import canvas

from garagesystem.cars import certs, past
from garagesystem.cars.reports import earlier_readings
from garagesystem.cars.utils import compute_car_insights
from garagesystem.models import MileageLog, ServiceEvent
from tests.conftest import login
from tests.factories import log_mileage, make_car, make_event

# The three layouts seen on real documents.
NCT_CERTIFICATE = """
      NCT CERTIFICATE                          TEASTAS NCT
  3.   Place and Date of Test:        Greenhills (Exit 11,M50) 25-08-2023
  4.   Odometer Reading:   97320km   Date 25-08-2023

       Odometer Reading:   90448km__ Date 05-09-2022

       Odometer Reading:   86951km   Date 26-07-2021

       Odometer Reading:   84769km_  Date 27-07-2020
"""
NCT_REPORT = """
                 NCT Report: PASS ADVISORY                Test Started On: 09-Sep-2026 21:12:33
Owner:   **********                                       Odometer: 130,963mi   Date 09-09-2026
Model:   I30            OBD Odometer:           OBD Vin:
Front Axle       -5.0 m/Km            Outside      +14 to -14(m/km)         PASS
"""
PASS_STATEMENT = """
                     CVRT Pass Statement
Vehicle Tester ID   TRT_0000/00                    Test date    22/12/2026
Registered Owner's Name      Vehicle Registration Number      Odometer Reading   320440 KM
RE-TEST MUST BE COMPLETED BY "20/05/2026".
Re-tests must be conducted within 4,000kms and 21 calendar days.
ODOMETER READINGS
The recipient of this Pass Statement should check that the odometer reading entered on this statement is correct.
"""
# The commercial certificate as a phone's scanning app reads it: no units, the
# dates in a row above the readings, and the side panel's text running into both.
CRW = """
                                                     Certificate of Roadworthiness
 3.   Place and date oftest/Ait agus data na tastala: IE              22-12-2026
 4.   Odometer/Odaimeadar                                                        (R6dacmhainneacht
                                                                                 2012 agus nuair a dh6anfaidh
 Date/Data   22_ 12_2026    Date/Data   19-05-2026    Date/Data    05-12-2024    ar dhiosca
                                                                                 lena mbalneann an deimMiu.
 Reading·/leamh·  320440    Reading•/Leamh·  314051   Reading·/Leamh'  311310    This Certificate relates only
 7.   Test result/toradh tastala:                                       PASS
 8.   CRW expiry date/Data eaga:                                  15-11-2027
"Readings based on those taken at 3 most recent CVR Tests from 09/2013 onwards.
                                                                       320440
                                                                   22-12-2026
"""


def _pdf(text):
    out = BytesIO()
    page = canvas.Canvas(out)
    for row, line in enumerate(text.strip('\n').splitlines()):
        page.drawString(30, 800 - row * 16, line.strip())
    page.save()
    return out.getvalue()


@pytest.fixture
def client(app):
    from garagesystem.models import User
    client = app.test_client()
    login(client, User.query.one())
    return client


def test_readings_are_found_with_their_dates():
    assert certs.readings_in(NCT_CERTIFICATE) == [
        (date(2020, 7, 27), 84769), (date(2021, 7, 26), 86951), (date(2022, 9, 5), 90448), (date(2023, 8, 25), 97320)]
    # A reading in miles is logged in km; the brake figures and the test's start time are not readings.
    assert certs.readings_in(NCT_REPORT) == [(date(2026, 9, 9), 210765)]
    # A pass statement has the reading but no date beside it, and its small print is not a reading.
    assert certs.readings_in(PASS_STATEMENT) == []
    # A table under an "Odometer" heading, date first.
    table = 'Odometer reading history\n  19/05/2026    314,051 km\n  14 Nov 2024  no reading\n  02.11.2024    301 200 km\n'
    assert certs.readings_in(table) == [(date(2024, 11, 2), 301200), (date(2026, 5, 19), 314051)]
    assert certs.readings_in('Service due at 320,000 km by 01/02/2027') == []


def test_a_commercial_certificate_has_its_dates_above_its_readings():
    every = [(date(2024, 12, 5), 311310), (date(2026, 5, 19), 314051), (date(2026, 12, 22), 320440)]
    assert certs.readings_in(CRW) == every
    # Only its own test is known to be a pass.
    assert certs.holds_certificate(CRW) and certs.results_in(CRW) == {date(2026, 12, 22): 'Pass'}
    # A date that can't be read loses its own reading and no other; nor does the next test become the pass.
    assert certs.readings_in(CRW.replace('19-05-2026', '49-05-2026')) == [every[0], every[2]]
    unread = CRW.replace('22_ 12_2026', '2Z-1Z-2026')
    assert certs.readings_in(unread) == every[:2] and certs.results_in(unread) == {}
    # With a label lost there is no telling which reading goes with which date.
    assert certs.readings_in(CRW.replace('Reading•/Leamh·', '')) == []
    # A vehicle's first test leaves the other columns empty.
    first = CRW.replace('19-05-2026', '').replace('05-12-2024', '').replace('314051', '').replace('311310', '')
    assert certs.readings_in(first) == [every[2]]


def test_only_readings_not_already_logged_are_added(db):
    car = make_car(current_mileage=97320)
    test = make_event(car, date(2023, 8, 25), 'NCT', mileage=97320, nct_result='Pass')
    log_mileage(car, date(2023, 8, 25), 97320)
    log_mileage(car, date(2022, 9, 1), 90450)          # the same 2022 reading, logged by hand a few days out
    added, left_out = certs.log_readings(car, test, certs.readings_in(NCT_CERTIFICATE), today=date(2026, 12, 24))
    assert added == [(date(2020, 7, 27), 84769), (date(2021, 7, 26), 86951)] and left_out == []
    logs = MileageLog.query.filter_by(certificate_event_id=test.id).order_by(MileageLog.date).all()
    assert [(l.mileage, l.notes) for l in logs] == [(84769, 'From the NCT certificate'), (86951, 'From the NCT certificate')]
    assert car.current_mileage == 97320
    # Reading it again adds nothing.
    assert certs.log_readings(car, test, certs.readings_in(NCT_CERTIFICATE), today=date(2026, 12, 24)) == ([], [])


def test_a_reading_that_runs_backwards_or_is_in_the_future_is_left_out(db):
    car = make_car()
    test = make_event(car, date(2023, 8, 25), 'NCT', nct_result='Pass')
    log_mileage(car, date(2021, 1, 1), 50000)
    log_mileage(car, date(2023, 1, 1), 60000)
    readings = [(date(2022, 1, 1), 9732), (date(2022, 6, 1), 55000), (date(2022, 9, 1), 70000), (date(2030, 1, 1), 80000)]
    added, left_out = certs.log_readings(car, test, readings, today=date(2026, 12, 24))
    assert added == [(date(2022, 6, 1), 55000)]
    assert left_out == [(date(2022, 1, 1), 9732), (date(2022, 9, 1), 70000), (date(2030, 1, 1), 80000)]
    said = certs.told((added, left_out))
    assert said[0] == ('Added a reading from it to the mileage history: 55,000 km on 1 Jun 2022.', 'success')
    assert said[1][0].startswith("3 readings on it don't fit the others and were left out: 9,732 km on 1 Jan 2022")


def test_commercial_pass_asks_for_its_certificate_and_reads_it(app, client, db):
    car = make_car(purchase_date=date(2026, 2, 17), purchase_mileage=313000)
    log_mileage(car, date(2026, 2, 17), 313000)
    db.session.commit()
    r = client.post(f'/cars/{car.id}/events/new', content_type='multipart/form-data', follow_redirects=True, data={
        'title': 'CVRT Test', 'event_type': 'NCT', 'provider_type': 'ThirdParty', 'date': '2026-12-22',
        'mileage_at_event': '320440', 'mileage_at_event_unit': 'km', 'nct_result': 'Pass',
        'nct_cert': (BytesIO(_pdf(PASS_STATEMENT)), 'pass.pdf')})
    event = ServiceEvent.query.one()
    page = r.get_data(as_text=True)
    assert event.nct_cert_filename and event.certificate_filename is None
    assert '>Pass statement<' in page and '<strong>Not added yet</strong>' in page
    assert MileageLog.query.filter(MileageLog.certificate_event_id.isnot(None)).count() == 0

    # The car's page asks too, on the test tile.
    car_page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert f'class="cp-corner" href="/events/{event.id}#certificate">Add the certificate<' in car_page     # top right of the tile

    certificate = ('Certificate of Roadworthiness\nOdometer reading   320440 km   22/12/2026\n'
                   'Previous odometer readings\n19/05/2026   314051 km\n02/11/2024   301200 km\n')
    r = client.post(f'/events/{event.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(_pdf(certificate)), 'crw.pdf')})
    page = r.get_data(as_text=True)
    assert event.certificate_filename.startswith(f'cert_{event.id}_') and event.certificate_filename.endswith('.pdf')
    assert 'Added 2 readings from it to the mileage history: 301,200 km on 2 Nov 2024, 314,051 km on 19 May 2026.' in page
    # The May test was in the owner's time and they had no event for it, so one is logged for them.
    assert 'Logged a test you had no event for: 19 May 2026.' in page
    may = ServiceEvent.query.filter_by(date=date(2026, 5, 19)).one()
    assert (may.title, may.event_type, may.mileage_at_event, may.nct_result, may.notes) == ('CVRT Test', 'NCT', 314051, None, None)
    assert MileageLog.query.filter_by(mileage=314051).one().source_event_id == may.id
    assert ServiceEvent.query.count() == 2                      # nothing for the 2024 test, before they had the car
    assert '<strong>Not added yet</strong>' not in page and f'/events/{event.id}/certificate' in page
    assert client.get(f'/events/{event.id}/certificate').data.startswith(b'%PDF')
    assert 'Add the certificate' not in client.get(f'/cars/{car.id}').get_data(as_text=True)

    # The reading from before the car was bought is a previous owner's: it is
    # kept off the owner's own line and out of their yearly figure.
    assert [l.mileage for l in MileageLog.query.filter_by(certificate_event_id=event.id).order_by(MileageLog.date)] == [301200, 314051]
    assert earlier_readings(car, car.records_start) == [{'x': '2024-11-02', 'y': 301200, 'source': 'Test certificate'}]
    own_only = round((320440 - 313000) / (date(2026, 12, 22) - date(2026, 2, 17)).days * 365.25)
    assert compute_car_insights(car, today=date(2026, 12, 24))['annual_mileage'] == own_only

    # Deleting the event takes its files with it but keeps the readings.
    client.post(f'/events/{event.id}/delete')
    assert [e.id for e in ServiceEvent.query] == [may.id] and MileageLog.query.filter_by(mileage=301200).count() == 1


def test_an_nct_whose_upload_holds_the_certificate_is_not_asked_for_it(app, client, db):
    car = make_car()
    db.session.commit()
    r = client.post(f'/cars/{car.id}/events/new', content_type='multipart/form-data', follow_redirects=True, data={
        'title': 'NCT Test', 'event_type': 'NCT', 'provider_type': 'ThirdParty', 'date': '2023-08-25',
        'mileage_at_event': '97320', 'mileage_at_event_unit': 'km', 'nct_result': 'Pass',
        'nct_cert': (BytesIO(_pdf(NCT_CERTIFICATE)), 'nct.pdf')})
    page = r.get_data(as_text=True)
    event = ServiceEvent.query.one()
    assert 'Added 3 readings from it to the mileage history' in page and '>Test report<' in page
    assert '<strong>Not added yet</strong>' not in page and 'With the test report' in page
    assert event.certificate_in_report
    assert 'Add the certificate' not in client.get(f'/cars/{car.id}').get_data(as_text=True).split('id="pane-', 1)[0]
    assert sorted(l.mileage for l in car.mileage_logs) == [84769, 86951, 90448, 97320]
    assert not certs.wants_certificate(car, event)

    # A file with nothing to read says so, and a failed test takes no certificate.
    r = client.post(f'/events/{event.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(_pdf('Nothing useful here')), 'blank.pdf')})
    assert 'find any dated odometer readings' in r.get_data(as_text=True)
    r = client.post(f'/events/{event.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(b'<html>not a pdf</html>'), 'page.pdf')})
    assert 'must be a PDF or a JPEG, PNG or WebP photo' in r.get_data(as_text=True)
    failed = make_event(car, date(2023, 8, 22), 'NCT', nct_result='Fail')
    db.session.commit()
    r = client.post(f'/events/{failed.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(_pdf(NCT_CERTIFICATE)), 'nct.pdf')})
    assert 'Only a passed test has a certificate.' in r.get_data(as_text=True) and failed.certificate_filename is None


def test_a_photo_is_read_as_a_picture(app, client, db, monkeypatch):
    from PIL import Image
    car = make_car()
    event = make_event(car, date(2023, 8, 25), 'NCT', mileage=97320, nct_result='Pass')
    log_mileage(car, date(2023, 8, 25), 97320)
    db.session.commit()
    seen = []
    monkeypatch.setattr(certs, '_ocr', lambda image, seconds=0: seen.append(image.size) or NCT_CERTIFICATE)
    photo = BytesIO()
    Image.new('RGB', (40, 30), 'white').save(photo, format='JPEG')
    r = client.post(f'/events/{event.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(photo.getvalue()), 'cert.jpg')})
    assert seen == [(40, 30)] and event.certificate_filename.endswith('.jpg')
    assert 'Added 3 readings from it to the mileage history' in r.get_data(as_text=True)
    assert client.get(f'/events/{event.id}/certificate').mimetype == 'image/jpeg'


FAIL_REPORT = """
                 NCT Report: FAIL
A Retest must be completed by 21/09/2023 If not then a full test will be required.
Owner:   **********                                       Odometer: 97,311km   Date 22-08-2023
"""


def test_the_result_is_read_where_the_paperwork_gives_it():
    assert certs.results_in(NCT_REPORT) == {date(2026, 9, 9): 'Pass'}
    assert certs.results_in(FAIL_REPORT) == {date(2023, 8, 22): 'Fail'}
    # A certificate is a pass for its own test; the earlier ones it lists could have gone either way.
    assert certs.results_in(NCT_CERTIFICATE) == {date(2023, 8, 25): 'Pass'}
    assert certs.results_in(PASS_STATEMENT) == {}


def test_a_test_the_owner_never_logged_is_logged_for_them(app, client, db):
    car = make_car(purchase_date=date(2023, 4, 26), purchase_mileage=93300)
    log_mileage(car, date(2023, 4, 26), 93300)
    db.session.commit()
    r = client.post(f'/cars/{car.id}/events/new', content_type='multipart/form-data', follow_redirects=True, data={
        'title': 'NCT Test', 'event_type': 'NCT', 'provider_type': 'ThirdParty', 'date': '2023-08-25',
        'mileage_at_event': '97320', 'mileage_at_event_unit': 'km', 'nct_result': 'Pass',
        'nct_cert': (BytesIO(_pdf(FAIL_REPORT + NCT_CERTIFICATE)), 'nct.pdf')})
    page = r.get_data(as_text=True)
    assert 'Logged a test you had no event for: 22 Aug 2023 (failed).' in page
    tests = ServiceEvent.query.order_by(ServiceEvent.date).all()
    assert [(e.date, e.nct_result, e.mileage_at_event) for e in tests] == [
        (date(2023, 8, 22), 'Fail', 97311), (date(2023, 8, 25), 'Pass', 97320)]
    assert MileageLog.query.filter_by(mileage=97311).one().source_event_id == tests[0].id
    # The passed test three days later still decides where the car stands.
    assert compute_car_insights(car, today=date(2023, 9, 1))['nct']['status'] == 'scheduled'

    # The tests from before the owner's time go to Past life, with the distance between them.
    assert past.earlier_tests(car) == [
        {'date': date(2022, 9, 5), 'km': 90448, 'since': '3,497 km in 13 months'},
        {'date': date(2021, 7, 26), 'km': 86951, 'since': '2,182 km in a year'},
        {'date': date(2020, 7, 27), 'km': 84769, 'since': ''}]
    car_page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'Odometer at earlier tests' in car_page and '90,448 km' in car_page and '2,182 km in a year' in car_page

    # Reading the same paperwork again logs nothing twice.
    assert certs.read_into_history(car, tests[1], tests[1].nct_cert_filename) == ([], [], [])


def test_a_test_logged_a_few_days_out_is_not_logged_twice(db):
    car = make_car()
    mine = make_event(car, date(2026, 8, 16), 'NCT', mileage=209478, nct_result='Fail')      # the report says the 11th
    log_mileage(car, date(2026, 8, 16), 209478)
    readings = [(date(2026, 8, 11), 209479)]
    assert certs.log_readings(car, mine, readings, today=date(2026, 12, 24)) == ([], [])
    assert certs.add_missing_tests(car, mine, readings, {date(2026, 8, 11): 'Fail'}, today=date(2026, 12, 24)) == []
    assert ServiceEvent.query.count() == 1


def test_an_nct_pass_with_only_the_report_asks_for_the_certificate(app, client, db):
    car = make_car(purchase_date=date(2023, 4, 26), purchase_mileage=93300)
    log_mileage(car, date(2023, 4, 26), 93300)
    db.session.commit()
    r = client.post(f'/cars/{car.id}/events/new', content_type='multipart/form-data', follow_redirects=True, data={
        'title': 'NCT Test', 'event_type': 'NCT', 'provider_type': 'ThirdParty', 'date': '2026-09-09',
        'mileage_at_event': '210763', 'mileage_at_event_unit': 'km', 'nct_result': 'Pass',
        'nct_cert': (BytesIO(_pdf(NCT_REPORT)), 'report.pdf')})
    page = r.get_data(as_text=True)
    event = ServiceEvent.query.one()
    assert not event.certificate_in_report and certs.wants_certificate(car, event)
    assert '>Test report<' in page and '<strong>Not added yet</strong>' in page
    car_page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert f'class="cp-corner" href="/events/{event.id}#certificate">Add the certificate<' in car_page

    # A pass with nothing uploaded at all is asked too; a fail never is.
    bare = make_event(car, date(2025, 8, 20), 'NCT', nct_result='Pass')
    failed = make_event(car, date(2025, 8, 13), 'NCT', nct_result='Fail')
    assert certs.wants_certificate(car, bare) and not certs.wants_certificate(car, failed)

    # Adding the certificate settles it.
    r = client.post(f'/events/{event.id}/certificate', content_type='multipart/form-data', follow_redirects=True,
                    data={'certificate': (BytesIO(_pdf(NCT_CERTIFICATE.replace('2023', '2026'))), 'cert.pdf')})
    assert '<strong>Not added yet</strong>' not in r.get_data(as_text=True)
    assert not certs.wants_certificate(car, ServiceEvent.query.get(event.id))
    assert 'Add the certificate' not in client.get(f'/cars/{car.id}').get_data(as_text=True).split('id="pane-', 1)[0]


def test_a_pass_statement_that_names_the_certificate_is_not_taken_for_one():
    statement = PASS_STATEMENT + 'THIS IS NOT A CERTIFICATE OF ROADWORTHINESS (CRW)\nOdometer reading   320440 km   22/12/2026\n'
    assert not certs.holds_certificate(statement) and certs.results_in(statement) == {}
    assert certs.holds_certificate(NCT_CERTIFICATE) and not certs.holds_certificate(NCT_REPORT)
    assert certs.holds_certificate('Certificate of Roadworthiness\nOdometer reading   320440 km   22/12/2026')
