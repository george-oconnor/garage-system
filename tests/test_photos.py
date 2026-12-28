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
    assert 'colour_desc' not in image[1] and 'generic_colour_desc' not in image[1]               # it has no grey paint to ask for
    assert StockPhoto.query.one().image_id == 'hat-2'                                              # which picture was bought is kept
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


REFUSED = {'success': False, 'result': {'error': {
    'message': "Unable to return the requested image. The reasons for this are listed in issue_list.",
    'issue_list': ['Requested color not found for this car — ignore to fall back to the default color.']}}}


def test_the_car_is_painted_by_the_services_own_name_for_its_colour(app, images, caplog):
    # The service lists a make's paints by name and takes one of those names; a plain 'Red' it refuses
    names = ['Silver Blue Metallic', 'Candy Red #2', 'Race Red', 'Ruby Red Metallic', 'Red Rock', 'Redfire', 'Abyss Gray Metallic',
             'Magnetic Grey', 'Silver', 'Frozen White']
    assert photos._paint(names, 'Red') == 'Race Red'                 # the plainest red, not a word in passing
    assert photos._paint(names, 'SILVER') == 'Silver'                # not the blue with silver in its name
    assert photos._paint(names, 'grey') == 'Magnetic Grey' and photos._paint(names[:7], 'Grey') == 'Abyss Gray Metallic'
    assert photos._paint(names, 'Aubergine') is None and photos._paint(None, 'Red') is None and photos._paint(names, '') is None
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='HATCHBACK') == LINK
    assert images['calls'][1][1]['colour_desc'] == 'Race Red' and 'generic_colour_desc' not in images['calls'][1][1]
    # A paint it won't use after all: it says why without charging, and the car comes in its own colour
    images['answers'] = [Answer(FOCUS), Answer(REFUSED, 206), Answer({'success': True, 'result': {'image_url': LINK + 'own', 'issue_list': []}})]
    with caplog.at_level('WARNING'):
        assert photos.stock_photo('FORD', 'FOCUS', 2019, 'White', body='HATCHBACK') == LINK + 'own'
    assert images['calls'][-2][1]['colour_desc'] == 'Frozen White' and 'colour_desc' not in images['calls'][-1][1]
    assert 'Requested color not found' in caplog.text                # and the log says what it said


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
    found = {'make': 'SKODA', 'model': 'OCTAVIA', 'variant': '1.6 TDI', 'colour': 'Silver', 'fuel_type': 'DIESEL',
             'engine_size': '1.6', 'transmission': 'MANUAL', 'year': '2020', 'vin': '', 'description': 'Skoda Octavia'}
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: (dict(found), None, '{"result": {}}'))
    images['answers'] = [Answer(FOUND), Answer(IMAGE)]
    anon = app.test_client()
    page = anon.post('/lookup', data={'registration': '201-D-1234'}, follow_redirects=True).get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and 'class="cp-stock"' in page
    assert images['calls'][1][1]['colour_desc'] == 'Brilliant Silver'
    from garagesystem.cars.lookup import car_from
    car = car_from(1, '201-D-1234', found, None, LINK)
    assert car.image_url == LINK and car.image_until == photos.until_of(LINK)
    free = car_from(1, '201-D-1235', found, None, 'https://example.org/free.jpg')
    assert free.image_until is None


# As the service answers: every picture of a make lists the make's paints, a saloon is a 'Sedan', and each says its years.
PAINTS = ['Frozen White', 'Moondust Silver', 'Race Red']
FOCUS = {'success': True, 'result': [
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': 'Sedan', 'derivative_desc': 'Titanium',
     'manufactured_year': '2019', 'image_valid_from_year': 2018, 'image_valid_to_year': None,
     'image_ids': {'front_right': 'sal-2'}, 'colour_desc_list': PAINTS},
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': 'Hatchback', 'derivative_desc': 'Trend',
     'manufactured_year': '2019', 'image_valid_from_year': 2018, 'image_valid_to_year': None,
     'image_ids': {'front': 'trend-1', 'front_right': 'trend-2'}, 'colour_desc_list': PAINTS},
    {'manufacturer_desc': 'Ford', 'model_range_desc': 'Focus', 'body_type_desc': 'Hatchback', 'derivative_desc': 'Titanium',
     'manufactured_year': '2019', 'image_valid_from_year': 2018, 'image_valid_to_year': None,
     'image_ids': {'front': 'titanium-1', 'front_right': 'titanium-2'}, 'colour_desc_list': PAINTS}]}


def test_the_picture_is_of_the_cars_own_body_and_one_that_comes_in_its_colour(app, images):
    # The lookup's own answer says what shape the car is
    assert photos.body_in('{"success": true, "result": {"body_type_desc": "HATCHBACK"}}') == 'HATCHBACK'
    assert photos.body_in({'result': {'body_type_desc': ' Estate '}}) == 'Estate'
    assert photos.body_in('{"result": {}}') == photos.body_in('not json') == photos.body_in(None) == photos.body_in('[]') == ''
    # A red hatchback isn't shown the saloon that happens to come first
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='HATCHBACK') == LINK
    assert images['calls'][1][1]['image_id'] == 'trend-2' and images['calls'][1][1]['colour_desc'] == 'Race Red'
    # The saloon gets its own, not the link the hatchback was given: the register's SALOON is the service's Sedan
    images['answers'] = [Answer(FOCUS), Answer({'success': True, 'result': {'image_url': LINK + 'saloon'}})]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='Saloon') == LINK + 'saloon'
    assert images['calls'][3][1]['image_id'] == 'sal-2'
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
    assert images['calls'][-1][1]['image_id'] == 'sal-2'


def test_a_looked_up_car_is_pictured_in_the_body_the_lookup_gave(app, images, monkeypatch):
    app.config.update(REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', VISITOR_LOOKUPS_PER_DAY=50)
    found = {'make': 'FORD', 'model': 'FOCUS', 'variant': 'ST-LINE', 'colour': 'Red', 'fuel_type': 'PETROL',
             'engine_size': '1.0', 'transmission': 'MANUAL', 'year': '2019', 'vin': '', 'description': 'Ford Focus'}
    raw = '{"success": true, "result": {"body_type_desc": "HATCHBACK"}}'
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: (dict(found), None, raw))
    # On the site's front page
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    page = app.test_client().post('/lookup', data={'registration': '191-LH-1798'}, follow_redirects=True).get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and images['calls'][1][1]['image_id'] == 'trend-2'
    # And for the app, which is handed the same link without asking the image service again
    sent = app.test_client().post('/api/v1/lookup', json={'registration': '191-LH-1798'})
    assert sent.status_code == 200 and sent.json['car']['picture'] == LINK and len(images['calls']) == 2


def test_the_picture_is_of_the_shape_sold_that_year_and_bodies_are_matched_by_meaning(app, images):
    old = {'body_type_desc': 'Sedan', 'image_valid_from_year': 2014, 'image_valid_to_year': 2017, 'image_ids': {'front_right': 'old-2'}}
    new = {'body_type_desc': 'Sedan', 'image_valid_from_year': '2018', 'image_valid_to_year': None, 'image_ids': {'front_right': 'new-2'}}
    bare = {'body_type_desc': 'Sedan', 'image_ids': {'front_right': 'bare-2'}}
    assert photos._in_year([old, new, bare], 2019) == [new, bare] and photos._in_year([old, new, bare], '2016') == [old, bare]
    assert photos._in_year([old, new], None) == [old, new]
    # Asked for a body, the service will leave the year to find one. That isn't this car.
    images['answers'] = [Answer({'success': True, 'result': [old]})]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, body='SALOON') is None and len(images['calls']) == 1
    # The register's words and the service's, for one shape
    def kept(body, *theirs):
        return [f['body_type_desc'] for f in photos._same_body([{'body_type_desc': t} for t in theirs], body)]
    assert kept('SALOON', 'Sedan', 'Hatchback', 'Estate') == ['Sedan']
    assert kept('ESTATE', 'Wagon', 'Estate', 'Sedan') == ['Wagon', 'Estate']
    assert kept('HATCHBACK', 'Liftback', '5 Door Hatchback', 'SUV') == ['Liftback', '5 Door Hatchback']
    assert kept('CONVERTIBLE', 'Roadster', 'Coupe') == ['Roadster'] and kept('MPV', 'SUV', 'Van') == []


def test_a_picture_that_is_the_wrong_car_is_taken_down_and_the_next_one_used(client, user, app, images):
    from tests.factories import make_car
    user.is_admin = True
    # The first hatchback the service offers is bought, and a car is shown it
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='HATCHBACK') == LINK
    car = make_car(registration='191LH1', year=2019, color='Red', image_url=LINK, image_until=photos.until_of(LINK),
                   lookup_data='{"result": {"body_type_desc": "HATCHBACK"}}')
    car.make, car.model = 'FORD', 'FOCUS'
    _db.session.commit()
    bought = StockPhoto.query.one()
    assert bought.image_id == 'trend-2' and not bought.wrong
    # It is on the Car Analytics page, with the way to say it is the wrong car
    page = client.get('/settings/cars').get_data(as_text=True)
    assert 'Stock Photos' in page and 'Ford Focus 2019 Red Hatchback' in page and f'/settings/stock-photo/{bought.id}/wrong' in page
    # Said so: it goes for good, and the car gets the next hatchback the service has, in red
    better = LINK + 'titanium'
    images['answers'] = [Answer(FOCUS), Answer({'success': True, 'result': {'image_url': better, 'issue_list': []}})]
    assert client.post(f'/settings/stock-photo/{bought.id}/wrong').status_code == 302
    _db.session.refresh(bought)
    assert bought.wrong and bought.url == ''
    assert images['calls'][-1][1]['image_id'] == 'titanium-2' and images['calls'][-1][1]['colour_desc'] == 'Race Red'
    assert Car.query.filter_by(registration='191LH1').one().image_url == better
    # The next car alike shares the good one, and the wrong one is not offered again
    asked = len(images['calls'])
    assert photos.stock_photo('Ford', 'Focus', 2019, 'red', body='hatchback') == better and len(images['calls']) == asked
    page = client.get('/settings/cars').get_data(as_text=True)
    assert f'/settings/stock-photo/{bought.id}/wrong' not in page and 'Stock Photos' in page
    # Every view of that picture is refused, so with both hatchbacks gone there is none to buy
    StockPhoto.query.filter_by(url=better).one().wrong = True
    _db.session.commit()
    images['answers'] = [Answer(FOCUS)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Blue', body='HATCHBACK') is None
    # Only an administrator can
    user.is_admin = False
    _db.session.commit()
    assert client.post(f'/settings/stock-photo/{bought.id}/wrong').status_code == 403



# ── Anyone shown a stock photo can say it is the wrong car ──────────────

def _focus_with_stock_photo(images, registration='191LH1'):
    from tests.factories import make_car
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    assert photos.stock_photo('FORD', 'FOCUS', 2019, 'Red', body='HATCHBACK') == LINK
    car = make_car(registration=registration, year=2019, color='Red', image_url=LINK, image_until=photos.until_of(LINK),
                   lookup_data='{"result": {"body_type_desc": "HATCHBACK"}}')
    car.make, car.model = 'FORD', 'FOCUS'
    _db.session.commit()
    return car


def test_an_owner_says_the_picture_is_the_wrong_car(client, user, app, images):
    from garagesystem.models import StockPhotoReport
    car, second = _focus_with_stock_photo(images), _focus_with_stock_photo(images, '191LH2')
    photo = StockPhoto.query.one()
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert f'action="/cars/{car.id}/wrong-photo"' in page and 'Wrong car?' in page
    # Their own car loses it at once, for a free picture, and nothing more is bought
    asked = len(images['calls'])
    assert client.post(f'/cars/{car.id}/wrong-photo').headers['Location'].endswith(f'/cars/{car.id}')
    car = _db.session.get(Car, car.id)
    assert car.image_url == 'https://example.org/free.jpg' and car.image_until is None and len(images['calls']) == asked
    page = client.get(f'/cars/{car.id}').get_data(as_text=True)
    assert 'wrong-photo' not in page and 'Add your own photo' not in page
    # It takes nothing down for anyone else: the picture is still shared, and one person counts once
    assert not photo.wrong and photos.stock_photo('Ford', 'Focus', 2019, 'red', body='hatchback') == LINK
    client.post(f'/cars/{second.id}/wrong-photo')
    client.post(f'/cars/{car.id}/wrong-photo')                       # not a stock photo any more: nothing to say
    assert [r.who for r in StockPhotoReport.query.all()] == [f'u{user.id}']
    # The administrator sees it first, and decides
    user.is_admin = True
    _db.session.commit()
    page = client.get('/settings/cars').get_data(as_text=True)
    assert 'Reported by 1' in page and '1 reported' in page and f'/settings/stock-photo/{photo.id}/right' in page
    assert client.post(f'/settings/stock-photo/{photo.id}/right').status_code == 302
    page = client.get('/settings/cars').get_data(as_text=True)
    assert StockPhotoReport.query.count() == 0 and 'Reported by' not in page and 'Stock Photos' in page
    assert not _db.session.get(StockPhoto, photo.id).wrong
    # Only an administrator can
    user.is_admin = False
    _db.session.commit()
    assert client.post(f'/settings/stock-photo/{photo.id}/right').status_code == 403


def test_a_visitor_says_the_picture_is_the_wrong_car(app, images, monkeypatch):
    from garagesystem.models import StockPhotoReport
    app.config.update(REGISTRATION_OPEN=True, VEHICLE_LOOKUP_PROVIDER='oneauto', VISITOR_LOOKUPS_PER_DAY=50)
    found = {'make': 'FORD', 'model': 'FOCUS', 'variant': 'ST-LINE', 'colour': 'Red', 'fuel_type': 'PETROL',
             'engine_size': '1.0', 'transmission': 'MANUAL', 'year': '2019', 'vin': '', 'description': 'Ford Focus'}
    raw = '{"success": true, "result": {"body_type_desc": "HATCHBACK"}}'
    monkeypatch.setattr('garagesystem.cars.lookup.lookup_vehicle_api', lambda reg: (dict(found), None, raw))
    images['answers'] = [Answer(FOCUS), Answer(IMAGE)]
    anon = app.test_client()
    page = anon.post('/lookup', data={'registration': '191-LH-1798'}, follow_redirects=True).get_data(as_text=True)
    assert LINK.replace('&', '&amp;') in page and 'action="/your-car/wrong-photo"' in page
    page = anon.post('/your-car/wrong-photo', follow_redirects=True).get_data(as_text=True)
    assert 'https://example.org/free.jpg' in page and 'wrong-photo' not in page and LINK.replace('&', '&amp;') not in page
    report = StockPhotoReport.query.one()
    assert report.who.startswith('v') and len(report.who) == 25      # a made-up name: nothing of the visitor is kept
    anon.post('/your-car/wrong-photo')                                # with no stock photo on show any more: nothing
    with anon.session_transaction() as sess:                          # and shown it again, the same browser counts once
        sess['visitor_car'] = dict(sess['visitor_car'], image=LINK)
    anon.post('/your-car/wrong-photo')
    assert StockPhotoReport.query.count() == 1
    assert app.test_client().post('/your-car/wrong-photo').status_code == 302          # nobody's lookup: back to the front page
    # The app's visitor does the same by naming the picture it was shown
    sent = app.test_client().post('/api/v1/lookup', json={'registration': '191-LH-1798'})
    assert sent.json['car']['picture'] == LINK and sent.json['car']['stock_picture'] is True
    said = app.test_client().post('/api/v1/lookup/picture/wrong', json={'registration': '191-LH-1798', 'picture': LINK})
    assert said.status_code == 200 and said.json == {'picture': 'https://example.org/free.jpg', 'stock_picture': False}
    assert StockPhotoReport.query.count() == 2
    assert app.test_client().post('/api/v1/lookup/picture/wrong', json={'picture': 'https://example.org/free.jpg'}).status_code == 404
    assert app.test_client().post('/api/v1/lookup/picture/wrong', json={}).status_code == 404


def test_the_app_is_told_which_pictures_are_stock_and_can_report_one(app, user, images):
    from garagesystem.api import sign_in
    from garagesystem.models import StockPhotoReport
    car = _focus_with_stock_photo(images)
    headers = {'Authorization': f'Bearer {sign_in(user, "A phone")[1]}'}
    _db.session.commit()
    phone = app.test_client()
    shown = phone.get(f'/api/v1/cars/{car.id}', headers=headers).json['car']
    assert shown['picture'] == LINK and shown['stock_picture'] is True and shown['own_picture'] is False
    said = phone.post(f'/api/v1/cars/{car.id}/picture/wrong', headers=headers)
    assert said.status_code == 200 and said.json['car']['picture'] == 'https://example.org/free.jpg'
    assert said.json['car']['stock_picture'] is False
    assert [r.who for r in StockPhotoReport.query.all()] == [f'u{user.id}']
    assert phone.post(f'/api/v1/cars/{car.id}/picture/wrong').status_code == 401          # with no key: signed out


def test_a_defender_is_shown_in_its_own_length(app, images, monkeypatch):
    """A 90 is a short car and a 110 a long one; the register says which in the version."""
    assert photos.sized('DEFENDER', '90 2.2 TD XS HARD TOP') == 'DEFENDER 90'
    assert photos.sized('Defender', 'TD5 110 County') == 'Defender 110'
    assert photos.sized('Defender', None) == 'Defender' and photos.sized('Defender 90', '90 XS') == 'Defender 90'
    assert photos.sized('A SERIES', '180 PROGRESSIVE') == 'A SERIES' and photos.sized(None, None) == ''
    # The stock service is asked for a Defender, and only a picture that says it is a 90 will do
    hit = {'manufacturer_desc': 'Land Rover', 'model_range_desc': 'Defender', 'derivative_desc': 'Works V8', 'image_ids': {'front': 'v8'}}
    images['answers'] = [Answer({'success': True, 'result': [hit]})]
    assert photos.stock_photo('LAND ROVER', 'DEFENDER 90', 2015) is None
    assert images['calls'][0][1]['model_range_desc'] == 'DEFENDER' and len(images['calls']) == 1
    hits = [dict(hit, derivative_desc='110 XS', image_ids={'front': 'long'}), dict(hit, derivative_desc='90 XS', image_ids={'front': 'short'})]
    images['answers'] = [Answer({'success': True, 'result': hits}), Answer(IMAGE)]
    assert photos.stock_photo('LAND ROVER', 'DEFENDER 90', 2015) == LINK and images['calls'][-1][1]['image_id'] == 'short'
    # ...and the free search is asked for a 90, on a car's own page too
    asked = []
    monkeypatch.setattr('garagesystem.cars.utils.fetch_car_image', lambda make, model, *a, **k: asked.append(model) or 'https://example.org/90.jpg')
    app.config['STOCK_PHOTOS_PER_DAY'] = 0
    car = Car(garage_id=1, registration='151D1', make='LAND ROVER', model='DEFENDER', variant='90 2.2 TD XS HARD TOP', year=2015,
              image_url='https://images.example/x.webp?X-Amz-Expires=1', image_until=datetime.utcnow() - timedelta(days=1))
    _db.session.add(car)
    _db.session.commit()
    photos.retire()
    assert asked == ['DEFENDER 90'] and car.image_url == 'https://example.org/90.jpg'


def test_a_free_picture_of_the_other_length_is_passed_over(app):
    import re
    from garagesystem.cars.utils import _image_words
    words, pattern = _image_words('LAND ROVER', 'DEFENDER 90')
    assert words == 'Land Rover Defender 90'
    assert re.search(pattern, 'File:2015 Land Rover Defender 90 XS TD 2.2 Front.jpg', re.I)
    assert not re.search(pattern, 'File:Land Rover Defender 110 Station Wagon 2016 - rear.jpg', re.I)


def test_a_car_taxed_as_a_commercial_is_pictured_as_the_car_it_is(app):
    def kept(*theirs, body='VAN'):
        return [f['body_type_desc'] for f in photos._same_body([{'body_type_desc': t} for t in theirs], body)]
    assert kept('SUV') == ['SUV']                                         # a Range Rover the register calls a van
    assert kept('Convertible', '5 Door Hatchback', 'Sedan') == ['5 Door Hatchback']
    assert kept('SUV', 'Panel Van') == ['Panel Van']                      # there is a van: only it will do
    assert kept('Convertible') == [] and kept('SUV', body='ESTATE') == []
