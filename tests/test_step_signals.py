"""Motion round (site docs/specs/motion-round.md, part B): the advisor tells the
site which step it is on (STEP_STARTED / STEP_FINISHED with a stepName) so the
chat's thinking orb can show the real step, never a made-up one."""
from conftest import FakeModel, call, events, make_client, run_input, text, tools


def post(client, body, ip='203.0.113.9'):
    return client.post('/agent', json=body, headers={'X-Forwarded-For': ip, 'Accept': 'text/event-stream'})


def steps(evts):
    return [(e['type'], e['stepName']) for e in evts if e['type'] in ('STEP_STARTED', 'STEP_FINISHED')]


def test_steps_follow_the_tools_in_order():
    model = FakeModel([
        tools(call('get_course_requirements', category='Engineering')),
        tools(call('search_laptops', category='Engineering', budget_rm=3000)),
        text('Ini tiga pilihan.'),
    ])
    client, _ = make_client(model)
    evts = events(post(client, run_input('Kejuruteraan, RM3000')))
    assert steps(evts) == [
        ('STEP_STARTED', 'course_requirements'), ('STEP_FINISHED', 'course_requirements'),
        ('STEP_STARTED', 'search_laptops'), ('STEP_FINISHED', 'search_laptops'),
        ('STEP_STARTED', 'compose'), ('STEP_FINISHED', 'compose'),
    ]


def test_a_plain_reply_has_no_steps():
    client, _ = make_client(FakeModel([text('Hai! Apa kursus anda?')]))
    evts = events(post(client, run_input('hai')))
    assert steps(evts) == []
    assert any(e['type'] == 'RUN_FINISHED' for e in evts)


def test_step_events_carry_no_arguments_or_results():
    model = FakeModel([
        tools(call('search_laptops', category='Engineering', budget_rm=3000)),
        text('Ini pilihan.'),
    ])
    client, _ = make_client(model)
    evts = events(post(client, run_input('Kejuruteraan, RM3000')))
    step_evts = [e for e in evts if e['type'].startswith('STEP_')]
    assert step_evts
    for e in step_evts:
        assert set(e) <= {'type', 'stepName', 'timestamp', 'rawEvent'}


# ---------------------------------------------------------------- ask_for ----
import json  # noqa: E402

from advisor.prompts import tool_definitions  # noqa: E402
from conftest import catalog_data, of  # noqa: E402


def ask_for_calls(evts):
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']) for e in of(evts, 'TOOL_CALL_ARGS') if names.get(e['toolCallId']) == 'ask_for']


def test_ask_for_is_sent_to_the_site_as_a_tool_call():
    model = FakeModel([tools(call('ask_for', need='budget')), text('Berapa bajet anda?')])
    client, _ = make_client(model)
    evts = events(post(client, run_input('Saya pelajar Senibina.')))
    assert ask_for_calls(evts) == [{'need': 'budget'}]
    assert ''.join(e['delta'] for e in of(evts, 'TEXT_MESSAGE_CONTENT')) == 'Berapa bajet anda?'


def test_ask_for_with_a_bad_need_sends_nothing():
    model = FakeModel([tools(call('ask_for', need='phone')), text('Apa kursus anda?')])
    client, _ = make_client(model)
    evts = events(post(client, run_input('hai')))
    assert ask_for_calls(evts) == []
    assert not [e for e in of(evts, 'TOOL_CALL_START') if e['toolCallName'] == 'ask_for']
    tool_msgs = [m for m in model.received[1] if m['role'] == 'tool']
    assert tool_msgs and 'error' in json.loads(tool_msgs[-1]['content'])


def test_ask_for_is_offered_to_the_model():
    defs = {t['function']['name']: t['function'] for t in tool_definitions(catalog_data())}
    assert 'ask_for' in defs
    assert defs['ask_for']['parameters']['properties']['need']['enum'] == ['course', 'budget', 'both']
