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
