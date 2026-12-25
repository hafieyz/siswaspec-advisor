"""The model sometimes searches, talks about the laptops, and never calls
show_laptops. The student must still get the cards."""
import json

import pytest

from conftest import FakeModel, call, events, make_client, of, run_input, shown_listings, text, tools


def ask(*turns, message='CS RM4000'):
    client, _ = make_client(FakeModel(list(turns)))
    evts = events(client.post('/agent', json=run_input(message)))
    assert not of(evts, 'RUN_ERROR')
    return evts


def search(category='CS', budget=4000):
    return tools(call('search_laptops', category=category, budget_rm=budget))


def test_a_search_without_cards_shows_what_it_found():
    evts = ask(search(), text('Saya cadangkan tiga laptop ini.'))
    cards = shown_listings(evts)
    assert cards and all(c['priceRm'] <= 4000 and not c['overBudget'] for c in cards)
    types = [e['type'] for e in evts]
    assert types.index('TEXT_MESSAGE_END') < types.index('TOOL_CALL_START')
    assert types[-1] == 'RUN_FINISHED'
    payload = json.loads(of(evts, 'TOOL_CALL_ARGS')[0]['delta'])
    assert payload['category'] == 'CS' and payload['budgetRm'] == 4000


def test_nothing_in_budget_shows_the_cheapest_marked_over_budget():
    cards = shown_listings(ask(search(budget=1500), text('Bajet ketat.')))
    assert len(cards) == 1 and cards[0]['overBudget'] is True


def test_the_last_search_wins():
    cards = shown_listings(ask(search(budget=7000), search('Health-Medicine', 2000), text('Ini dia.')))
    assert cards and all(c['priceRm'] <= 2000 for c in cards)


def test_ids_the_model_made_up_are_replaced_by_the_real_ones():
    cards = shown_listings(ask(search(), tools(call('show_laptops', ids=['made-up'])), text('Ini dia.')))
    assert cards


@pytest.mark.parametrize('turns', [
    [search(), tools(call('show_laptops', ids=['thinkpad-e14'])), text('Ini dia.')],
    [search(), tools(call('find_laptops', names=['ThinkPad E14', 'Vivobook 14'])),
     tools(call('show_comparison', ids=['thinkpad-e14', 'win-16-512-igpu'])), text('Ini dia.')],
])
def test_cards_the_model_showed_are_not_shown_again(turns):
    assert len(of(ask(*turns), 'TOOL_CALL_START')) == 1


def test_no_search_no_cards():
    assert not of(ask(text('Apa kursus anda?'), message='hai'), 'TOOL_CALL_START')


def test_running_out_of_rounds_still_shows_them():
    assert shown_listings(ask(*[search() for _ in range(12)]))
