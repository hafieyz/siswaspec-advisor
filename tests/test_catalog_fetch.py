"""The catalog fetcher and the default addresses after the move to siswaspecs.com."""
import asyncio

import httpx

from advisor.catalog import http_fetcher
from advisor.config import load_settings
from conftest import CHECKED

OLD = 'https://siswaspec.netlify.app'
NEW = 'https://siswaspecs.com'
MODELS = {'models': [{'id': 'a', 'name': 'Acer Aspire 3', 'priceRm': 1500, 'url': 'https://invl.me/a', 'priceCheckedAt': CHECKED}]}


def test_fetch_follows_a_redirect_to_the_new_site():
    # Netlify sends the old address to the primary domain with a 301. A fetcher
    # that stops at the 301 loses the laptop list.
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(OLD):
            return httpx.Response(301, headers={'location': NEW + request.url.path})
        if url == f'{NEW}/data/models.json':
            return httpx.Response(200, json=MODELS)
        if url == f'{NEW}/data/model-specs.json':
            return httpx.Response(200, json={'specs': {}})
        return httpx.Response(200, json=[])

    fetch = http_fetcher(OLD, 'https://api', transport=httpx.MockTransport(handler))
    data = asyncio.run(fetch())
    assert list(data.listings) == ['a']


def test_defaults_point_at_siswaspecs_com(monkeypatch):
    monkeypatch.delenv('SITE_BASE', raising=False)
    monkeypatch.delenv('ADVISOR_ALLOWED_ORIGINS', raising=False)
    s = load_settings()
    assert s.site_base == NEW
    assert s.allowed_origins == [NEW, 'https://www.siswaspecs.com', OLD]


def test_refresh_protects_last_good_data_but_never_expired_prices():
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from advisor.catalog import Catalog
    from conftest import catalog_data

    async def run():
        good = catalog_data()
        source = good

        async def fetch():
            return source

        catalog = Catalog(fetch)
        await catalog.refresh()
        stamp = catalog.last_success
        assert stamp and catalog.ready and not catalog.degraded
        for source in (replace(good, requirements={}), replace(good, requirements={'CS': good.requirements['CS']}),
                       replace(good, listings={k: replace(x, cpu=None) for k, x in good.listings.items()})):
            await catalog.refresh()
            assert catalog.ready and catalog.degraded and catalog.data is good
            assert catalog.last_success == stamp
        catalog._expire(datetime.now(timezone.utc) + timedelta(hours=49))
        assert not catalog.ready and not catalog.data.listings
        source = good
        await catalog.refresh()
        assert catalog.ready and not catalog.degraded

    asyncio.run(run())


def test_cache_duration_respects_next_price_expiry():
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from advisor.catalog import Catalog
    from conftest import catalog_data

    async def fetch():
        data = catalog_data()
        key = next(iter(data.listings))
        data.listings[key] = replace(data.listings[key], expires_at=datetime.now(timezone.utc) + timedelta(seconds=25))
        return data

    catalog = Catalog(fetch)
    asyncio.run(catalog.refresh())
    assert 0 < catalog.cache_seconds() <= 25
    catalog._expire(datetime.now(timezone.utc) + timedelta(seconds=30))
    assert catalog.ready and catalog.degraded
    assert len(catalog.data.listings) == len(catalog_data().listings) - 1
