"""Lazada rows in models.json (Lazada spec): shop, image and link allow-lists,
and the shop on every card. A row without shop is a Shopee row."""
import conftest
from conftest import FakeModel, call, events, make_client, run_input, shown_listings, text, tools

from advisor.catalog import LAZADA_IMAGE_HOSTS, build_catalog

LZ = {'id': 'lz-1', 'shop': 'lazada', 'name': 'Lenovo IdeaPad Slim 3 i5 16GB 512GB Laptop', 'priceRm': 2400,
      'url': 'https://s.lazada.com.my/s.AAA', 'imageUrl': 'https://my-live-01.slatic.net/p/a.jpg', 'commRate': 6.2}
SPECS = {'ramGb': 16, 'storageGb': 512, 'cpu': 'i5-1335U', 'gpu': None, 'os': 'windows', 'multiVariant': False}


def build(*rows):
    return build_catalog({'generated_at': '2026-12-20T01:00:00Z', 'models': list(rows)},
                         {'specs': {r['id']: SPECS for r in rows}}, [], []).listings


def test_a_row_without_shop_is_shopee():
    x = build({'id': 'm-1', 'name': 'ASUS Vivobook 14', 'priceRm': 2500, 'url': 'https://invl.me/a', 'priceCheckedAt': conftest.CHECKED, 'imageHash': 'abc'})['m-1']
    assert x.shop == 'shopee'
    assert x.image_url is None


def test_a_lazada_row_keeps_its_shop_link_and_photo():
    assert 'my-live-01.slatic.net' in LAZADA_IMAGE_HOSTS and 'filebroker-cdn.lazada.com.my' in LAZADA_IMAGE_HOSTS
    x = build(LZ)['lz-1']
    assert x.shop == 'lazada'
    assert x.url == 'https://s.lazada.com.my/s.AAA'
    assert x.image_url == 'https://my-live-01.slatic.net/p/a.jpg'


def test_a_lazada_photo_on_the_singapore_cdn_is_kept():
    # About a quarter of the Lazada rows have their photo on sg-test-11.slatic.net;
    # the site allows it (app.js LAZADA_IMAGE_HOSTS, _headers img-src), so the
    # advisor must too, or those chat cards show the empty laptop icon.
    x = build({**LZ, 'imageUrl': 'https://sg-test-11.slatic.net/p/d85e8629a02becf3d9a7b8c52e914baf.png'})['lz-1']
    assert x.image_url == 'https://sg-test-11.slatic.net/p/d85e8629a02becf3d9a7b8c52e914baf.png'


def test_a_lazada_photo_or_link_on_another_host_is_dropped():
    x = build({**LZ, 'imageUrl': 'https://evil.example/a.jpg', 'url': 'https://evil.example/s.AAA'})['lz-1']
    assert x.image_url is None
    assert x.url is None
    y = build({**LZ, 'imageUrl': 'http://my-live-01.slatic.net/a.jpg', 'url': 'https://shopee.com.my/x'})['lz-1']
    assert y.image_url is None and y.url is None


def test_cards_carry_the_shop_and_the_right_photo(monkeypatch):
    m, _ = conftest.L('lz-1', LZ['name'], 2400, 16, 512, 'i5-1335U', None, 'windows')
    row = {**m, **LZ}
    del row['imageHash'], row['ratingStar'], row['sold']
    monkeypatch.setattr(conftest, 'LISTINGS', conftest.LISTINGS + [(row, SPECS)])
    def show(budget, ids):
        model = FakeModel([tools(call('search_laptops', category='CS', budget_rm=budget)), tools(call('show_laptops', ids=ids)), text('ok')])
        client, _ = make_client(model)
        r = client.post('/agent', json=run_input(f'CS RM{budget}'), headers={'X-Forwarded-For': '203.0.113.5', 'Accept': 'text/event-stream'})
        return {c['id']: c for c in shown_listings(events(r))}
    lz = show(2450, ['lz-1'])['lz-1']
    assert lz['shop'] == 'lazada'
    assert lz['imageUrl'] == 'https://my-live-01.slatic.net/p/a.jpg'
    assert lz['url'] == 'https://s.lazada.com.my/s.AAA'
    sp = show(4000, ['win-16-512-igpu'])['win-16-512-igpu']
    assert sp['shop'] == 'shopee'
    assert sp['imageUrl'] == 'https://down-my.img.susercontent.com/file/img-win-16-512-igpu'
