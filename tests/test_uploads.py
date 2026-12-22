"""Uploads are private to their garage, checked by content, and kept out of static."""
import os
from datetime import date
from io import BytesIO

import pytest

from garagesystem import db as _db, uploads
from garagesystem.models import Car, ServiceEvent, User
from garagesystem.tenancy import create_user_with_garage
from tests.conftest import login
from tests.factories import make_car, make_event

TODAY = date.today()
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 32
HTML = b'<html><script>alert(1)</script></html>'

CAR_FORM = {'registration': '201D12345', 'make': 'Skoda', 'model': 'Octavia',
            'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km'}


@pytest.fixture(autouse=True)
def no_image_lookup(monkeypatch):
    """Saving a car looks its picture up online; not in tests."""
    monkeypatch.setattr('garagesystem.cars.routes.fetch_car_image', lambda *a, **k: None)


def _event_form(**extra):
    return {'title': 'Service', 'event_type': 'Service', 'provider_type': 'ThirdParty',
            'date': TODAY.isoformat(), 'mileage_at_event_unit': 'km', **extra}


def _stored(app):
    root = app.config['UPLOAD_DIR']
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _s, files in os.walk(root) for f in files)


@pytest.fixture
def car(db):
    car = make_car()
    db.session.commit()
    return car


@pytest.fixture
def stranger(app):
    user = create_user_with_garage('other', 'other@example.com', 'x')
    _db.session.commit()
    return login(app.test_client(), user)


def test_invoice_is_stored_privately_and_served_to_its_garage(app, client, car, stranger):
    client.post(f'/cars/{car.id}/events/new', data=_event_form(
        invoice_pdf=(BytesIO(PDF), 'Invoice (final).pdf'), total_cost_override='120'))
    event = ServiceEvent.query.one()
    assert event.invoice_filename and 'final' not in event.invoice_filename
    # Under the garage's own folder, and nowhere in static
    assert _stored(app) == [f'1/invoices/{event.invoice_filename}']
    assert not os.path.exists(os.path.join(app.static_folder, 'invoices', event.invoice_filename))

    r = client.get(f'/events/{event.id}/invoice')
    assert r.status_code == 200 and r.mimetype == 'application/pdf' and r.data == PDF
    assert 'private' in r.headers['Cache-Control'] and r.headers['X-Content-Type-Options'] == 'nosniff'
    assert f'/events/{event.id}/invoice' in client.get(f'/events/{event.id}').get_data(as_text=True)

    # Not for another garage, not for someone logged out, not from /static
    assert stranger.get(f'/events/{event.id}/invoice').status_code == 404
    assert stranger.get(f'/events/{event.id}/pdf').status_code == 404
    assert app.test_client().get(f'/events/{event.id}/invoice').status_code == 302
    assert client.get(f'/static/invoices/{event.invoice_filename}').status_code == 404


def test_nct_cert_and_photo_are_private_too(app, client, car, stranger):
    client.post(f'/cars/{car.id}/events/new', data=_event_form(
        event_type='NCT', nct_result='Pass', nct_cert=(BytesIO(PDF), 'cert.pdf')))
    event = ServiceEvent.query.one()
    assert client.get(f'/events/{event.id}/nct-cert').data == PDF
    assert stranger.get(f'/events/{event.id}/nct-cert').status_code == 404

    r = client.post(f'/cars/{car.id}/edit', data={**CAR_FORM, 'image': (BytesIO(PNG), 'me.png')})
    assert r.status_code == 302
    photo = client.get(f'/cars/{car.id}/photo')
    assert photo.status_code == 200 and photo.mimetype == 'image/png' and photo.data == PNG
    assert stranger.get(f'/cars/{car.id}/photo').status_code == 404
    assert f'/cars/{car.id}/photo' in client.get('/cars').get_data(as_text=True)


def test_no_upload_means_404_not_an_error(client, car):
    event = make_event(car, TODAY, 'Service')
    _db.session.commit()
    assert client.get(f'/cars/{car.id}/photo').status_code == 404
    assert client.get(f'/events/{event.id}/invoice').status_code == 404
    assert client.get(f'/events/{event.id}/nct-cert').status_code == 404


def test_content_is_checked_not_the_filename(app, client, car):
    # Not a PDF, whatever it's called
    r = client.post(f'/cars/{car.id}/events/new', data=_event_form(invoice_pdf=(BytesIO(HTML), 'invoice.pdf')))
    assert r.status_code == 200 and ServiceEvent.query.count() == 0
    # Not an image
    client.post(f'/cars/{car.id}/edit', data={**CAR_FORM, 'image': (BytesIO(HTML), 'photo.png')})
    assert _db.session.get(Car, car.id).image_custom is None
    assert _stored(app) == []
    # A JPEG sent as .png is stored as what it is
    client.post(f'/cars/{car.id}/edit', data={**CAR_FORM, 'image': (BytesIO(JPEG), 'photo.png')})
    assert _db.session.get(Car, car.id).image_custom.endswith('.jpg')
    assert client.get(f'/cars/{car.id}/photo').mimetype == 'image/jpeg'


def test_replacing_and_deleting_cleans_up(app, client, car):
    client.post(f'/cars/{car.id}/edit', data={**CAR_FORM, 'image': (BytesIO(PNG), 'a.png')})
    client.post(f'/cars/{car.id}/edit', data={**CAR_FORM, 'image': (BytesIO(JPEG), 'b.jpg')})
    assert len(_stored(app)) == 1                      # the old photo went
    client.post(f'/cars/{car.id}/events/new', data=_event_form(invoice_pdf=(BytesIO(PDF), 'i.pdf')))
    assert len(_stored(app)) == 2
    client.post(f'/cars/{car.id}/delete')
    assert Car.query.count() == 0 and _stored(app) == []   # photo and invoice went with the car


def test_stored_names_cannot_escape_the_garage_folder(app):
    assert uploads.upload_path(1, uploads.INVOICES, '../../config.json') is None
    assert uploads.upload_path(1, uploads.INVOICES, '/etc/passwd') is None
    assert uploads.upload_path(1, 'elsewhere', 'a.pdf') is None
    assert uploads.upload_path(1, uploads.INVOICES, 'invoice_1_abc.pdf').startswith(app.config['UPLOAD_DIR'])


def test_oversized_upload_is_refused(app, client, car):
    app.config['MAX_CONTENT_LENGTH'] = 1024
    r = client.post(f'/cars/{car.id}/events/new', data=_event_form(
        invoice_pdf=(BytesIO(PDF + b'0' * 4096), 'big.pdf')), headers={'Referer': f'http://localhost/cars/{car.id}/events/new'})
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/cars/{car.id}/events/new')
    assert ServiceEvent.query.count() == 0 and _stored(app) == []


def test_move_legacy_uploads(app, db, tmp_path, monkeypatch):
    """Files saved under static before this change move to their garage's folder."""
    static = tmp_path / 'static'
    for kind in uploads.KINDS:
        (static / kind).mkdir(parents=True)
    monkeypatch.setattr(app, 'static_folder', str(static))
    other = create_user_with_garage('other', 'other@example.com', 'x')
    db.session.flush()

    mine, theirs = make_car(), make_car(registration='191C999', garage_id=other.garage.id)
    mine.image_custom = 'car_1_d211f5f5.jpg'
    e1 = make_event(mine, TODAY, 'Service', invoice_filename='invoice_15_0432de0b.pdf')
    e2 = make_event(theirs, TODAY, 'NCT', nct_cert_filename='nct_2_aaaa1111.pdf')
    e3 = make_event(mine, TODAY, 'NCT', nct_cert_filename='nct_9_gone0000.pdf')     # row, but no file
    db.session.commit()
    (static / 'car_images' / 'car_1_d211f5f5.jpg').write_bytes(JPEG)
    (static / 'invoices' / 'invoice_15_0432de0b.pdf').write_bytes(PDF)
    (static / 'nct_certs' / 'nct_2_aaaa1111.pdf').write_bytes(PDF)
    (static / 'invoices' / 'invoice_99_orphan00.pdf').write_bytes(PDF)              # file, but no row

    moved, missing, orphans = uploads.move_legacy_uploads()
    assert moved == 3 and missing == ['nct_certs/nct_9_gone0000.pdf'] and orphans == ['invoices/invoice_99_orphan00.pdf']
    assert _stored(app) == ['1/car_images/car_1_d211f5f5.jpg', '1/invoices/invoice_15_0432de0b.pdf',
                            f'{other.garage.id}/nct_certs/nct_2_aaaa1111.pdf']
    assert not (static / 'invoices' / 'invoice_15_0432de0b.pdf').exists()
    # Running it again changes nothing
    assert uploads.move_legacy_uploads()[0] == 0
