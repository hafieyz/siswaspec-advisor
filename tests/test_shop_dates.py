"""Price dates per shop, and the shop in what the AI sees.

Shopee and Lazada prices are fetched on different days, so a single date
would make one of them look fresher than it is."""
import json

import conftest
from conftest import FakeModel, call, events, make_client, run_input, shown_listings, text, tools

from advisor.agent import quick_match
from advisor.catalog import build_catalog
from advisor.prompts import system_prompt

SP = {'id': 'm-1', 'name': 'ASUS Vivobook 14', 'priceRm': 2500, 'url': 'https://invl.me/a', 'priceCheckedAt': conftest.CHECKED, 'imageHash': 'abc'}
LZ = {'id': 'lz-1', 'shop': 'lazada', 'name': 'Lenovo IdeaPad Slim 3 i5 16GB 512GB Laptop', 'priceRm': 2400,
      'url': 'https://s.lazada.com.my/s.AAA', 'imageUrl': 'https://my-live-01.slatic.net/p/a.jpg'}
SPECS = {'ramGb': 16, 'storageGb': 512, 'cpu': 'i5-1335U', 'gpu': None, 'os': 'windows', 'multiVariant': False}
DATES = {'generated_at': '2026-07-01T00:00:00Z', 'shopee_generated_at': '2026-07-01T00:00:00Z',
         'lazada_generated_at': '2026-12-04T01:00:00Z'}


def data(doc, *rows):
    return build_catalog({**doc, 'models': list(rows)}, {'specs': {r['id']: SPECS for r in rows}}, [], [])


# ---------------------------------------------------------------- catalog ----
def test_each_shop_keeps_its_own_price_date():
    d = data(DATES, SP, LZ)
    assert d.prices_as_of_by_shop == {'shopee': '2026-07-01T00:00:00Z', 'lazada': '2026-12-04T01:00:00Z'}
    assert d.prices_as_of == '2026-07-01T00:00:00Z'  # unchanged for older site code


def test_only_shops_with_listings_get_a_date():
    assert data(DATES, LZ).prices_as_of_by_shop == {'lazada': '2026-12-04T01:00:00Z'}
    assert data(DATES, SP).prices_as_of_by_shop == {'shopee': '2026-07-01T00:00:00Z'}


def test_an_older_file_without_shop_dates_uses_generated_at_for_shopee():
    assert data({'generated_at': '2026-07-01T00:00:00Z'}, SP).prices_as_of_by_shop == {'shopee': '2026-07-01T00:00:00Z'}


# ---------------------------------------------------- what the AI sees ----
def with_lazada(monkeypatch):
    m, _ = conftest.L('lz-1', LZ['name'], 2400, 16, 512, 'i5-1335U', None, 'windows')
    row = {**m, **LZ}
    del row['imageHash'], row['ratingStar'], row['sold']
    monkeypatch.setattr(conftest, 'LISTINGS', conftest.LISTINGS + [(row, SPECS)])
    plain = conftest.catalog_data
    def dated():
        d = plain()
        d.prices_as_of_by_shop = {**d.prices_as_of_by_shop, 'lazada': '2026-12-04T01:00:00Z'}
        return d
    monkeypatch.setattr(conftest, 'catalog_data', dated)


def search_result(model):
    for m in model.received[-1]:
        if m['role'] == 'tool':
            return json.loads(m['content'])


def test_search_results_tell_the_ai_each_laptops_shop(monkeypatch):
    with_lazada(monkeypatch)
    def search(budget):
        model = FakeModel([tools(call('search_laptops', category='CS', budget_rm=budget)), text('ok')])
        client, _ = make_client(model)
        client.post('/agent', json=run_input(f'CS RM{budget}'), headers={'X-Forwarded-For': '203.0.113.5', 'Accept': 'text/event-stream'})
        return search_result(model)
    cheap, dear = search(2450), search(4000)
    assert {r['id']: r['shop'] for r in cheap['results']}.get('lz-1') == 'lazada'
    assert all(r['shop'] == 'shopee' for r in dear['results'] if r['id'] != 'lz-1')
    assert cheap['pricesAsOfByShop'] == {'shopee': '2026-12-01T22:30:00+00:00', 'lazada': '2026-12-04T01:00:00Z'}


def test_the_prompt_gives_each_shops_price_date():
    p = system_prompt(data(DATES, SP, LZ))
    assert 'Shopee prices from 2026-07-01' in p
    assert 'Lazada prices from 2026-12-04' in p


# --------------------------------------------------------- site payloads ----
def test_shown_cards_and_quick_match_carry_dates_per_shop(monkeypatch):
    with_lazada(monkeypatch)
    model = FakeModel([tools(call('search_laptops', category='CS', budget_rm=2450)), tools(call('show_laptops', ids=['lz-1'])), text('ok')])
    client, _ = make_client(model)
    r = client.post('/agent', json=run_input('CS RM2450'), headers={'X-Forwarded-For': '203.0.113.5', 'Accept': 'text/event-stream'})
    evts = events(r)
    names = {e['toolCallId']: e['toolCallName'] for e in evts if e['type'] == 'TOOL_CALL_START'}
    payloads = [json.loads(e['delta']) for e in evts if e['type'] == 'TOOL_CALL_ARGS' and names.get(e['toolCallId']) == 'show_laptops']
    assert payloads and 'lazada' in payloads[-1]['pricesAsOfByShop']
    assert shown_listings(evts)[0]['id'] == 'lz-1'
    qm = quick_match(conftest.catalog_data(), 'CS', 3000, None)
    assert qm['pricesAsOfByShop'] == {'shopee': '2026-12-01T22:30:00+00:00', 'lazada': '2026-12-04T01:00:00Z'}


def test_a_shop_whose_rows_are_all_unusable_gets_no_date():
    # Rows without RAM or CPU are never searched or shown (Listing.usable), so
    # a shop with only such rows gets no date in the prompt or payloads.
    d = build_catalog({**DATES, 'models': [SP, LZ]}, {'specs': {SP['id']: SPECS}}, [], [])
    assert d.prices_as_of_by_shop == {'shopee': '2026-07-01T00:00:00Z'}
