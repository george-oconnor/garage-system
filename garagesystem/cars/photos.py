"""A stock photo of a car, from One Auto API's image service.

Used where someone is shown a car before they have a picture of it: the
car a visitor looked up, a car being looked at with a view to buying, and a
car that has just been added. Everywhere else, and once the stock photo's
time is up, the picture is the owner's own upload or a free one from
Wikimedia Commons (cars/utils.fetch_car_image).

The licence is narrow. A link may be kept and reused for seven days from
its issue and no longer; the picture itself may not be downloaded, cached
or re-hosted, so it is always shown straight from the link. Finding a
picture is free; each link costs 18c, so one is reused for every car of
the same model, year and colour while it lasts, and the site makes no more
than STOCK_PHOTOS_PER_DAY of them in a day (0 is off).

The service files its pictures by body and trim, and some are filed wrong
(its 2018-on Focus 'Trend' is a saloon of the shape before). Nothing in its
answer says so, so a picture an administrator calls the wrong car is taken
down, never asked for again, and the next one of that model is used.
Anyone shown a stock photo can say it is the wrong car: their own car
loses it at once, and the report waits on the Admin page.
"""
import json
import re
import secrets
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import or_

from garagesystem import db, oneauto
from garagesystem.models import Car, StockPhoto, StockPhotoReport

CENTS = 18                      # what the image service charges for one link
LASTS = timedelta(days=7)
SPARE = timedelta(hours=2)          # a link this close to its end isn't handed to a new car
SEARCH, IMAGE, IMAGE_CENTS = '/vehicleimagery/imagesearch/', '/vehicleimagery/imagefromid/', 18
VIEWS = ('front_right', 'front_left', 'front', 'right', 'left')


def daily_cap():
    return max(int(current_app.config.get('STOCK_PHOTOS_PER_DAY', 0) or 0), 0)


def on():
    return daily_cap() > 0 and oneauto.configured()


def made_today(now=None):
    return StockPhoto.query.filter(StockPhoto.issued_at >= (now or datetime.utcnow()) - timedelta(days=1)).count()


def _key(make, model, year, colour, body=None):
    # The body is only in the key when it is known, so a hatchback is never
    # handed the link that was issued for a saloon.
    parts = (make, model, year, colour) + ((body,) if body else ())
    return '|'.join(' '.join(str(x or '').lower().split()) for x in parts)[:200]


# Models sold in lengths that look like different cars, where the length is in
# the version ('90 2.2 TD XS HARD TOP') and not in the model.
LENGTHS = {'DEFENDER': ('90', '110', '130')}


def sized(model, variant):
    """The model as a picture has to show it: 'DEFENDER 90' for a Defender
    whose version says it is a 90, and the model as it is for any other."""
    model = ' '.join(str(model or '').split())
    lengths = LENGTHS.get(model.upper(), ())
    words = re.findall(r'[A-Z0-9]+', str(variant or '').upper())
    return next((f'{model} {w}' for w in words[:2] if w in lengths), model)


def _length_of(model):
    """('DEFENDER', '90') for a model named with its length, else (model, None)."""
    base, _, last = ' '.join(str(model or '').split()).rpartition(' ')
    return (base, last) if last in LENGTHS.get(base.upper(), ()) else (model, None)


def body_in(raw):
    """The body a lookup's own answer gives the car ('HATCHBACK'), or ''.
    raw is the provider's answer as it was kept, text or already read."""
    try:
        answer = json.loads(raw) if isinstance(raw, str) else (raw or {})
        result = answer.get('result') or {}
        return str(result.get('body_type_desc') or '').strip()
    except (ValueError, AttributeError, TypeError):
        return ''


# The register and the image service word a body differently. Each line is one shape.
BODIES = (('saloon', 'sedan'), ('estate', 'wagon', 'touring', 'tourer'), ('hatchback', 'liftback', 'hatch'),
          ('convertible', 'cabriolet', 'roadster', 'cabrio'), ('coupe', 'coup\u00e9'), ('suv', 'jeep', 'crossover'),
          ('van', 'panel van'))
MADE_INTO_VANS = [group for group in BODIES if group[0] in ('suv', 'estate', 'hatchback')]
# What a paint's name says of its finish, not of its colour.
FINISHES = {'metallic', 'pearl', 'pearlescent', 'mica', 'effect', 'matt', 'matte', 'solid', 'tricoat', 'crystal', 'premium'}
SPELT = {'grey': ('grey', 'gray'), 'gray': ('grey', 'gray')}


def _same_body(found, body):
    """The pictures of this body. A model comes as a hatchback, a saloon and
    an estate, and the wrong one looks like the wrong car, so when the body
    is known and the service names bodies, only a matching one will do
    (none at all is better: a free picture is found instead). The two
    services don't word a body alike ('SALOON' and 'Sedan', 'ESTATE' and
    'Wagon', 'Hatchback' and '5 Door Hatchback'): one naming the other, or
    both being words for one shape, is a match.

    A car taxed as a commercial is a 'VAN' on the register whatever its
    shape, so a van of a model that has no van is the car it was made from."""
    want = ' '.join(str(body or '').lower().split())
    if not want:
        return found
    named = [f for f in found if str(f.get('body_type_desc') or '').strip()]
    if not named:
        return found

    def shape(words):
        return next((group for group in BODIES if any(word in words for word in group)), None)

    def alike(f):
        has = ' '.join(str(f.get('body_type_desc')).lower().split())
        return has == want or has in want or want in has or (shape(has) is not None and shape(has) == shape(want))
    matching = [f for f in named if alike(f)]
    if not matching and 'van' in want.split():
        matching = [f for f in named if shape(str(f.get('body_type_desc')).lower()) in MADE_INTO_VANS]
    return matching


def _in_year(found, year):
    """The pictures of the shape sold that year. Each says the years it
    stands for (image_valid_from_year, image_valid_to_year, the second empty
    while the shape is current); one that says neither is kept."""
    try:
        year = int(year)
    except (TypeError, ValueError):
        return found

    def covers(f):
        try:
            first, last = f.get('image_valid_from_year'), f.get('image_valid_to_year')
            return (first is None or int(first) <= year) and (last is None or year <= int(last))
        except (TypeError, ValueError):
            return True
    return [f for f in found if covers(f)]


def _paint(names, colour):
    """The service's own name for a paint of this colour ('Race Red' for
    red), or None. It lists a make's paints by name and paints the car in
    one that is asked for by that name; a plain 'Red' it refuses. The colour
    has to be what the paint is, not a word in passing ('Silver Blue
    Metallic' is a blue), and the plainest name is taken."""
    want = str(colour or '').strip().lower()
    if not want or not isinstance(names, (list, tuple)):
        return None
    wanted = SPELT.get(want, (want,))
    best = None
    for name in names:
        words = [w for w in re.findall(r'[a-z]+', str(name).lower()) if w not in FINISHES]
        if not words or words[-1] not in wanted:
            continue
        rank = (len(words), len(str(name)), str(name))
        if best is None or rank < best[0]:
            best = (rank, str(name))
    return best[1] if best else None


def _of(image_id):
    """The picture an image id is a view of: the id without its view number
    ('…-2' is the front right of '…')."""
    head, _, view = str(image_id or '').rpartition('-')
    return head if head and view.isdigit() else str(image_id or '')


def _refused():
    """The pictures an administrator has called the wrong car."""
    rows = StockPhoto.query.filter(StockPhoto.wrong.is_(True), StockPhoto.image_id.isnot(None)).all()
    return {_of(row.image_id) for row in rows}


def stock_photo(make, model, year, colour=None, body=None, now=None):
    """A link to a picture of this model in this colour and body, or None:
    from the ones already issued while they last, otherwise a new one if
    there is a picture and the day's limit allows."""
    if not (on() and make and model and year):
        return None
    now = now or datetime.utcnow()
    key = _key(make, model, year, colour, body)
    # A car whose body isn't known takes a link issued for any body of the model, as it would a new one.
    alike = StockPhoto.key == key
    if not body:
        alike = or_(alike, StockPhoto.key.startswith(key + '|', autoescape=True))
    held = (StockPhoto.query.filter(alike, StockPhoto.wrong.is_(False), StockPhoto.issued_at > now - LASTS + SPARE)
            .order_by(StockPhoto.issued_at.desc()).first())
    if held is not None:
        return held.url
    if made_today(now) >= daily_cap():
        return None
    named, length = _length_of(model)
    found, _ = oneauto.ask(SEARCH, {'manufacturer_desc': make, 'model_range_desc': named, 'manufactured_year': year})
    found = [f for f in found if isinstance(f, dict) and isinstance(f.get('image_ids'), dict)] if isinstance(found, list) else []
    found = _same_body(_in_year(found, year), body)
    if length:
        # Only one that says it is this length: the service doesn't tell a 90 from a 110 otherwise.
        found = [f for f in found if length in str(f.get('derivative_desc') or '').split()]
    refused = _refused()
    picked = next(((f, f['image_ids'][v]) for f in found for v in VIEWS
                   if f['image_ids'].get(v) and _of(f['image_ids'][v]) not in refused), None)
    if picked is None:
        return None
    hit, image_id = picked
    ask = {'image_id': image_id, 'image_background': 'Transparent', 'image_width_px': 800, 'image_format': 'webp',
           'include_shadow': 'true'}
    answer = None
    paint = _paint(hit.get('colour_desc_list'), colour)
    if paint:
        answer, _ = oneauto.ask(IMAGE, {**ask, 'colour_desc': paint})
    if not isinstance(answer, dict):
        # No paint of that colour, or one it wouldn't use: it says so without charging, and the car comes in its own.
        answer, _ = oneauto.ask(IMAGE, ask)
    url = str(answer.get('image_url') or '') if isinstance(answer, dict) else ''
    if not url.startswith('https://'):
        return None
    db.session.add(StockPhoto(key=key, url=url, issued_at=now, image_id=str(image_id)[:80]))
    db.session.commit()
    return url


def in_use(now=None):
    """The stock photos being shown now, newest first: for the Car Analytics page,
    where one that is the wrong car is taken down."""
    now = now or datetime.utcnow()
    return (StockPhoto.query.filter(StockPhoto.url != '', StockPhoto.wrong.is_(False), StockPhoto.issued_at > now - LASTS)
            .order_by(StockPhoto.issued_at.desc()).all())


def take_down(photo):
    """This picture is the wrong car. It stops being shown, is never asked
    for again, and each car that had it gets the next picture of its model
    (or a free one). Returns how many cars changed."""
    url = photo.url
    photo.wrong, photo.url = True, ''
    db.session.commit()
    changed = 0
    for car in (Car.query.filter(Car.image_url == url).all() if url else []):
        car.image_url = first_picture(car.make, sized(car.model, car.variant), car.year, car.color, body_in(car.lookup_data))
        car.image_until = until_of(car.image_url)
        changed += 1
    db.session.commit()
    return changed


def until_of(url):
    """When a picture's link stops being usable, or None for a picture that
    isn't one of these (and so has no end)."""
    if not url:
        return None
    issued = StockPhoto.query.filter_by(url=url).order_by(StockPhoto.issued_at.desc()).first()
    return issued.issued_at + LASTS if issued is not None else None


def free_picture(make, model, year, same_age=False):
    """A free picture of the model, or None. Never raises."""
    from garagesystem.cars.utils import fetch_car_image
    try:
        return fetch_car_image(make, model, year, same_age=same_age)
    except Exception:
        return None


def member(user):
    """Who a report is from, when they have an account."""
    return f'u{user.id}'


def visitor():
    """Who a report is from, when they have none: a made-up name that says
    nothing of them. The site keeps it in their session, so one browser
    counts once; nothing of the visitor's own is kept."""
    return 'v' + secrets.token_hex(12)


def report(url, who):
    """Someone shown this picture says it is the wrong car. Noted once a
    person, for an administrator to decide (Admin page). True when it is a
    stock photo on show; anything else isn't one to report."""
    photo = (StockPhoto.query.filter(StockPhoto.url == url, StockPhoto.wrong.is_(False))
             .order_by(StockPhoto.issued_at.desc()).first()) if url else None
    if photo is None:
        return False
    if not StockPhotoReport.query.filter_by(stock_photo_id=photo.id, who=who).first():
        db.session.add(StockPhotoReport(stock_photo_id=photo.id, who=who))
        db.session.commit()
    return True


def report_on(car, who):
    """The same, of the picture on someone's own car. Their car is theirs
    to judge: it loses the picture at once for a free one, whatever is
    decided for everyone else. True when the car was showing a stock photo."""
    if not car.stock_until:
        return False
    report(car.image_url, who)
    car.image_url, car.image_until = free_picture(car.make, sized(car.model, car.variant), car.year), None
    db.session.commit()
    return True


def settle(photo):
    """An administrator says the picture is the right car: its reports go."""
    StockPhotoReport.query.filter_by(stock_photo_id=photo.id).delete(synchronize_session=False)
    db.session.commit()


def first_picture(make, model, year, colour=None, body=None, same_age=False):
    """The picture a car starts with: a stock photo if there is one, else a
    free one. body is the lookup's own word for the car's shape where there
    was a lookup (body_in). Never raises: a picture is a nicety."""
    try:
        url = stock_photo(make, model, year, colour, body)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('stock photo')
        url = None
    return url or free_picture(make, model, year, same_age)


def retire(now=None):
    """Take down every stock photo whose seven days are up, putting a free
    picture in its place where there is one, and forget the old links.
    Returns how many cars changed. Run by the nightly job; a page never
    shows an expired one in the meantime (Car.picture)."""
    now = now or datetime.utcnow()
    changed = 0
    for car in Car.query.filter(Car.image_until.isnot(None), Car.image_until <= now).all():
        car.image_url, car.image_until = free_picture(car.make, sized(car.model, car.variant), car.year), None
        changed += 1
    # The link goes; the row stays, so what was spent on photos can still be counted.
    StockPhoto.query.filter(StockPhoto.issued_at <= now - LASTS, StockPhoto.url != '').update(
        {'url': ''}, synchronize_session=False)
    db.session.commit()
    return changed
