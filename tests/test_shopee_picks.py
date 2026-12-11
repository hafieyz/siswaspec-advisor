"""Shopee picks in Tanya's course step (site docs/specs/shopee-picks.md).

Unpriced picks appear only with the course step (show_peers), never among the
budget-ranked cards. Chosen from data/shopee-picks.json by course group, in
file order, never by commission. A pick shows only once its tracking link is
https on invl.me."""
import asyncio
import json

import httpx

from advisor import ranking
from advisor.catalog import Catalog, build_catalog, http_fetcher
from conftest import (LISTINGS, PEERS, REQUIREMENTS, FakeModel, call, events, of, run_input, settings, text, tools)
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


def test_the_course_step_shows_up_to_three_picks_for_the_category_in_file_order():
    model = FakeModel([tools(call('show_peers', category='Business-Humanities')), text('Ok.')])
    [p] = payloads(events(post(client(model), run_input('Culinary Arts'))), 'show_peers')
    assert [x['id'] for x in p['picks']] == ['a', 'f', 'g']
    assert p['picks'][0] == {'id': 'a', 'name': 'Laptop a', 'variant': '16GB, 512GB', 'shopName': 'Kedai a',
                             'why': 'Good for a', 'whyMs': 'Sesuai a', 'url': 'https://invl.me/x'}
    # No price on an unpriced pick, ever.
    assert all('priceRm' not in x for x in p['picks'])


def test_picks_show_even_when_nobody_has_shared_yet():
    model = FakeModel([tools(call('show_peers', category='CS')), text('Belum ada.')])
    [p] = payloads(events(post(client(model), run_input('Komputer'))), 'show_peers')
    assert [x['id'] for x in p['picks']] == ['a', 'b']


def test_a_category_with_no_picks_sends_no_picks_key():
    model = FakeModel([tools(call('show_peers', category='Health-Medicine')), text('Belum ada.')])
    [p] = payloads(events(post(client(model), run_input('Nursing'))), 'show_peers')
    assert 'picks' not in p


def test_the_model_is_told_the_picks_have_no_price():
    model = FakeModel([tools(call('show_peers', category='Business-Humanities')), text('Ok.')])
    events(post(client(model), run_input('Culinary Arts')))
    [res] = [json.loads(m['content']) for m in model.received[-1] if m['role'] == 'tool']
    assert [x['name'] for x in res['shopeePicks']] == ['Laptop a', 'Laptop f', 'Laptop g']
    assert 'price' in res['picksNote'].lower() and 'budget' in res['picksNote'].lower()


def test_picks_never_join_the_budget_ranking():
    d = data()
    res = ranking.search(d, 'Business-Humanities', 5000, None)
    ids = {s.listing.id for s in res.results}
    assert not ids & {p.id for p in d.picks}


def test_the_fetcher_reads_the_picks_file():
    site = 'https://siswaspecs.com'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f'{site}/data/models.json':
            return httpx.Response(200, json={'models': [{'id': 'm', 'name': 'Acer', 'priceRm': 1500}]})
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
            return httpx.Response(200, json={'models': [{'id': 'm', 'name': 'Acer', 'priceRm': 1500}]})
        if url == f'{site}/data/shopee-picks.json':
            return httpx.Response(404)
        return httpx.Response(200, json={'specs': {}} if 'specs' in url else [])

    d = asyncio.run(http_fetcher(site, 'https://api', transport=httpx.MockTransport(handler))())
    assert list(d.listings) == ['m'] and d.picks == ()
