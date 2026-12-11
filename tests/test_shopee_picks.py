"""Shopee picks in Tanya (site docs/specs/shopee-picks.md).

A priced pick (checked within 48 hours, linked on invl.me) is an ordinary
listing in the budget ranking. The course step shows no picks card and tells
the model about no picks (owner, 2026-12-11)."""
import asyncio
import json

import httpx

from advisor import ranking
from advisor.catalog import Catalog, build_catalog, http_fetcher
from conftest import (CHECKED, LISTINGS, PEERS, REQUIREMENTS, FakeModel, call, events, of, run_input, settings, text, tools)
from advisor.app import create_app
from advisor.limits import MemoryLimits
from fastapi.testclient import TestClient


def P(id_, courses, deeplink='https://invl.me/x', **extra):
    return {'id': id_, 'name': 'Laptop ' + id_, 'variant': '16GB, 512GB', 'shopName': 'Kedai ' + id_,
            'courses': courses, 'why': 'Good for ' + id_, 'whyMs': 'Sesuai ' + id_,
            'url': 'https://shopee.com.my/product/1/2', 'deeplink': deeplink, **extra}


PICKS = {'picks': [
    P('a', ['Business-Humanities', 'CS']),
    P('b', ['CS']),
    P('c', ['Business-Humanities'], deeplink=None),
    P('d', ['Business-Humanities'], deeplink='http://invl.me/plain'),
    P('e', ['Business-Humanities'], deeplink='https://invl.me.evil.test/x'),
    P('f', ['Business-Humanities']),
    P('g', ['Business-Humanities']),
    P('h', ['Business-Humanities']),
    P('i', ['Unknown-Group']),
    {'id': 'broken'},
]}


def data(picks=PICKS):
    models = {'generated_at': '2026-12-01T22:30:00+00:00', 'models': [m for m, _ in LISTINGS]}
    specs = {'specs': {m['id']: s for m, s in LISTINGS if s}}
    return build_catalog(models, specs, PEERS, REQUIREMENTS, picks_doc=picks)


def client(model, picks=PICKS):
    async def fetch():
        return data(picks)
    app = create_app(settings(), catalog=Catalog(fetch), model=model, limits=MemoryLimits(),
                     refresh_in_background=False)
    return TestClient(app)


def post(c, body):
    return c.post('/agent', json=body, headers={'X-Forwarded-For': '203.0.113.9', 'Accept': 'text/event-stream'})


def payloads(evts, name):
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']) for e in of(evts, 'TOOL_CALL_ARGS') if names.get(e['toolCallId']) == name]


def test_catalog_keeps_only_picks_with_an_invl_me_link_and_a_known_shape():
    d = data()
    assert [p.id for p in d.picks] == ['a', 'b', 'f', 'g', 'h', 'i']
    a = d.picks[0]
    assert a.url == 'https://invl.me/x' and a.courses == ('Business-Humanities', 'CS')
    assert a.why == 'Good for a' and a.why_ms == 'Sesuai a'


def test_no_picks_file_means_no_picks():
    assert data(None).picks == ()
    assert data({'picks': 'nope'}).picks == ()


def test_the_course_step_shows_no_picks_and_tells_the_model_of_none():
    # Unpriced picks for Business-Humanities exist (a, f, g, h); none are sent.
    for cat, course in (('Business-Humanities', 'Culinary Arts'), ('CS', 'Komputer')):
        model = FakeModel([tools(call('show_peers', category=cat)), text('Ok.')])
        [p] = payloads(events(post(client(model), run_input(course))), 'show_peers')
        assert 'picks' not in p
        [res] = [json.loads(m['content']) for m in model.received[-1] if m['role'] == 'tool']
        assert 'shopeePicks' not in res and 'picksNote' not in res


def test_unpriced_picks_never_join_the_budget_ranking():
    d = data()
    res = ranking.search(d, 'Business-Humanities', 5000, None)
    ids = {s.listing.id for s in res.results}
    assert not ids & {p.id for p in d.picks}


def test_the_fetcher_reads_the_picks_file():
    site = 'https://siswaspecs.com'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f'{site}/data/models.json':
            return httpx.Response(200, json={'models': [{'id': 'm', 'name': 'Acer', 'priceRm': 1500, 'url': 'https://invl.me/m', 'priceCheckedAt': CHECKED}]})
        if url == f'{site}/data/shopee-picks.json':
            return httpx.Response(200, json=PICKS)
        if url == f'{site}/data/model-specs.json':
            return httpx.Response(200, json={'specs': {}})
        return httpx.Response(200, json=[])

    d = asyncio.run(http_fetcher(site, 'https://api', transport=httpx.MockTransport(handler))())
    assert [p.id for p in d.picks][:2] == ['a', 'b']


def test_a_missing_picks_file_does_not_sink_the_catalog():
    site = 'https://siswaspecs.com'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f'{site}/data/models.json':
            return httpx.Response(200, json={'models': [{'id': 'm', 'name': 'Acer', 'priceRm': 1500, 'url': 'https://invl.me/m', 'priceCheckedAt': CHECKED}]})
        if url == f'{site}/data/shopee-picks.json':
            return httpx.Response(404)
        return httpx.Response(200, json={'specs': {}} if 'specs' in url else [])

    d = asyncio.run(http_fetcher(site, 'https://api', transport=httpx.MockTransport(handler))())
    assert list(d.listings) == ['m'] and d.picks == ()


# ---------------------------------------------------- daily prices (step 3) ----
from datetime import datetime, timedelta, timezone

NOW = datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)
SPEC = {'ramGb': 16, 'storageGb': 512, 'cpu': 'i5-13420H', 'gpu': None, 'os': 'windows', 'multiVariant': False, 'confidence': 'high'}


def priced_row(pick_id='a', hours=2, url='https://invl.me/x', price=2500):
    return {'id': 'm-1:' + pick_id, 'shop': 'shopee', 'pickId': pick_id, 'name': 'Laptop ' + pick_id + ' 16GB, 512GB',
            'variant': '16GB, 512GB', 'priceRm': price, 'priceCheckedAt': (NOW - timedelta(hours=hours)).isoformat(), 'url': url}


def priced_data(rows, missing=(), picks=PICKS):
    models = {'generated_at': NOW.isoformat(), 'shopee_generated_at': NOW.isoformat(), 'models': rows,
              'shopee_picks': {'checkedAt': NOW.isoformat(), 'priced': [r['pickId'] for r in rows], 'linkOnly': [], 'missing': list(missing)}}
    specs = {'specs': {r['id']: SPEC for r in rows}}
    return build_catalog(models, specs, PEERS, REQUIREMENTS, now=NOW, picks_doc=picks)


def test_a_pick_price_checked_within_48_hours_is_a_listing_with_its_invl_me_link():
    d = priced_data([priced_row('a', hours=47)])
    x = d.listings['m-1:a']
    assert x.pick_id == 'a' and x.url == 'https://invl.me/x' and x.price_rm == 2500 and not x.multi_variant


def test_a_pick_price_older_than_48_hours_is_not_shown():
    d = priced_data([priced_row('a', hours=49)])
    assert 'm-1:a' not in d.listings


def test_a_pick_row_without_a_check_time_or_off_invl_me_is_not_shown():
    r = priced_row('a')
    del r['priceCheckedAt']
    assert 'm-1:a' not in priced_data([r]).listings
    assert 'm-1:b' not in priced_data([priced_row('b', url='https://shopee.com.my/product/1/2')]).listings


def test_a_priced_pick_joins_the_budget_ranking():
    d = priced_data([priced_row('a')])
    res = ranking.search(d, 'Business-Humanities', 3000, None)
    assert 'm-1:a' in {s.listing.id for s in res.results}


# --------------------------------------------- whole feed (site step 2) ----
# Every laptop in the Shopee feed is a row now, not just the picks
# (site docs/specs/shopee-picks.md, Whole feed). Any Shopee row needs an
# invl.me link and a price checked within 48 hours, pick or not. A used
# laptop is left out of Tanya's ranking. A "Dari RM X" price (priceFrom) is
# the cheapest variant's, so the listing is multi-variant.

def feed_row(id_='f', hours=2, url='https://invl.me/f', **extra):
    return {'id': 'm-9:' + id_, 'shop': 'shopee', 'name': 'ASUS Vivobook 15 ' + id_, 'priceRm': 2400,
            'priceCheckedAt': (NOW - timedelta(hours=hours)).isoformat(), 'url': url, **extra}


def feed_data(rows):
    models = {'generated_at': NOW.isoformat(), 'shopee_generated_at': NOW.isoformat(), 'models': rows}
    return build_catalog(models, {'specs': {r['id']: SPEC for r in rows}}, PEERS, REQUIREMENTS, now=NOW, picks_doc=None)


def test_a_feed_row_without_a_pick_is_a_listing_with_its_invl_me_link():
    x = feed_data([feed_row('f')]).listings['m-9:f']
    assert x.pick_id is None and x.url == 'https://invl.me/f' and x.price_rm == 2400


def test_a_feed_row_needs_invl_me_and_a_fresh_check_like_a_pick():
    d = feed_data([feed_row('old', hours=49), feed_row('plain', url='https://shopee.com.my/product/9/1'),
                   {k: v for k, v in feed_row('nocheck').items() if k != 'priceCheckedAt'}])
    assert d.listings == {}


def test_a_used_laptop_is_left_out():
    d = feed_data([feed_row('used', used=True), feed_row('new', used=False)])
    assert list(d.listings) == ['m-9:new']


def test_a_from_price_marks_the_listing_multi_variant():
    d = feed_data([feed_row('a', priceFrom=True), feed_row('b')])
    assert d.listings['m-9:a'].multi_variant and not d.listings['m-9:b'].multi_variant
