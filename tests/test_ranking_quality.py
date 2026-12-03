"""What ranking.search recommends: the same function behind GET /match (Quick
Match) and the AI's search_laptops tool.

The first test is the real result that prompted these rules (2026-12-03):
for Architecture at RM4500 the top pick was an Intel N95 + MX330 laptop, and
the same laptop from a second shop took another of the three slots.
"""
from advisor import ranking
from advisor.catalog import build_catalog

from conftest import L, REQUIREMENTS


def search(listings, category, budget, preference=None):
    models = {'generated_at': '2026-12-01T00:00:00+00:00', 'image_base': '',
              'models': [m for m, _ in listings]}
    specs = {'specs': {m['id']: s for m, s in listings if s}}
    data = build_catalog(models, specs, [], REQUIREMENTS)
    return ranking.search(data, category, budget, preference)


def ids(result):
    return [s.listing.id for s in result.results]


ORE_A = L('ore-a', '2026 ORE MX3 15.6" Laptop Intel N95 Nvdia MX330 32GB RAM 2TB', 1922,
          32, 2048, 'Intel N95', 'MX330', 'windows', rating=5.0, sold=2)
ORE_B = L('ore-b', '2026 ORE MX3 15.6" Laptop Nvdia MX330 Intel N95 32GB RAM 2TB', 1911,
          32, 2048, 'Intel N95', 'MX330', 'windows', rating=None, sold=None)
GS66 = L('gs66', 'MSI STEALTH GS66 i9-10th RTX 2070 Super Max Q 64GB 2TB', 3490,
         64, 2048, 'i9-10th', 'RTX 2070 Super Max Q', 'windows', rating=4.6, sold=16, display='MSI Stealth GS66')
CYBORG = L('cyborg', 'MSI Cyborg 15 i7-13620H RTX 4050 16GB 512GB', 3899,
           16, 512, 'i7-13620H', 'RTX 4050 6GB', 'windows', display='MSI Cyborg 15 A13VEK')


def test_the_december_architecture_result_no_longer_happens():
    r = search([ORE_A, ORE_B, GS66, CYBORG], 'Architecture', 4500)
    assert ids(r) == ['gs66', 'cyborg']


def test_entry_cpus_are_never_recommended_even_for_light_courses():
    celeron = L('celeron', 'Acer Celeron N4500 8GB 256GB', 900, 8, 256, 'Celeron N4500', None, 'windows')
    y_series = L('y', 'Ultra-thin i7-8500Y 16GB 2TB', 1066, 16, 2048, 'i7-8500Y', None, 'windows')
    ok = L('ok', 'Lenovo IdeaPad i5-1235U 8GB 512GB', 1900, 8, 512, 'i5-1235U', None, 'windows')
    r = search([celeron, y_series, ok], 'Business-Humanities', 3000)
    assert ids(r) == ['ok']


def test_heavy_courses_need_at_least_a_capable_cpu():
    old_h = L('old', 'Dell i5 8th Gen GTX 1650 16GB 512GB', 2200, 16, 512, 'i5 8th Gen', 'GTX 1650 4GB', 'windows')
    r = search([old_h, CYBORG], 'Engineering', 5000)
    assert ids(r) == ['cyborg']


def test_a_weak_discrete_gpu_fails_where_one_is_required_but_not_elsewhere():
    mx = L('mx', 'Asus i5-1135G7 MX330 16GB 512GB', 2300, 16, 512, 'i5-1135G7', 'MX330', 'windows')
    assert ids(search([mx], 'Architecture', 5000)) == []
    assert ids(search([mx], 'CS', 5000)) == ['mx']


def test_nothing_fits_offers_the_cheapest_laptop_that_really_meets_the_minimum():
    r = search([ORE_A, GS66], 'Architecture', 2500)
    assert r.nothing_fits and r.cheapest_meeting_specs.listing.id == 'gs66'


def test_unknown_parts_pass_but_rank_below_known_ones():
    # "i7" with no generation and "NVIDIA (unspecified)" can't be placed. They
    # aren't rejected, but they earn no CPU/GPU credit.
    # (A brand is in the title: a no-name laptop with an unknown CPU is out.)
    vague = L('vague', 'MSI Gaming laptop i7 NVIDIA 16GB 512GB', 3899, 16, 512, 'i7', 'NVIDIA (unspecified)', 'windows')
    r = search([vague, CYBORG], 'Architecture', 5000)
    assert ids(r) == ['cyborg', 'vague']


def test_cpu_counts_for_more_than_ram_past_the_minimum():
    big_ram_old_cpu = L('ram', 'ThinkPad i5 8th Gen 32GB 1TB', 2000, 32, 1024, 'i5 8th Gen', None, 'windows')
    fast_cpu = L('fast', 'Vivobook i7-13620H 16GB 512GB', 2000, 16, 512, 'i7-13620H', None, 'windows')
    r = search([big_ram_old_cpu, fast_cpu], 'CS', 3000)
    assert ids(r) == ['fast', 'ram']


def test_the_same_laptop_from_several_shops_appears_once():
    a = L('a', 'ASUS TUF A15 R7 16GB 512GB RTX 4050', 3500, 16, 512, 'Ryzen 7 7435HS', 'RTX 4050 6GB', 'windows',
          display='ASUS TUF Gaming A15')
    b = L('b', 'READY STOCK ASUS TUF A15 RTX4050', 3550, 16, 512, 'Ryzen 7 7435HS', 'RTX 4050 6GB', 'windows',
          display='ASUS TUF Gaming A15')
    other = L('c', 'Lenovo LOQ 15 R7 16GB 512GB RTX 4050', 3600, 16, 512, 'Ryzen 7 7435HS', 'RTX 4050 6GB', 'windows',
              display='Lenovo LOQ 15')
    r = search([a, b, other], 'Engineering', 5000)
    assert len(ids(r)) == 2 and 'c' in ids(r) and len({'a', 'b'} & set(ids(r))) == 1


def test_unbranded_listings_with_identical_specs_count_as_one_laptop():
    one = L('u1', '【Three-year warranty】NEW Core i9-8950HK 16GB 1TB', 1017, 16, 1024, 'i9-8950HK', None, 'windows')
    two = L('u2', '2026 15.6" Portable Laptop Intel Core i9-8950HK 16GB 1TB', 1090, 16, 1024, 'i9-8950HK', None, 'windows')
    assert len(ids(search([one, two], 'CS', 3000))) == 1


# 2026-12-03: no-name "NEW Core i9-8950HK" laptops at ~RM1000 ranked first for
# Health-Medicine and Business-Humanities, ahead of real refurbished EliteBooks.
# A CPU claim in a title we can't tie to a laptop brand is unverified: it
# counts as "basic" at most.
NONAME_I9 = L('noname-i9', '【Three-year warranty】NEW Core i9-8950HK (6-core CPU) laptop 16GB RAM 1TB SSD', 1017,
              16, 1024, 'i9-8950HK', None, 'windows', rating=4.9, sold=40)
NONAME_VAGUE_I9 = L('noname-core-i9', '【3-Year-Warranty】New 15.6" Intel Core i9 Gaming Laptop 16GB RAM 1TB SSD', 1255,
                    16, 1024, 'Core i9', None, 'windows', rating=4.9, sold=40)
ELITEBOOK = L('elitebook', 'FREE 🎁 [R] HP EliteBook ProBook Laptops 840 640 G9 Core i7 12th Gen 16GB 512GB', 1099,
              16, 512, 'i7 12th Gen', None, 'windows', rating=4.8, sold=30, display='HP EliteBook ProBook')


def test_a_noname_i9_does_not_outrank_a_known_laptop():
    for category in ('Health-Medicine', 'Business-Humanities', 'CS'):
        r = search([NONAME_I9, NONAME_VAGUE_I9, ELITEBOOK], category, 2500)
        assert ids(r)[0] == 'elitebook', category


def test_noname_cpu_claims_cannot_pass_a_capable_floor():
    # Architecture needs a "capable" CPU; a no-name i9 claim doesn't prove one.
    gpu = L('noname-rtx', '2026 NEW Gaming Laptop Core i9-12900H RTX 3060 16GB 1TB', 2500,
            16, 1024, 'i9-12900H', 'RTX 3060 6GB', 'windows')
    assert ids(search([gpu, CYBORG], 'Architecture', 5000)) == ['cyborg']


def test_a_brand_in_the_title_counts_without_a_clean_name():
    # Spec extraction found no model line, but "MSI" is in the title.
    msi = L('msi', 'MSI Gaming Laptop Intel Core i5-13420H RTX 3050 4GB 16GB RAM 512GB SSD', 4200,
            16, 512, 'i5-13420H', 'RTX 3050 4GB', 'windows')
    assert ids(search([msi], 'Architecture', 5000)) == ['msi']


def test_a_noname_laptop_with_an_unknown_cpu_is_not_recommended():
    # Title claims "i9-8950hk i7"; extraction kept "i7", which can't be placed.
    vague = L('noname-i7', '【Three-year warranty】15.6" Intel Core i9-8950hk i7 Laptop 16GB 1TB SSD', 1088,
              16, 1024, 'i7', None, 'windows')
    branded_vague = L('hp-i7', 'HP Laptop i7 16GB 1TB', 1500, 16, 1024, 'i7', None, 'windows')
    assert ids(search([vague, branded_vague], 'Health-Medicine', 2500)) == ['hp-i7']
