"""Stock photos from One Auto's image service: where one is used, how long
it stays, and what it costs."""
from datetime import datetime, timedelta

import pytest

from garagesystem import db as _db
from garagesystem.cars import photos
from garagesystem.models import Car, StockPhoto

LINK = 'https://images.example/skoda/octavia/front_right.webp?X-Amz-Expires=604800&X-Amz-Signature=abc'
FOUND = {'success': True, 'result': [
    {'manufacturer_desc': 'Skoda', 'model_range_desc': 'Octavia', 'body_type_desc': 'Estate', 'manufactured_year': '2020',
     'image_ids': {'front': 'est-1', 'front_right': 'est-2'}, 'colour_desc_list': ['Brilliant Silver']},
    {'manufacturer_desc': 'Skoda', 'model_range_desc': 'Octavia', 'body_type_desc': 'Hatchback', 'manufactured_year': '2020',
     'image_ids': {'front': 'hat-1', 'front_right': 'hat-2'}, 'colour_desc_list': ['Brilliant Silver']}]}
IMAGE = {'success': True, 'result': {'image_url': LINK}}


class Answer:
    def __init__(self, body, status=200):
        self.status_code, self.text, self._body = status, '', body

    def json(self):
        return self._body


@pytest.fixture
def images(app, monkeypatch):
    """One Auto's image service: answers from a queue, calls recorded. The
    free picture search stands ready behind it."""
    from garagesystem import oneauto
    app.config.update(ONEAUTOAPI_API_KEY='k', ONEAUTOAPI_BASE_URL='https://sandbox.example', STOCK_PHOTOS_PER_DAY=5)
    state = {'answers': [], 'calls': []}

    def get(url, params=None, headers=None, timeout=None):
        state['calls'].append((url.replace('https://sandbox.example', ''), params))
        return state['answers'].pop(0)
    monkeypatch.setattr(oneauto.requests, 'get', get)
    monkeypatch.setattr('garagesystem.cars.utils.fetch_car_image', lambda *a, **k: 'https://example.org/free.jpg')
    return state


def test_a_stock_photo_is_found_in_the_cars_colour_and_shared_while_it_lasts(app, images):
    images['answers'] = [Answer(FOUND), Answer(IMAGE)]
    assert photos.stock_photo('SKODA', 'OCTAVIA', 2020, 'grey', body='HATCHBACK') == LINK
    search, image = images['calls']
    assert search == ('/vehicleimagery/imagesearch/', {'manufacturer_desc': 'SKODA', 'model_range_desc': 'OCTAVIA',
                                                       'manufactured_year': 2020})
    assert image[0] == '/vehicleimagery/imagefromid/' and image[1]['image_id'] == 'hat-2'        # the same body, from the front corner
    assert image[1]['generic_colour_desc'] == 'Grey'
    # The next car alike is shown the same link: nothing more is asked or spent
    assert photos.stock_photo('Skoda', 'Octavia', '2020', 'Grey') == LINK and len(images['calls']) == 2
    until = photos.until_of(LINK)
    assert timedelta(days=6, hours=23) < until - datetime.utcnow() <= timedelta(days=7)
    assert photos.until_of('https://example.org/free.jpg') is None and photos.until_of(None) is None
    # A link near its end isn't given to a new car: a fresh one is fetched
    StockPhoto.query.one().issued_at = datetime.utcnow() - timedelta(days=6, hours=23)
    _db.session.commit()
    images['answers'] = [Answer(FOUND), Answer({'success': True, 'result': {'image_url': LINK + '2'}})]
    assert photos.stock_photo('SKODA', 'OCTAVIA', 2020, 'grey') == LINK + '2'


def test_a_colour_the_service_does_not_know_is_left_to_it(app, images):
    images['answers'] = [Answer(FOUND), Answer({'success': False, 'error': 'Unknown colour'}, 400), Answer(IMAGE)]
    assert photos.stock_photo('SKODA', 'OCTAVIA', 2020, 'Aubergine') == LINK
    assert 'generic_colour_desc' not in images['calls'][2][1]


def test_no_picture_no_limit_left_or_switched_off_falls_back_to_a_free_one(app, images):
    images['answers'] = [Answer({}, 204)]
    assert photos.stock_photo('DELOREAN', 'DMC-12', 1981) is None
    assert photos.first_picture('DELOREAN', 'DMC-12', 1981) == 'https://example.org/free.jpg'      # asked again: not found again
    images['calls'].clear()
    # The day's limit
    app.config['STOCK_PHOTOS_PER_DAY'] = 1
    images['answers'] = [Answer(FOUND), Answer(IMAGE)]
    assert photos.first_picture('SKODA', 'OCTAVIA', 2020) == LINK
    assert photos.first_picture('SKODA', 'FABIA', 2020) == 'https://example.org/free.jpg' and len(images['calls']) == 2
    # Off altogether, which is how it starts
    app.config['STOCK_PHOTOS_PER_DAY'] = 0
    _db.session.query(StockPhoto).delete()
    _db.session.commit()
    assert photos.first_picture('SKODA', 'OCTAVIA', 2020) == 'https://example.org/free.jpg' and len(images['calls']) == 2
    # And a fault in the image service never loses the car its free picture
    app.config['STOCK_PHOTOS_PER_DAY'] = 5
    images['answers'] = []                                   # the stand-in raises: nothing left to answer with
    assert photos.first_picture('SKODA', 'SUPERB', 2020) == 'https://example.org/free.jpg'


def test_a_new_car_gets_one_for_a_week_with_the_way_to_its_own_photo(client, images):
    images['answers'] = [Answer(FOUND), Answer(IMAGE)]
    with client.session_transaction() as s:
        s['new_car_prefill'] = {'registration': '201-D-1234', 'year': 2020, 'lookup_data': ''}
    client.post('/cars/new/details', data={'registration': '201-D-1234', 'make': 'Skoda', 'model': 'Octavia', 'year': 2020,
                                           'color': 'Grey'}, follow_redirects=True)
    car = Car.query.filter_by(make='Skoda').one()
    assert car.image_url == LINK and car.picture == LINK and car.stock_until is not None
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and 'class="cp-stock"' in page
    assert 'Add your own photo' in page and f"A stock photo, here until {car.image_until.strftime('%-d %B')}." in page
    assert 'class="cp-stock"' in client.get('/cars').get_data(as_text=True)
    # Its seven days up: not shown, even before the nightly job has been
    car.image_until = datetime.utcnow() - timedelta(minutes=1)
    _db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'images.example' not in page and 'Add your own photo' not in page and 'Add a photo' in page
    assert 'images.example' not in client.get('/cars').get_data(as_text=True)
    # The nightly job puts a free picture in its place and forgets the link once it is a week old
    StockPhoto.query.one().issued_at = datetime.utcnow() - timedelta(days=7, minutes=1)
    _db.session.commit()
    assert photos.retire() == 1 and photos.retire() == 0
    car = Car.query.filter_by(make='Skoda').one()
    assert (car.image_url, car.image_until) == ('https://example.org/free.jpg', None) and StockPhoto.query.one().url == ''
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'https://example.org/free.jpg' in page and 'cp-stock' not in page and 'Add your own photo' not in page


def test_the_owners_own_photo_always_comes_first(client, images):
    car = Car(garage_id=1, registration='201-D-1', make='Skoda', model='Octavia', year=2020, image_url=LINK,
              image_until=datetime.utcnow() + timedelta(days=3), image_custom='mine.jpg')
    _db.session.add(car)
    _db.session.commit()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'images.example' not in page and 'Add your own photo' not in page and car.stock_until is None


def test_the_daily_number_is_set_on_the_admin_page(client, user, app, images):
    user.is_admin = True
    _db.session.commit()
    page = client.get('/settings').get_data(as_text=True)
    assert 'name="stock_photos_per_day"' in page and 'Stock photos, a day (0 is off)' in page
    from garagesystem import settings
    changes, problems = settings.from_form({'stock_photos_per_day': '12', 'lookups_per_month': '3', 'reports_daily_cap': '20'})
    assert changes['STOCK_PHOTOS_PER_DAY'] == 12 and not problems
    assert 'STOCK_PHOTOS_PER_DAY' in settings.EDITABLE


def test_a_visitor_sees_the_stock_photo_and_their_new_car_keeps_it_for_the_week(app, images, monkeypatch):
    app.config.update(REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', VISITOR_LOOKUPS_PER_DAY=50)
    found = {'make': 'SKODA', 'model': 'OCTAVIA', 'variant': '1.6 TDI', 'colour': 'Grey', 'fuel_type': 'DIESEL',
             'engine_size': '1.6', 'transmission': 'MANUAL', 'year': '2020', 'vin': '', 'description': 'Skoda Octavia'}
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: (dict(found), None, '{"result": {}}'))
    images['answers'] = [Answer(FOUND), Answer(IMAGE)]
    anon = app.test_client()
    page = anon.post('/lookup', data={'registration': '201-D-1234'}, follow_redirects=True).get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and 'class="cp-stock"' in page
    assert images['calls'][1][1]['generic_colour_desc'] == 'Grey'
    from garagesystem.cars.lookup import car_from
    car = car_from(1, '201-D-1234', found, None, LINK)
    assert car.image_url == LINK and car.image_until == photos.until_of(LINK)
    free = car_from(1, '201-D-1235', found, None, 'https://example.org/free.jpg')
    assert free.image_until is None


FOCUS = {'success': True, 'result': [
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': 'Saloon', 'manufactured_year': '2019',
     'image_ids': {'front_right': 'sal-1'}, 'colour_desc_list': ['Moondust Silver']},
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': '5 Door Hatchback', 'manufactured_year': '2019',
     'image_ids': {'front_right': 'hat-silver'}, 'colour_desc_list': ['Moondust Silver']},
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': '5 Door Hatchback', 'manufactured_year': '2019',
     'image_ids': {'front_right': 'hat-red'}, 'colour_desc_list': ['Frozen White', 'Race Red']}]}


def test_the_picture_is_of_the_cars_own_body_and_one_that_comes_in_its_colour(app, images):
    # The lookup's own answer says what shape the car is
    assert photos.body_in('{"success": true, "result": {"body_type_desc": "HATCHBACK"}}') == 'HATCHBACK'
    assert photos.body_in({'result': {'body_type_desc': ' Estate '}}) == 'Estate'
    assert photos.body_in('{"result": {}}') == photos.body_in('not json') == photos.body_in(None) == photos.body_in('[]') == ''
    # A red hatchback isn't shown the saloon that happens to come first, nor the hatchback with no red
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='HATCHBACK') == LINK
    assert images['calls'][1][1]['image_id'] == 'hat-red' and images['calls'][1][1]['generic_colour_desc'] == 'Red'
    # The saloon gets its own, not the link the hatchback was given
    images['answers'] = [Answer(FOCUS), Answer({'success': True, 'result': {'image_url': LINK + 'saloon'}})]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='Saloon') == LINK + 'saloon'
    assert images['calls'][3][1]['image_id'] == 'sal-1'
    # And each is shared with the next car of the same shape
    assert photos.stock_photo('Ford', 'Focus', 2019, 'red', body='hatchback') == LINK and len(images['calls']) == 4


def test_no_picture_of_that_body_means_a_free_one_not_another_shape(app, images):
    images['answers'] = [Answer(FOCUS)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='ESTATE') is None and len(images['calls']) == 1
    images['answers'] = [Answer(FOCUS)]
    assert photos.first_picture('FORD', 'FOCUS', 2019, 'Red', body='ESTATE') == 'https://example.org/free.jpg'
    assert StockPhoto.query.count() == 0
    # A service that names no bodies, or a car whose body isn't known, takes what there is
    bare = {'success': True, 'result': [{'image_ids': {'front': 'any-1'}}]}
    images['answers'] = [Answer(bare), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'KA', 2019, body='HATCHBACK') == LINK
    images['answers'] = [Answer(FOCUS), Answer({'success': True, 'result': {'image_url': LINK + 'any'}})]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Silver') == LINK + 'any'
    assert images['calls'][-1][1]['image_id'] == 'sal-1'


def test_a_looked_up_car_is_pictured_in_the_body_the_lookup_gave(app, images, monkeypatch):
    app.config.update(REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', VISITOR_LOOKUPS_PER_DAY=50)
    found = {'make': 'FORD', 'model': 'FOCUS', 'variant': 'ST-LINE', 'colour': 'Red', 'fuel_type': 'PETROL',
             'engine_size': '1.0', 'transmission': 'MANUAL', 'year': '2019', 'vin': '', 'description': 'Ford Focus'}
    raw = '{"success": true, "result": {"body_type_desc": "HATCHBACK"}}'
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: (dict(found), None, raw))
    # On the site's front page
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    page = app.test_client().post('/lookup', data={'registration': '191-LH-1798'}, follow_redirects=True).get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and images['calls'][1][1]['image_id'] == 'hat-red'
    # And for the app, which is handed the same link without asking the image service again
    sent = app.test_client().post('/api/v1/lookup', json={'registration': '191-LH-1798'})
    assert sent.status_code == 200 and sent.json['car']['picture'] == LINK and len(images['calls']) == 2
