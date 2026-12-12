"""Peer summary (site docs/specs/peer-summary.md): before the budget question,
the chat says how many students in the same course, or else the category,
have shared a laptop. The numbers come from data, never from model text."""
import json

import pytest

from advisor import agent, peers, ranking
from advisor.prompts import tool_definitions
from conftest import PEERS, FakeModel, call, catalog_data, events, make_client, of, run_input, text, tools


def post(client, body, ip='203.0.113.9'):
    return client.post('/agent', json=body, headers={'X-Forwarded-For': ip, 'Accept': 'text/event-stream'})


def payloads(evts, name):
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']) for e in of(evts, 'TOOL_CALL_ARGS') if names.get(e['toolCallId']) == name]


def tool_results(model):
    """The tool messages the model received on its last call, in order."""
    return [json.loads(m['content']) for m in model.received[-1] if m['role'] == 'tool']


# ---------------------------------------------------------- course names ----
def test_course_name_variants_clean_to_the_same_key():
    keys = {peers.clean_course(c) for c in (
        'Science in Culinary Arts Management', 'Culinary Arts Management',
        'culinary  arts management.', 'Bachelor of Culinary Arts Management (Hons)',
        'Ijazah Sarjana Muda Culinary Arts Management dengan Kepujian')}
    assert keys == {'culinary arts management'}


def test_unrelated_courses_stay_apart():
    assert peers.clean_course('Hospitality Management') != peers.clean_course('Culinary Arts Management')
    assert peers.clean_course('Sarjana Muda Sains Komputer') == 'komputer'
    assert peers.clean_course('Bachelor of Computer Science (Hons)') == 'computer science'


def test_likely_matches_need_the_same_words_not_one_shared_word():
    data = catalog_data(PEERS)
    groups = peers.course_groups(data, 'Business-Humanities')
    assert peers.likely_matches('Culinary Arts', groups) == ['culinary arts management']
    assert peers.likely_matches('Science in Culinary Arts Management', groups) == ['culinary arts management']
    assert peers.likely_matches('Management', groups) == []
    assert peers.likely_matches('Nursing', groups) == []


def test_groups_count_students_and_label_with_the_shortest_common_name():
    data = catalog_data(PEERS)
    groups = {g['key']: g for g in peers.course_groups(data, 'Business-Humanities')}
    g = groups['culinary arts management']
    assert g['students'] == 2
    assert g['label'] == 'Culinary Arts Management'
    assert sorted(g['searchTerms']) == ['Culinary Arts Management', 'Science in Culinary Arts Management']


def test_one_review_gives_a_rating_not_an_average():
    data = catalog_data(PEERS)
    detail = peers.summary([r for r in data.reviews if r.laptop_brand == 'HP'])
    assert detail['students'] == 1
    assert detail['laptops'] == [{'model': 'HP Pavilion 14', 'students': 1, 'rating': 4, 'priceRm': 2800}]
    two = peers.summary([r for r in data.reviews if r.laptop_brand == 'Acer'])
    assert two['laptops'][0]['avgRating'] == 3.5 and 'rating' not in two['laptops'][0]
    assert [r['text'] for r in two['reviews']] == ['Lag bila buka banyak tab, tapi ok untuk nota.',
                                                   'Bateri tahan lama.']


# ------------------------------------------------------------- the tools ----
def test_course_requirements_carry_the_peer_groups_and_likely_match():
    model = FakeModel([
        tools(call('get_course_requirements', category='Business-Humanities',
                   course='Science in Culinary Arts Management')),
        text('Ok.'),
    ])
    client, _ = make_client(model, submissions=PEERS)
    events(post(client, run_input('Science in Culinary Arts Management')))
    out = tool_results(model)[0]['peers']
    assert out['likelyMatches'] == ['culinary arts management']
    assert out['sameCourse']['culinary arts management']['students'] == 2
    assert out['category']['students'] == 4
    assert {g['key'] for g in out['courseGroups']} == {
        'culinary arts management', 'hospitality management', 'accounting'}


def test_show_peers_for_the_same_course_counts_from_data():
    model = FakeModel([
        tools(call('show_peers', category='Business-Humanities', course_group='culinary arts management')),
        text('2 pelajar Culinary Arts dah kongsi.'),
    ])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Culinary Arts'))), 'show_peers')
    assert p == {'scope': 'course', 'category': 'Business-Humanities', 'label': 'Culinary Arts Management',
                 'students': 2,
                 'searchTerms': ['Culinary Arts Management', 'Science in Culinary Arts Management']}


def test_show_peers_without_a_course_group_uses_the_category():
    model = FakeModel([tools(call('show_peers', category='Business-Humanities')), text('Ok.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Culinary Arts'))), 'show_peers')
    assert p == {'scope': 'category', 'category': 'Business-Humanities', 'label': 'Business-Humanities',
                 'students': 4, 'searchTerms': []}


def test_show_peers_carries_the_students_course_when_no_group_matched():
    model = FakeModel([tools(call('show_peers', category='Business-Humanities',
                                  student_course='  Diploma\nCulinary   Arts\x00 di Politeknik Ungku Omar, Ipoh  ')),
                       text('Ok.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Culinary Arts'))), 'show_peers')
    assert p['scope'] == 'category' and p['students'] == 4
    # Whitespace and control characters collapse; cut to 40 characters.
    assert p['studentCourse'] == 'Diploma Culinary Arts di Politeknik Ungk'
    assert len(p['studentCourse']) <= 40


def test_show_peers_drops_the_students_course_when_a_group_matched():
    model = FakeModel([tools(call('show_peers', category='Business-Humanities',
                                  course_group='culinary arts management', student_course='Culinary Arts')),
                       text('Ok.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Culinary Arts'))), 'show_peers')
    assert p['scope'] == 'course' and 'studentCourse' not in p


def test_show_peers_drops_the_students_course_when_nobody_has_shared():
    model = FakeModel([tools(call('show_peers', category='Health-Medicine', student_course='Nursing')),
                       text('Ok.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Nursing'))), 'show_peers')
    assert p == {'scope': 'none', 'category': 'Health-Medicine'}


@pytest.mark.parametrize('bad', [None, 42, '', '   ', ['Nursing']])
def test_show_peers_ignores_a_blank_or_odd_students_course(bad):
    model = FakeModel([tools(call('show_peers', category='Business-Humanities', student_course=bad)), text('Ok.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Culinary Arts'))), 'show_peers')
    assert 'studentCourse' not in p


def test_show_peers_with_nobody_in_the_category_invites_instead():
    model = FakeModel([tools(call('show_peers', category='Health-Medicine')), text('Belum ada.')])
    client, _ = make_client(model, submissions=PEERS)
    [p] = payloads(events(post(client, run_input('Nursing'))), 'show_peers')
    assert p == {'scope': 'none', 'category': 'Health-Medicine'}


def test_show_peers_rejects_a_course_group_that_is_not_in_the_data():
    model = FakeModel([
        tools(call('show_peers', category='Business-Humanities', course_group='nursing')),
        text('Ok.'),
    ])
    client, _ = make_client(model, submissions=PEERS)
    evts = events(post(client, run_input('Nursing')))
    assert payloads(evts, 'show_peers') == []
    assert 'error' in tool_results(model)[0]


# ----------------------------------------------------------------- cards ----
def test_card_badges_follow_the_peer_group():
    data = catalog_data(PEERS)
    state = agent.RunState(data=data)
    agent.frontend_show_peers(state, {'category': 'Business-Humanities', 'course_group': 'culinary arts management'})
    state.last_search = {'category': 'Business-Humanities', 'budgetRm': 3500}
    req = data.requirements['Business-Humanities']

    def card(lid):
        x = data.listings[lid]
        return agent._card(state, x, ranking.score_all([x], req, data.reviews, None)[0])

    assert card('win-8-256')['peers'] == {'scope': 'course', 'label': 'Culinary Arts Management', 'students': 2}
    # No Culinary Arts student uses it, so the badge counts the category.
    assert card('win-16-512-igpu')['peers'] == {'scope': 'category', 'label': 'Business-Humanities', 'students': 1}
    # Reviewed only by a CS student: no badge in Business-Humanities.
    assert card('thinkpad-e14')['peers'] is None


def test_badges_count_the_category_when_no_course_group_was_shown():
    data = catalog_data(PEERS)
    state = agent.RunState(data=data, last_search={'category': 'Business-Humanities', 'budgetRm': 3000})
    x = data.listings['win-8-256']
    scored = ranking.score_all([x], data.requirements['Business-Humanities'], data.reviews, None)[0]
    assert agent._card(state, x, scored)['peers'] == {'scope': 'category', 'label': 'Business-Humanities',
                                                      'students': 2}


def test_review_score_grows_with_the_number_of_reviews_up_to_three():
    data = catalog_data(PEERS)
    acer = data.listings['win-8-256']
    req = data.requirements['Business-Humanities']

    def reviews_part(ratings):
        rs = [ranking.Review('Acer', 'Aspire 3', 'Business-Humanities', r, '', 'UiTM') for r in ratings]
        return ranking.score_all([acer], req, rs, None)[0].parts['reviews']

    assert reviews_part([4, 4, 4]) > reviews_part([5])
    assert reviews_part([4, 4, 4, 4]) == reviews_part([4, 4, 4])
    assert reviews_part([5, 5, 5]) == ranking.WEIGHTS['reviews']


def test_the_model_can_pass_the_course_and_pick_a_peer_group():
    defs = {d['function']['name']: d['function'] for d in tool_definitions(catalog_data())}
    assert 'course' in defs['get_course_requirements']['parameters']['properties']
    peers_def = defs['show_peers']['parameters']
    assert peers_def['required'] == ['category'] and 'course_group' in peers_def['properties']


def test_course_and_budget_with_the_peer_step_has_room_to_show_cards():
    """Course and budget in one message: requirements, peers, search, cards and
    the reply take five model calls; one extra step must still end in cards."""
    model = FakeModel([
        tools(call('get_course_requirements', category='Business-Humanities', course='Culinary Arts')),
        tools(call('show_peers', category='Business-Humanities', course_group='culinary arts management')),
        tools(call('get_course_requirements', category='Business-Humanities')),
        tools(call('search_laptops', category='Business-Humanities', budget_rm=3000)),
        tools(call('show_laptops', ids=['win-16-512-igpu'])),
        text('Ini pilihan.'),
    ])
    client, _ = make_client(model, submissions=PEERS)
    evts = events(post(client, run_input('Culinary Arts, bajet RM 3,000')))
    assert payloads(evts, 'show_laptops'), 'no cards: the run ran out of model rounds'
    assert 'Ini pilihan.' in ''.join(e['delta'] for e in of(evts, 'TEXT_MESSAGE_CONTENT'))


def test_show_peers_returns_the_summary_of_the_group_it_shows():
    """The model may judge a group the same course even when code didn't flag
    it as likely (a Malay name, say); it must still get that group's details
    rather than a bare count."""
    data = catalog_data(PEERS)
    state = agent.RunState(data=data)
    _, result = agent.frontend_show_peers(state, {'category': 'Business-Humanities',
                                                  'course_group': 'hospitality management'})
    assert result['peers']['students'] == 1
    assert result['peers']['laptops'] == [{'model': 'HP Pavilion 14', 'students': 1, 'rating': 4, 'priceRm': 2800}]
    _, result = agent.frontend_show_peers(state, {'category': 'Business-Humanities'})
    assert result['peers']['students'] == 4
    _, result = agent.frontend_show_peers(state, {'category': 'Health-Medicine'})
    assert result['peers']['students'] == 0
