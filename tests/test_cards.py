"""What a laptop card carries for the site (UI/UX spec, Phase 4): a clean
display name when spec extraction found one, and per-requirement checks for
the card's check chips."""
from conftest import FakeModel, call, events, make_client, run_input, shown_listings, text, tools


def show(category, budget, ids):
    model = FakeModel([
        tools(call('search_laptops', category=category, budget_rm=budget)),
        tools(call('show_laptops', ids=ids)),
        text('ok'),
    ])
    client, _ = make_client(model)
    r = client.post('/agent', json=run_input(f'{category} RM{budget}'),
                    headers={'X-Forwarded-For': '203.0.113.5', 'Accept': 'text/event-stream'})
    return {c['id']: c for c in shown_listings(events(r))}


def test_display_name_passes_through_and_is_null_when_unknown():
    cards = show('CS', 4000, ['thinkpad-e14', 'win-16-512-igpu'])
    assert cards['thinkpad-e14']['displayName'] == 'Lenovo ThinkPad E14 Gen 5'
    assert cards['thinkpad-e14']['name'].startswith('Lenovo ThinkPad E14 Gen 5 i5')  # full title kept
    assert cards['win-16-512-igpu']['displayName'] is None


def test_checks_report_each_requirement_for_the_searched_category():
    c = show('Engineering', 4000, ['win-16-512-rtx'])['win-16-512-rtx']['checks']
    assert c == {'category': 'Engineering', 'minRamGb': 16, 'ramOk': True, 'minStorageGb': 512,
                 'storageOk': True, 'needsDiscreteGpu': True, 'gpuOk': True,
                 'minCpu': 'capable', 'cpuLevel': 'performance', 'cpuOk': True, 'osOk': True,
                 'withinBudget': True}


def test_checks_mark_the_over_budget_fallback():
    # Nothing fits RM1500 for Engineering, so the cheapest laptop meeting the
    # minimum is offered, marked over budget; the spec checks still pass.
    c = show('Engineering', 1500, ['win-16-512-rtx'])['win-16-512-rtx']['checks']
    assert c['withinBudget'] is False
    assert c['ramOk'] and c['gpuOk'] and c['storageOk'] and c['osOk']
