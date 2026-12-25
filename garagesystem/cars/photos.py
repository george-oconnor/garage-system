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
"""
import json
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import or_

from garagesystem import db, oneauto
from garagesystem.models import Car, StockPhoto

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


def body_in(raw):
    """The body a lookup's own answer gives the car ('HATCHBACK'), or ''.
    raw is the provider's answer as it was kept, text or already read."""
    try:
        answer = json.loads(raw) if isinstance(raw, str) else (raw or {})
        result = answer.get('result') or {}
        return str(result.get('body_type_desc') or '').strip()
    except (ValueError, AttributeError, TypeError):
        return ''


def _same_body(found, body):
    """The pictures of this body. A model comes as a hatchback, a saloon and
    an estate, and the wrong one looks like the wrong car, so when the body
    is known and the service names bodies, only a matching one will do
    (none at all is better: a free picture is found instead). The two
    services don't always word a body alike ('Hatchback', '5 Door
    Hatchback'), so one naming the other is a match."""
    want = ' '.join(str(body or '').lower().split())
    if not want:
        return found
    named = [f for f in found if str(f.get('body_type_desc') or '').strip()]
    if not named:
        return found

    def alike(f):
        has = ' '.join(str(f.get('body_type_desc')).lower().split())
        return has == want or has in want or want in has
    return [f for f in named if alike(f)]


def _in_colour(found, colour):
    """The same pictures, those that come in this colour first: the service
    lists each one's own paints ('Race Red'), and one it has no red for is
    drawn in whatever it does have."""
    want = str(colour or '').strip().lower()
    if not want:
        return found

    def has(f):
        return any(want in str(c).lower() for c in (f.get('colour_desc_list') or []))
    return sorted(found, key=lambda f: not has(f))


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
    held = (StockPhoto.query.filter(alike, StockPhoto.issued_at > now - LASTS + SPARE)
            .order_by(StockPhoto.issued_at.desc()).first())
    if held is not None:
        return held.url
    if made_today(now) >= daily_cap():
        return None
    found, _ = oneauto.ask(SEARCH, {'manufacturer_desc': make, 'model_range_desc': model, 'manufactured_year': year})
    found = [f for f in found if isinstance(f, dict) and f.get('image_ids')] if isinstance(found, list) else []
    if not found:
        return None
    found = _in_colour(_same_body(found, body), colour)
    if not found:
        return None
    ids = found[0]['image_ids']
    image_id = next((ids[v] for v in VIEWS if ids.get(v)), None)
    if not image_id:
        return None
    ask = {'image_id': image_id, 'image_background': 'Transparent', 'image_width_px': 800, 'image_format': 'webp',
           'include_shadow': 'true'}
    answer = None
    if colour:
        answer, _ = oneauto.ask(IMAGE, {**ask, 'generic_colour_desc': str(colour).title()})
    if not isinstance(answer, dict):
        answer, _ = oneauto.ask(IMAGE, ask)     # a colour it doesn't know isn't charged for; take its own
    url = str(answer.get('image_url') or '') if isinstance(answer, dict) else ''
    if not url.startswith('https://'):
        return None
    db.session.add(StockPhoto(key=key, url=url, issued_at=now))
    db.session.commit()
    return url


def until_of(url):
    """When a picture's link stops being usable, or None for a picture that
    isn't one of these (and so has no end)."""
    if not url:
        return None
    issued = StockPhoto.query.filter_by(url=url).order_by(StockPhoto.issued_at.desc()).first()
    return issued.issued_at + LASTS if issued is not None else None


def first_picture(make, model, year, colour=None, body=None, same_age=False):
    """The picture a car starts with: a stock photo if there is one, else a
    free one. body is the lookup's own word for the car's shape where there
    was a lookup (body_in). Never raises: a picture is a nicety."""
    from garagesystem.cars.utils import fetch_car_image
    try:
        url = stock_photo(make, model, year, colour, body)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('stock photo')
        url = None
    if url:
        return url
    try:
        return fetch_car_image(make, model, year, same_age=same_age)
    except Exception:
        return None


def retire(now=None):
    """Take down every stock photo whose seven days are up, putting a free
    picture in its place where there is one, and forget the old links.
    Returns how many cars changed. Run by the nightly job; a page never
    shows an expired one in the meantime (Car.picture)."""
    from garagesystem.cars.utils import fetch_car_image
    now = now or datetime.utcnow()
    changed = 0
    for car in Car.query.filter(Car.image_until.isnot(None), Car.image_until <= now).all():
        try:
            car.image_url = fetch_car_image(car.make, car.model, car.year)
        except Exception:
            car.image_url = None
        car.image_until = None
        changed += 1
    # The link goes; the row stays, so what was spent on photos can still be counted.
    StockPhoto.query.filter(StockPhoto.issued_at <= now - LASTS, StockPhoto.url != '').update(
        {'url': ''}, synchronize_session=False)
    db.session.commit()
    return changed
