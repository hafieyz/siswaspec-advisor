"""Lazada in ranking (Lazada spec): no rating or sales data, so its popularity
part is the average of the Shopee candidates (neither a penalty nor a boost);
an exact tie goes to Lazada (current price); commission never matters."""
from advisor import ranking
from advisor.catalog import build_catalog

from conftest import L, REQUIREMENTS


def lazada(id, name, price, ram, storage, cpu, comm=6.0):
    m, s = L(id, name, price, ram, storage, cpu, None, 'windows')
    m = {**m, 'shop': 'lazada', 'url': f'https://s.lazada.com.my/s.{id}', 'commRate': comm}
    for k in ('imageHash', 'ratingStar', 'sold'):
        del m[k]
    return m, s


def scored(listings, category='CS'):
    models = {'generated_at': '2026-12-20T00:00:00Z', 'image_base': '', 'models': [m for m, _ in listings]}
    data = build_catalog(models, {'specs': {m['id']: s for m, s in listings if s}}, [], REQUIREMENTS)
    return ranking.score_all(list(data.listings.values()), data.requirements[category], [], None)


def order(result):
    return [s.listing.id for s in result]


def test_an_exact_tie_puts_lazada_first():
    sp = L('sp', 'Lenovo IdeaPad Slim 3 i5-13420H 16GB 512GB', 2500, 16, 512, 'i5-13420H', None, 'windows')
    lz = lazada('lz-1', 'Lenovo IdeaPad Slim 3 i5-13420H 16GB 512GB Laptop', 2500, 16, 512, 'i5-13420H')
    r = scored([sp, lz])
    assert r[0].score == r[1].score
    assert order(r) == ['lz-1', 'sp']


def test_lazada_popularity_is_the_shopee_average():
    a = L('a', 'ASUS Vivobook 14 i5-13420H 16GB 512GB', 2500, 16, 512, 'i5-13420H', None, 'windows', rating=5.0, sold=9999)
    b = L('b', 'Acer Aspire 5 i5-13420H 16GB 512GB', 2500, 16, 512, 'i5-13420H', None, 'windows', rating=3.0, sold=0)
    lz = lazada('lz-1', 'HP 15 i5-13420H 16GB 512GB Laptop', 2500, 16, 512, 'i5-13420H')
    parts = {s.listing.id: s.parts['shopee'] for s in scored([a, b, lz])}
    assert parts['lz-1'] == round((parts['a'] + parts['b']) / 2, 1)
    assert scored([lz])[0].parts['shopee'] == round(ranking.WEIGHTS['shopee'] * 0.5, 1)


def test_a_better_fit_shopee_listing_still_wins():
    sp = L('sp', 'ASUS Vivobook 16 i7-13620H 32GB 1TB', 3000, 32, 1024, 'i7-13620H', None, 'windows', rating=4.9, sold=500)
    lz = lazada('lz-1', 'Lenovo IdeaPad Slim 3 i5-13420H 16GB 512GB Laptop', 3000, 16, 512, 'i5-13420H')
    assert order(scored([sp, lz]))[0] == 'sp'


def test_commission_never_changes_the_order():
    hi = lazada('lz-b', 'HP 15 i5-13420H 16GB 512GB Laptop', 2500, 16, 512, 'i5-13420H', comm=10.0)
    lo = lazada('lz-a', 'HP 15 i5-13420H 16GB 512GB Laptop', 2500, 16, 512, 'i5-13420H', comm=0.1)
    assert order(scored([hi, lo])) == ['lz-a', 'lz-b']
    cheap_hi = lazada('lz-c', 'HP 15 i5-13420H 16GB 512GB Laptop', 2400, 16, 512, 'i5-13420H', comm=10.0)
    assert order(scored([lo, cheap_hi]))[0] == 'lz-c'
