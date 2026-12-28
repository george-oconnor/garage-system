"""Every new page renders, and the main flows work end to end."""
import os
from datetime import date, timedelta
from io import BytesIO

from pypdf import PdfReader, PdfWriter

from garagesystem import uploads
from garagesystem.models import FuelLog, MaintenanceSchedule, MileageLog, StockItem, Task
from tests.factories import make_car, make_event, log_mileage

TODAY = date.today()


def _populated(db):
    car = make_car(purchase_date=TODAY - timedelta(days=900), purchase_mileage=30000)
    log_mileage(car, TODAY - timedelta(days=400), 40000)
    log_mileage(car, TODAY, 52000)
    svc = make_event(car, TODAY - timedelta(days=380), 'Service', mileage=41000)
    make_event(car, TODAY - timedelta(days=200), 'NCT', nct_result='Pass', garage_name='Deansgrange')
    make_event(car, TODAY - timedelta(days=350), 'Insurance', expiry_date=TODAY + timedelta(days=15))
    item = MaintenanceSchedule(car_id=car.id, name='Timing belt', interval_km=100000, interval_months=60,
                               last_done_date=TODAY - timedelta(days=1700), last_done_mileage=0)
    db.session.add(item)
    svc.schedule_items.append(item)
    db.session.add(FuelLog(car_id=car.id, date=TODAY - timedelta(days=20), mileage=51000, litres=45, total_cost=80))
    db.session.add(FuelLog(car_id=car.id, date=TODAY, mileage=51700, litres=40, total_cost=72))
    db.session.add(StockItem(garage_id=1, name='Oil filter', quantity=0, min_quantity=1))
    db.session.add(Task(garage_id=1, title='Fix boot rattle', car_id=car.id, status='doing'))
    db.session.add(Task(garage_id=1, title='Buy axle stands', status='todo', colour='orange', priority='high'))
    db.session.commit()
    return car


def test_pages_render(client, db):
    car = _populated(db)
    for url in ('/', '/board', '/shelf', '/reports', f'/cars/{car.id}', f'/cars/{car.id}/events/new',
                f'/cars/{car.id}/schedule/{car.schedule_items[0].id}/edit',
                f'/events/{car.service_events[0].id}', f'/events/{car.service_events[0].id}/edit'):
        r = client.get(url)
        assert r.status_code == 200, url

    task = Task.query.first()
    assert client.get(f'/board/tasks/{task.id}').status_code == 200
    stock = StockItem.query.first()
    assert client.get(f'/shelf/{stock.id}/edit').status_code == 200

    board = client.get('/board').get_data(as_text=True)
    assert 'Insurance renewal' in board        # due in 15 days -> auto card
    assert 'Restock Oil filter' in board
    assert 'Fix boot rattle' in board

    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'id="schedule"' in page and 'Timing belt' in page
    assert 'id="fuel"' in page and 'Log fill-up' in page and 'L/100km' in page


def test_fuel_log_feeds_mileage_log(client, db):
    car = make_car()
    db.session.commit()
    client.post(f'/cars/{car.id}/fuel/add', data={
        'date': TODAY.isoformat(), 'mileage': 60000, 'mileage_unit': 'km',
        'litres': 40, 'total_cost': 70, 'full_tank': 'y',
    })
    fuel = FuelLog.query.one()
    assert MileageLog.query.filter_by(source_fuel_id=fuel.id).one().mileage == 60000
    assert car.current_mileage == 60000
    client.post(f'/cars/{car.id}/fuel/{fuel.id}/delete')
    assert MileageLog.query.count() == 0


def test_schedule_presets_and_event_link(client, db):
    car = make_car()
    db.session.commit()
    client.post(f'/cars/{car.id}/schedule/presets', data={'preset': ['Brake fluid', 'Spark plugs']})
    names = sorted(i.name for i in car.schedule_items)
    assert names == ['Brake fluid', 'Spark plugs']
    # Adding the same preset again doesn't duplicate it
    client.post(f'/cars/{car.id}/schedule/presets', data={'preset': ['Brake fluid']})
    assert len(car.schedule_items) == 2

    fluid = next(i for i in car.schedule_items if i.name == 'Brake fluid')
    client.post(f'/cars/{car.id}/events/new', data={
        'title': 'Brake fluid flush', 'event_type': 'Maintenance', 'provider_type': 'Self',
        'date': TODAY.isoformat(), 'mileage_at_event_unit': 'km', 'schedule_items': [fluid.id],
    })
    assert [e.title for e in fluid.events] == ['Brake fluid flush']


def test_tax_event_saves_expiry(client, db):
    car = make_car()
    db.session.commit()
    client.post(f'/cars/{car.id}/events/new', data={
        'title': 'Motor tax', 'event_type': 'Tax', 'provider_type': 'Self',
        'date': TODAY.isoformat(), 'mileage_at_event_unit': 'km',
        'expiry_date': (TODAY + timedelta(days=365)).isoformat(),
    })
    assert car.service_events[0].expiry_date == TODAY + timedelta(days=365)


def test_history_pdf_appends_nct_cert(client, db, app):
    car = _populated(db)
    nct = next(e for e in car.service_events if e.event_type == 'NCT')

    # A one-page "certificate" in the garage's upload folder
    path = uploads.upload_path(car.garage_id, uploads.NCT_CERTS, 'cert.pdf')
    os.makedirs(os.path.dirname(path))
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    with open(path, 'wb') as f:
        w.write(f)
    nct.nct_cert_filename = 'cert.pdf'
    db.session.commit()

    r = client.get(f'/cars/{car.id}/history.pdf')
    assert r.status_code == 200 and r.mimetype == 'application/pdf'
    with_cert = PdfReader(BytesIO(r.data))
    outline = [o.title for o in with_cert.outline]
    assert outline[0] == 'Service history' and outline[1].startswith('NCT certificate')

    r = client.get(f'/cars/{car.id}/history.pdf?costs=0&certs=0&invoices=0')
    without = PdfReader(BytesIO(r.data))
    assert len(without.pages) == len(with_cert.pages) - 1
    assert '€' not in without.pages[0].extract_text()


def test_new_car_gets_a_service_item(client, db, app):
    with client.session_transaction(base_url='https://localhost') as sess:
        sess['new_car_prefill'] = {'registration': '242D555', 'make': 'Ford', 'model': 'Focus'}
    client.post('/cars/new/details', base_url='https://localhost', data={
        'registration': '242D555', 'make': 'Ford', 'model': 'Focus',
        'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km',
    })
    from garagesystem.models import Car
    car = Car.query.filter_by(registration='242D555').one()
    assert [(i.name, i.interval_km, i.interval_months, i.is_service) for i in car.schedule_items] == [
        ('Service', 10000, 12, True)]


def test_add_car_asks_for_the_mileage_first_and_edit_can_correct_it(client, db):
    from garagesystem.models import Car, MileageLog
    fields = {'registration': '242D556', 'make': 'Ford', 'model': 'Focus',
              'current_mileage_unit': 'km', 'purchase_mileage_unit': 'km'}
    with client.session_transaction(base_url='https://localhost') as sess:
        sess['new_car_prefill'] = dict(fields, lookup_success=True)
    page = client.get('/cars/new/details', base_url='https://localhost').get_data(as_text=True)
    assert page.index('name="current_mileage"') < page.index('name="make"') and page.count('name="current_mileage"') == 1
    client.post('/cars/new/details', base_url='https://localhost', data=dict(
        fields, current_mileage='900000', purchase_date='2020-01-01', purchase_mileage='20000'))
    car = Car.query.filter_by(registration='242D556').one()
    assert car.latest_mileage == 900000                                 # not the 20,000 it was bought at
    for typed, reads in (('90000', 90000), ('95000', 95000), ('95000', 95000)):    # put right, driven on, saved again
        client.post(f'/cars/{car.id}/edit', base_url='https://localhost', data=dict(
            fields, current_mileage=typed, purchase_date='2020-01-01', purchase_mileage='20000'))
        db.session.expire_all()
        assert car.latest_mileage == reads and car.current_mileage == reads
    assert sorted(l.mileage for l in MileageLog.query.filter_by(car_id=car.id)) == [20000, 90000, 95000]


def test_car_page_lists_only_this_cars_jobs(client, db):
    car = _populated(db)
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    jobs = page[page.index('<h2>To do</h2>'):page.index('<h2>Money</h2>')]
    assert 'Fix boot rattle' in jobs and 'Buy axle stands' not in jobs   # only this car's jobs
    assert 'wb-check' not in jobs                                       # no tick boxes
    assert f'/board?show={car.id}' in jobs


def test_pages_use_the_whole_screen(client, db):
    car = _populated(db)
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert page.count('container-fluid gs-wide') == 3 and 'container-lg' not in page   # the menu bar, the page and the footer
    assert client.get('/cars').get_data(as_text=True).count('container-fluid gs-wide') == 3


def test_garage_page_shows_each_car_with_its_statuses(client, db):
    car = _populated(db)
    page = client.get('/cars').get_data(as_text=True)
    assert '<h1>Your Garage</h1>' in page and 'Needs attention' in page and 'Jobs to do' in page
    card = page[page.index('class="cp-card gp-car"'):page.index('<!-- Delete modal')]
    for label in ('NCT', 'Motor tax', 'Next service', 'Insurance'):
        assert f'<span>{label}</span>' in card, label
    assert f'href="/cars/{car.id}"' in card and f'deleteModal{car.id}' in card and 'Fix boot rattle' not in card


def test_empty_garage_and_the_front_page_keep_their_shape(client, db):
    from garagesystem.models import Car
    for car in Car.query.all():
        db.session.delete(car)
    db.session.commit()
    page = client.get('/cars').get_data(as_text=True)
    assert 'No cars yet' in page and 'gp-grid' not in page
    client.get('/logout')
    front = client.get('/').get_data(as_text=True)
    assert 'gs-wide' not in front and 'container-lg' in front   # the public front page stays a centred column



def test_needs_attention_has_its_own_page(client, db):
    assert 'All clear' in client.get('/attention').get_data(as_text=True)    # an empty garage has nothing due

    # A car with a service two years late.
    late = make_car(registration='12D54321')
    db.session.add(MaintenanceSchedule(car_id=late.id, name='Service', interval_months=12, is_service=True,
                                       last_done_date=date.today() - timedelta(days=760)))
    db.session.commit()
    garage = client.get('/cars').get_data(as_text=True)
    assert 'href="/attention"' in garage and 'aria-label="Open the whiteboard"' in garage   # both tiles carry a button
    assert 'Open the whiteboard</a>' not in garage and 'services or insurance' not in garage  # and no line under the number
    page = client.get('/attention').get_data(as_text=True)
    assert '<h1>Needs Attention</h1>' in page and 'across 1 car' in page
    assert f'href="/cars/{late.id}"' in page
    assert 'Overdue' in page and f'href="/cars/{late.id}#schedule"' in page


def test_car_page_tabs_match_the_rest(client, db):
    car = _populated(db)
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    # History PDF, Edit and Delete are plain buttons on a wide screen; the menu is for narrow ones.
    hero = page[page.index('class="cp-actions"'):page.index('class="cp-photo"')]
    assert hero.count('d-none d-xl-inline-block') == 3 and 'class="dropdown d-xl-none"' in hero
    # Events: the same rows as the Now tab, under a heading for each year.
    events = page[page.index('id="history"'):page.index('id="schedule"')]
    assert events.count('class="cp-row"') == 3 and 'class="ev-year"' in events and 'list-group' not in events
    fuel = page[page.index('id="fuel"'):page.index('id="spec"')]
    assert '<h2>Fuel</h2>' in fuel and '2 fills' in fuel and 'Log your first fill-up' not in fuel

    bare = make_car(registration='12D54321')
    db.session.commit()
    page = client.get(f'/cars/{bare.id}').get_data(as_text=True)
    assert 'Log your first fill-up' in page and 'Add your first event' in page
    assert 'Not checked' not in page          # only someone who can buy a check is shown the empty cards
