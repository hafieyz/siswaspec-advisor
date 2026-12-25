"""Nearby shops in the chat (site docs/specs/shops-in-chat.md): the model names
the campus, the site works out the shops. Named apart from test_shops.py, which
is about Shopee and Lazada."""
import json

import pytest

from advisor.agent import RunState, frontend_show_shops
from advisor.prompts import CAMPUSES, system_prompt, tool_definitions
from conftest import FakeModel, call, catalog_data, events, make_client, of, run_input, shown_listings, text, tools


@pytest.fixture
def state():
    return RunState(data=catalog_data())


@pytest.mark.parametrize('args, payload', [
    ({'campus': 'uitm'}, {'campus': 'uitm'}),
    ({'campus': 'uitm', 'town': 'Shah Alam'}, {'campus': 'uitm'}),
    ({'town': '  Puchong \n Jaya '}, {'town': 'Puchong Jaya'}),
    ({'campus': 'harvard', 'town': 'Ipoh'}, {'town': 'Ipoh'}),
    ({}, {}),
    ({'campus': 'harvard'}, {}),
    ({'campus': ['uitm'], 'town': 5}, {}),
    ({'town': '   '}, {}),
])
def test_only_a_known_campus_or_a_town_goes_out(state, args, payload):
    assert frontend_show_shops(state, args)[0] == payload


def test_a_long_town_is_cut(state):
    assert len(frontend_show_shops(state, {'town': 'x' * 500})[0]['town']) == 40


def test_the_model_is_told_it_does_not_know_the_shops(state):
    assert 'distance' in frontend_show_shops(state, {'campus': 'um'})[1]['note']


def test_the_model_can_only_name_the_campuses_the_site_has():
    tool = next(t['function'] for t in tool_definitions(catalog_data()) if t['function']['name'] == 'show_shops')
    assert tool['parameters']['properties']['campus']['enum'] == list(CAMPUSES) and len(CAMPUSES) == 21
    prompt = system_prompt(catalog_data())
    assert all(label in prompt for label in CAMPUSES.values())


def test_the_site_gets_the_call_and_the_reply_follows():
    client, _ = make_client(FakeModel([tools(call('show_shops', campus='usim')), text('Saya cari kedai dekat USIM.')]))
    evts = events(client.post('/agent', json=run_input('Kedai baiki laptop dekat USIM?')))
    assert not of(evts, 'RUN_ERROR') and evts[-1]['type'] == 'RUN_FINISHED'
    assert [e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')] == ['show_shops']
    assert json.loads(of(evts, 'TOOL_CALL_ARGS')[0]['delta']) == {'campus': 'usim'}


# --- the same safety net for a comparison the model forgot to show ---------
def ask(*turns):
    client, _ = make_client(FakeModel(list(turns)))
    evts = events(client.post('/agent', json=run_input('ThinkPad E14 atau Vivobook 14?')))
    assert not of(evts, 'RUN_ERROR')
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return evts, [(names[e['toolCallId']], json.loads(e['delta'])) for e in of(evts, 'TOOL_CALL_ARGS')]


def find(*names, **extra):
    return tools(call('find_laptops', names=list(names), **extra))


def test_a_comparison_the_model_forgot_is_shown_without_a_pick():
    evts, sent = ask(find('ThinkPad E14', 'Vivobook 14', category='CS'), text('ThinkPad lebih baik.'))
    assert [n for n, _ in sent] == ['show_comparison']
    assert [x['id'] for x in sent[0][1]['listings']] == ['thinkpad-e14', 'win-16-512-igpu']
    assert sent[0][1]['pick'] is None
    types = [e['type'] for e in evts]
    assert types.index('TEXT_MESSAGE_END') < types.index('TOOL_CALL_START')


def test_the_stand_in_for_an_unlisted_laptop_is_in_it():
    _, sent = ask(find('ThinkPad E14', 'Framework Laptop 13'), text('Framework tiada.'))
    assert sent[0][1]['listings'][1]['substituteFor'] == 'Framework Laptop 13'


def test_one_laptop_is_not_a_comparison():
    assert ask(find('ThinkPad E14'), text('Okay.'))[1] == []


def test_a_comparison_already_shown_is_not_repeated():
    _, sent = ask(find('ThinkPad E14', 'Vivobook 14'),
                  tools(call('show_comparison', ids=['thinkpad-e14', 'win-16-512-igpu'])), text('Ini dia.'))
    assert len(sent) == 1


def test_laptop_cards_already_shown_are_enough():
    evts, sent = ask(find('ThinkPad E14', 'Vivobook 14'), tools(call('search_laptops', category='CS', budget_rm=4000)),
                     tools(call('show_laptops', ids=['thinkpad-e14'])), text('Ini dia.'))
    assert shown_listings(evts) and len(sent) == 1
