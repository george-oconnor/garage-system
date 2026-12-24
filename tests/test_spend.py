"""The Admin page's One Auto figures count everything the site pays for,
not only reports on a car in the garage."""
import json
from datetime import datetime, timedelta

from garagesystem import db as _db, settings
from garagesystem.cars import photos
from garagesystem.models import Purchase, StockPhoto, VehicleLookup


def test_lookups_photos_and_things_sold_without_a_car_are_counted(app, user):
    now = datetime.utcnow()
    long_ago = now - timedelta(days=70)
    _db.session.add_all([
        VehicleLookup(user_id=user.id, registration='251D561', provider='oneauto', success=True, charged=True),
        VehicleLookup(user_id=user.id, registration='251D562', provider='oneauto', success=False, charged=False),   # an outage: not paid for
        VehicleLookup(user_id=user.id, registration='OLD1', provider='regcheck', success=True, charged=True),      # another provider
        VehicleLookup(user_id=user.id, registration='WMWXR31080TL12345', provider='oneauto-vin', success=True, charged=True),
        VehicleLookup(user_id=user.id, registration='WMWXR31080TL00000', provider='oneauto-vin', success=True, charged=True, date_added=long_ago),
        StockPhoto(key='a', url='https://img.example/a', issued_at=now),
        StockPhoto(key='b', url='', issued_at=long_ago),                                                            # its link long gone
        Purchase(user_id=user.id, kind='vin_decode', amount_cents=199, status='delivered', token='t1', live=True,
                 details=json.dumps({'ask': {}, 'answer': {}, 'cost_cents': 54})),
        Purchase(user_id=user.id, kind='model_value', amount_cents=299, status='delivered', token='t2', live=True,
                 details=json.dumps({'ask': {}, 'answer': {}, 'cost_cents': 79})),
        Purchase(user_id=user.id, kind='vin_decode', amount_cents=199, status='refunded', token='t3', live=True,
                 details=json.dumps({'ask': {}})),                                                                  # nothing found, nothing paid
    ])
    _db.session.commit()
    rows = {r['title']: (r['bought'], r['cents']) for r in settings.other_spend()}
    assert rows == {'Plate lookups': (1, 18), 'VIN lookups': (2, 36), 'Stock photos': (2, 36),
                    'VIN Decoder': (1, 54), 'Valuation by model': (1, 79)}
    spend = settings.overview(now)['spend']
    assert spend['ever'] == 18 + 36 + 36 + 54 + 79
    assert spend['month'] == spend['ever'] - 18 - 18          # the old VIN lookup and the old photo
    assert {'title': 'VIN Decoder', 'bought': 1, 'cents': 54} in spend['by_kind']


def test_a_photo_past_its_seven_days_loses_its_link_but_stays_counted(app):
    now = datetime.utcnow()
    _db.session.add(StockPhoto(key='a', url='https://img.example/a', issued_at=now - timedelta(days=8)))
    _db.session.commit()
    photos.retire(now)
    kept = StockPhoto.query.one()
    assert kept.url == '' and photos.until_of('https://img.example/a') is None and photos.until_of('') is None
