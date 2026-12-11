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
