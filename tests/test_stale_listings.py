"""A shop whose prices are older than LISTING_MAX_AGE_DAYS is left out of the
catalog, so Quick Match and the AI never offer a months-old price. The site
hides the same listings from Cari Model (siswaspec, stale-shop.cjs). The shop
comes back by itself once its data is fresh again."""
from datetime import datetime, timezone

from advisor.catalog import build_catalog
from advisor.config import load_settings

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
SP = {'id': 'm-1', 'name': 'ASUS Vivobook 14', 'priceRm': 2500, 'url': 'https://invl.me/a', 'priceCheckedAt': NOW.isoformat()}
LZ = {'id': 'lz-1', 'shop': 'lazada', 'name': 'Lenovo IdeaPad Slim 3', 'priceRm': 2400,
      'url': 'https://s.lazada.com.my/s.AAA'}
SPECS = {'ramGb': 16, 'storageGb': 512, 'cpu': 'i5-1335U', 'gpu': None, 'os': 'windows', 'multiVariant': False}


def data(shopee, lazada, max_age=60):
    doc = {'generated_at': shopee, 'shopee_generated_at': shopee, 'lazada_generated_at': lazada,
           'models': [SP, LZ]}
    return build_catalog(doc, {'specs': {'m-1': SPECS, 'lz-1': SPECS}}, [], [],
                         max_age_days=max_age, now=NOW)


def test_old_shopee_is_dropped_and_lazada_kept():
    d = data('2026-07-30T22:31:23+00:00', '2026-12-05T01:00:00Z')
    assert set(d.listings) == {'lz-1'}
    assert d.prices_as_of_by_shop == {'lazada': '2026-12-05T01:00:00Z'}
    # The single date the AI quotes is now Lazada's, not the hidden Shopee one.
    assert d.prices_as_of == '2026-12-05T01:00:00Z'


def test_old_lazada_is_dropped_the_same_way():
    d = data('2026-12-04T00:00:00Z', '2026-09-01T00:00:00Z')
    assert set(d.listings) == {'m-1'}
    assert d.prices_as_of_by_shop == {'shopee': '2026-12-04T00:00:00Z'}


def test_both_inside_the_limit_are_kept():
    d = data('2026-10-10T00:00:00Z', '2026-12-05T01:00:00Z')  # 56 days and today
    assert set(d.listings) == {'m-1', 'lz-1'}


def test_exactly_sixty_days_is_still_shown():
    assert 'm-1' in data('2026-10-06T23:00:00Z', '2026-12-05T01:00:00Z').listings


def test_without_a_limit_nothing_is_dropped():
    d = data('2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', max_age=None)
    assert set(d.listings) == {'m-1', 'lz-1'}


def test_a_shop_with_no_date_is_kept():
    doc = {'models': [SP, LZ]}
    d = build_catalog(doc, {'specs': {}}, [], [], max_age_days=60, now=NOW)
    assert set(d.listings) == {'m-1', 'lz-1'}


def test_the_limit_is_a_setting(monkeypatch):
    assert load_settings().listing_max_age_days == 60
    monkeypatch.setenv('LISTING_MAX_AGE_DAYS', '30')
    assert load_settings().listing_max_age_days == 30
