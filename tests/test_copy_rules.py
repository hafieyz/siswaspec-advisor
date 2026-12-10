"""House style for what students read (owner, 2026-12-05): no dashes, and
prices in the cards' format, "RM 3,999". The prompt asks for it; the eval
fails on a miss. Nothing rewrites the model's text."""
from test_shop_dates import DATES, LZ, SP, data

from advisor.copy_rules import copy_problems
from advisor.prompts import system_prompt, tool_definitions


def test_clean_text_has_no_problems():
    assert copy_problems('Bajet RM 3,000 cukup. RM 999 pun boleh, dan RM 12,499 untuk gaming.') == []
    assert copy_problems('16GB RAM cukup untuk Revit: harga RM 2,499.') == []
    assert copy_problems('') == []


def test_dashes_are_problems():
    assert copy_problems('Ya, betul — saya dah semak.') == ['dash "—"']
    assert copy_problems('RM 3,000–4,000') == ['dash "–"']
    assert copy_problems('16GB RAM - cukup untuk IDE') == ['dash " - "']


def test_hyphenated_words_are_fine():
    assert copy_problems('betul-betul, i5-1334U, Wi-Fi, 2-in-1') == []


def test_unformatted_prices_are_problems():
    assert copy_problems('harga RM3299 melebihi bajet RM2500') == ['price "RM3299"', 'price "RM2500"']
    assert copy_problems('RM 3299') == ['price "RM 3299"']
    assert copy_problems('RM3,299') == ['price "RM3,299"']
    assert copy_problems('sekitar RM4k') == ['price "RM4k"']


def test_cents_are_allowed_when_formatted():
    assert copy_problems('RM 2,499.00') == []
    assert copy_problems('RM2,499.00') == ['price "RM2,499.00"']


def test_the_prompt_and_reason_field_ask_for_the_house_style():
    d = data(DATES, SP, LZ)
    p = system_prompt(d)
    assert 'RM 3,999' in p and 'dash' in p.lower()
    # The prompt's own text sets the example: no dashes, except where the
    # rule names them.
    rest = p.replace('"—"', '').replace('"–"', '')
    assert '—' not in rest and '–' not in rest
    show = next(t for t in tool_definitions(d) if t['function']['name'] == 'show_laptops')
    reasons = show['function']['parameters']['properties']['reasons']['description']
    assert 'RM 3,999' in reasons and 'dash' in reasons.lower()


def test_a_word_glued_to_a_price_is_not_part_of_it():
    # "RM 7,000.Kalau": a missing space after the full stop, not a "k" price.
    assert copy_problems('Bajet RM 7,000.Kalau nak lebih ringan, cuba ini.') == []
    assert copy_problems('Bajet RM4k.') == ['price "RM4k"']
    assert copy_problems('Bajet RM 4k sahaja') == ['price "RM 4k"']
