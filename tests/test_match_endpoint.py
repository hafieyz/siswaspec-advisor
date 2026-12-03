"""GET /match: Quick Match from laptops on sale, with no model call (UI/UX
spec, Phase 3a). It must give the same answer as the AI's search_laptops for
the same course, budget and priority, so the two never disagree."""
import json

from conftest import SITE, FakeModel, call, events, make_client, run_input, shown_listings, text, tools


def get(client, ip='203.0.113.7', **params):
    return client.get('/match', params=params, headers={'X-Forwarded-For': ip, 'Origin': SITE})


def ai_ids(category, budget, preference=None):
    args = {'category': category, 'budget_rm': budget}
    if preference:
        args['preference'] = preference
    model = FakeModel([tools(call('search_laptops', **args)), text('ok')])
    client, _ = make_client(model)
    client.post('/agent', json=run_input('x'), headers={'Accept': 'text/event-stream'})
    sent = model.received[1]
    result = json.loads(next(m['content'] for m in sent if m['role'] == 'tool'))
    return [r['id'] for r in result['results']]


def test_returns_ranked_cards_within_budget_with_checks():
    client, _ = make_client(FakeModel([]))
    r = get(client, category='CS', budget='4000', priority='balanced')
    assert r.status_code == 200
    body = r.json()
    assert body['nothingFits'] is False and body['cheapestMeetingMinimum'] is None
    cards = body['listings']
    assert 1 <= len(cards) <= 3
    for c in cards:
        assert c['priceRm'] <= 4000 and c['overBudget'] is False
        assert c['checks']['category'] == 'CS' and c['checks']['withinBudget'] is True
        assert c['url'].startswith('https://shopee.com.my/') and c['score'] is not None
    assert 'commRate' not in json.dumps(body)


def test_matches_the_ai_search_for_the_same_inputs():
    client, _ = make_client(FakeModel([]))
    for cat, budget, pref in [('CS', 4000, None), ('Engineering', 7000, 'performance'),
                              ('Art-Design', 6000, 'light'), ('Business-Humanities', 2000, None)]:
        body = get(client, category=cat, budget=str(budget), priority=pref or '').json()
        assert [c['id'] for c in body['listings']] == ai_ids(cat, budget, pref), cat


def test_nothing_fits_offers_the_cheapest_laptop_meeting_the_minimum_marked_over_budget():
    client, _ = make_client(FakeModel([]))
    body = get(client, category='Engineering', budget='1500').json()
    assert body['nothingFits'] is True and body['listings'] == []
    c = body['cheapestMeetingMinimum']
    assert c['id'] == 'win-16-512-rtx' and c['overBudget'] is True and c['checks']['withinBudget'] is False


def test_never_calls_the_model_or_uses_chat_quota():
    model = FakeModel([])
    client, limits = make_client(model, messages_per_ip_per_day=1)
    for _ in range(3):
        assert get(client, category='CS', budget='4000').status_code == 200
    assert model.received == [] and sum(limits.spend.values()) == 0
    # The student's one chat message for the day is still there.
    r = client.post('/agent', json=run_input('CS RM4000'), headers={'X-Forwarded-For': '203.0.113.7'})
    assert not any(e.get('code') == 'limited' for e in events(r))


def test_bad_inputs_are_rejected():
    client, _ = make_client(FakeModel([]))
    for params in ({'category': 'Nope', 'budget': '4000'}, {'category': 'CS', 'budget': 'abc'},
                   {'category': 'CS', 'budget': '100'}, {'category': 'CS', 'budget': '99999'},
                   {'category': 'CS', 'budget': 'nan'}, {'category': 'CS', 'budget': 'inf'},
                   {'category': 'CS', 'budget': '4000', 'priority': 'gaming'}, {}):
        assert get(client, **params).status_code == 400, params


def test_unavailable_when_the_catalog_is_not_loaded():
    client, _ = make_client(FakeModel([]), ready=False)
    assert get(client, category='CS', budget='4000').status_code == 503


def test_per_ip_rate_limit():
    client, _ = make_client(FakeModel([]), matches_per_ip_per_window=2)
    codes = [get(client, category='CS', budget='4000').status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert get(client, ip='198.51.100.9', category='CS', budget='4000').status_code == 200


def test_cacheable_and_cors_allowed_for_the_site():
    client, _ = make_client(FakeModel([]))
    r = get(client, category='CS', budget='4000')
    assert 'max-age=300' in r.headers['cache-control']
    assert r.headers['access-control-allow-origin'] == SITE


def test_quickmatch_shopee_click_is_a_countable_event():
    client, limits = make_client(FakeModel([]))
    r = client.post('/event', content=json.dumps({'name': 'quickmatch_shopee_click'}),
                    headers={'Content-Type': 'text/plain', 'Origin': SITE})
    assert r.status_code == 204
    assert {k: n for (_, name, k), n in limits.counters.items() if name == 'event'} == {'quickmatch_shopee_click': 1}
