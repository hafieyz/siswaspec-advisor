"""POST /event: cookieless counts for the redesign (UI/UX spec, Phase 2,
"Measurement").

The site sends {"name": "<event>"} with navigator.sendBeacon (text/plain, no
preflight). The only thing kept is a daily count per allowlisted event name:
no IP, user agent, session or user id, and never the request body beyond the
name.
"""
import json

from advisor.limits import MemoryLimits

from conftest import FakeModel, make_client

SITE = 'https://siswaspecs.com'


def beacon(client, body, origin=SITE, ip='203.0.113.7', content_type='text/plain;charset=UTF-8'):
    headers = {'Content-Type': content_type, 'X-Forwarded-For': ip}
    if origin is not None:
        headers['Origin'] = origin
    data = body if isinstance(body, (str, bytes)) else json.dumps(body)
    return client.post('/event', content=data, headers=headers)


def event_counts(limits):
    return {key: n for (_, name, key), n in limits.counters.items() if name == 'event'}


def test_allowlisted_events_are_counted_per_day():
    client, limits = make_client(FakeModel([]))
    for name in ('hero_prompt', 'hero_prompt', 'card_shopee_click', 'quickmatch_completed'):
        assert beacon(client, {'name': name}).status_code == 204
    assert event_counts(limits) == {'hero_prompt': 2, 'card_shopee_click': 1, 'quickmatch_completed': 1}


def test_json_content_type_also_accepted():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'hero_prompt'}, content_type='application/json').status_code == 204
    assert event_counts(limits) == {'hero_prompt': 1}


def test_unknown_or_malformed_events_are_rejected_and_not_stored():
    client, limits = make_client(FakeModel([]))
    for body in ({'name': 'chat_started'},          # counted server-side by /agent, not by the browser
                 {'name': 'drop table'}, {'name': ''}, {'name': 5}, {}, [], 'not json',
                 {'name': 'hero_prompt' + 'x' * 20}):
        assert beacon(client, body).status_code == 400
    assert event_counts(limits) == {}


def test_oversized_body_is_rejected():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, json.dumps({'name': 'hero_prompt', 'pad': 'x' * 5000})).status_code == 413
    assert event_counts(limits) == {}


def test_only_the_site_origin_may_count():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'hero_prompt'}, origin='https://evil.example').status_code == 403
    assert beacon(client, {'name': 'hero_prompt'}, origin=None).status_code == 403
    assert event_counts(limits) == {}


def test_per_ip_rate_limit_drops_floods_quietly():
    client, limits = make_client(FakeModel([]), events_per_ip_per_window=3)
    codes = [beacon(client, {'name': 'hero_prompt'}).status_code for _ in range(6)]
    # The beacon never reads the response; floods are accepted and dropped.
    assert codes == [204] * 6
    assert event_counts(limits) == {'hero_prompt': 3}
    # Another visitor is unaffected.
    beacon(client, {'name': 'hero_prompt'}, ip='198.51.100.9')
    assert event_counts(limits) == {'hero_prompt': 4}


def test_nothing_identifying_is_stored():
    limits = MemoryLimits()
    client, _ = make_client(FakeModel([]), limits=limits)
    beacon(client, {'name': 'hero_prompt', 'email': 'ali@example.com', 'ic': '990101-14-5555'})
    stored = json.dumps([list(limits.counters), list(limits.messages)])
    assert 'ali@example.com' not in stored and '990101' not in stored and '203.0.113.7' not in stored
    assert event_counts(limits) == {'hero_prompt': 1}


def test_a_failing_counter_store_never_errors_the_beacon():
    class Broken(MemoryLimits):
        def count(self, name, key=''):
            raise RuntimeError('db down')

    client, _ = make_client(FakeModel([]), limits=Broken())
    assert beacon(client, {'name': 'hero_prompt'}).status_code == 204


# ------------------------------------------- phone/desktop split (mobile round) ---
def test_events_carry_a_phone_or_desktop_suffix():
    client, limits = make_client(FakeModel([]))
    beacon(client, {'name': 'hero_prompt', 'phone': True})
    beacon(client, {'name': 'hero_prompt', 'phone': False})
    beacon(client, {'name': 'card_shopee_click', 'phone': True})
    assert event_counts(limits) == {'hero_prompt@phone': 1, 'hero_prompt@desktop': 1, 'card_shopee_click@phone': 1}


def test_events_without_a_phone_flag_are_counted_unsplit():
    # Old cached copies of the site send no flag; anything but a real boolean
    # is treated the same way, so a client can't put other text into the key.
    client, limits = make_client(FakeModel([]))
    for body in ({'name': 'hero_prompt'}, {'name': 'hero_prompt', 'phone': 'yes'},
                 {'name': 'hero_prompt', 'phone': 1}, {'name': 'hero_prompt', 'phone': None}):
        assert beacon(client, body).status_code == 204
    assert event_counts(limits) == {'hero_prompt': 4}


def test_listing_shopee_click_is_allowlisted():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'listing_shopee_click', 'phone': True}).status_code == 204
    assert event_counts(limits) == {'listing_shopee_click@phone': 1}


def test_client_cannot_choose_the_suffix():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'hero_prompt@phone'}).status_code == 400
    assert beacon(client, {'name': 'hero_prompt', 'device': 'x'}).status_code == 204
    assert event_counts(limits) == {'hero_prompt': 1}


# ------------------------------------------ where asks come from (Dashboard AI) ---
def test_ask_source_events_are_counted():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'ask_from_nav', 'phone': True}).status_code == 204
    assert beacon(client, {'name': 'ask_from_quickmatch', 'phone': False}).status_code == 204
    assert event_counts(limits) == {'ask_from_nav@phone': 1, 'ask_from_quickmatch@desktop': 1}


# ------------------------------------------------------- motion round ----
def test_followup_chip_click_is_counted():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'followup_chip_click', 'phone': True}).status_code == 204
    assert event_counts(limits) == {'followup_chip_click@phone': 1}


def test_lazada_clicks_are_counted_per_device():
    client, limits = make_client(FakeModel([]))
    for name in ('card_lazada_click', 'listing_lazada_click', 'quickmatch_lazada_click'):
        assert beacon(client, {'name': name, 'phone': True}).status_code == 204
        assert beacon(client, {'name': name, 'phone': False}, ip='203.0.113.8').status_code == 204
    assert event_counts(limits) == {f'{n}@{d}': 1 for n in ('card_lazada_click', 'listing_lazada_click', 'quickmatch_lazada_click')
                                    for d in ('phone', 'desktop')}


def test_hero_view_is_counted():
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'hero_view', 'phone': True}).status_code == 204
    assert beacon(client, {'name': 'hero_view', 'phone': False}).status_code == 204
    assert event_counts(limits) == {'hero_view@phone': 1, 'hero_view@desktop': 1}


def test_hero_views_never_crowd_out_other_events():
    # Page views are the most frequent event; many students behind one campus
    # IP must not use up the limit that hero_prompt and the clicks rely on.
    client, limits = make_client(FakeModel([]), events_per_ip_per_window=3)
    for _ in range(6):
        beacon(client, {'name': 'hero_view'})
    beacon(client, {'name': 'hero_prompt'})
    assert event_counts(limits) == {'hero_view': 3, 'hero_prompt': 1}


# ------------------------------------------------- Review invite and strip ---
def test_review_invite_and_strip_clicks_are_counted():
    # Hero: the Review invite opens Kongsi; a Review strip card opens that
    # laptop's Reviews (owner, 2026-12-06).
    client, limits = make_client(FakeModel([]))
    assert beacon(client, {'name': 'hero_review_click', 'phone': True}).status_code == 204
    assert beacon(client, {'name': 'hero_review_card_click', 'phone': False}).status_code == 204
    assert event_counts(limits) == {'hero_review_click@phone': 1, 'hero_review_card_click@desktop': 1}


# ---------------------------------------------------------- WhatsApp share ---
def test_whatsapp_share_and_listing_compare_taps_are_counted():
    # WhatsApp share (owner, 2026-12-06): the WhatsApp button on Teroka
    # Listing cards and on Answer cards, and the Bandingkan toggle on Teroka
    # Listing cards.
    client, limits = make_client(FakeModel([]))
    for name, phone in (('listing_whatsapp_share', True), ('answer_card_whatsapp_share', True),
                        ('listing_compare_add', False)):
        assert beacon(client, {'name': name, 'phone': phone}).status_code == 204
    assert event_counts(limits) == {'listing_whatsapp_share@phone': 1,
                                    'answer_card_whatsapp_share@phone': 1,
                                    'listing_compare_add@desktop': 1}



def test_shares_to_a_friend_or_a_seller_are_counted():
    # Share sheet (owner, 2026-12-26): who a match or laptop was shared with,
    # and how often a shared Quick Match link was opened. Totals only.
    client, limits = make_client(FakeModel([]))
    names = [f'{place}_share_{to}' for place in ('quickmatch', 'listing', 'answer_card') for to in ('friend', 'seller')]
    names += ['quickmatch_open_friend', 'quickmatch_open_seller']
    for name in names:
        assert beacon(client, {'name': name, 'phone': True}).status_code == 204
    assert event_counts(limits) == {f'{name}@phone': 1 for name in names}
    assert beacon(client, {'name': 'quickmatch_share'}).status_code == 400


def shop_clicks(limits):
    return {key: n for (_, name, key), n in limits.counters.items() if name == 'shop_click'}


def test_click_with_laptop_counts_twice():
    client, limits = make_client(FakeModel([]))
    beacon(client, {'name': 'listing_lazada_click', 'laptop': 'lz-15002900664'})
    assert event_counts(limits) == {'listing_lazada_click': 1}
    assert shop_clicks(limits) == {'browse:lazada:lz-15002900664': 1}


def test_place_mapping():
    client, limits = make_client(FakeModel([]))
    beacon(client, {'name': 'card_shopee_click', 'laptop': 'a1'})
    beacon(client, {'name': 'quickmatch_lazada_click', 'laptop': 'b2'})
    beacon(client, {'name': 'pick_shopee_click', 'laptop': 'c3'})
    assert shop_clicks(limits) == {'tanya:shopee:a1': 1, 'quickmatch:lazada:b2': 1, 'picks:shopee:c3': 1}


def test_bad_laptop_ignored():
    for bad in ('../x', 'a' * 61, 7, None, ''):
        client, limits = make_client(FakeModel([]))
        assert beacon(client, {'name': 'listing_shopee_click', 'laptop': bad}).status_code == 204
        assert event_counts(limits) == {'listing_shopee_click': 1}
        assert shop_clicks(limits) == {}


def test_laptop_ignored_on_non_click_events():
    client, limits = make_client(FakeModel([]))
    beacon(client, {'name': 'hero_prompt', 'laptop': 'a1'})
    assert event_counts(limits) == {'hero_prompt': 1}
    assert shop_clicks(limits) == {}


def test_rate_limited_beacon_writes_neither():
    client, limits = make_client(FakeModel([]), events_per_ip_per_window=1)
    beacon(client, {'name': 'card_shopee_click', 'laptop': 'a1'})
    beacon(client, {'name': 'card_shopee_click', 'laptop': 'a1'})
    assert event_counts(limits) == {'card_shopee_click': 1}
    assert shop_clicks(limits) == {'tanya:shopee:a1': 1}


def test_shopee_laptop_id_with_colon_is_counted():
    client, limits = make_client(FakeModel([]))
    beacon(client, {'name': 'listing_shopee_click', 'laptop': 'm-489275431:53409222150'})
    assert shop_clicks(limits) == {'browse:shopee:m-489275431:53409222150': 1}


def test_rejection_diagnostics_are_bounded_and_do_not_log_headers(caplog):
    from advisor.app import rejected_origin_group
    assert rejected_origin_group('https://www.siswaspecs.com') == 'production'
    assert rejected_origin_group('http://localhost:8765') == 'local'
    assert rejected_origin_group('null') == 'missing'
    assert rejected_origin_group('https://other.example') == 'other'
    origin = 'https://deploy-preview-987--siswaspec.netlify.app'
    client, limits = make_client(FakeModel([]))
    with caplog.at_level('INFO', logger='advisor'):
        for _ in range(3):
            assert beacon(client, {'name': 'hero_prompt'}, origin=origin).status_code == 403
    logs = [r.getMessage() for r in caplog.records if r.name == 'advisor']
    assert logs == ["Rejected event origins since startup: {'preview': 1}"]
    assert event_counts(limits) == {}


# ------------------------------------------------- Kongsi spec suggestions ---
def test_kongsi_spec_suggestion_picks_are_counted_by_source():
    # Kongsi laptop step Phase 2 (site docs/specs/kongsi-laptop-step.md, Q12):
    # a suggestion picked under the Model box, from the MacBook table or the
    # shop list.
    client, limits = make_client(FakeModel([]))
    for name, phone in (('share_spec_suggest_mac', True), ('share_spec_suggest_shop', False),
                        ('share_spec_suggest_shop', False)):
        assert beacon(client, {'name': name, 'phone': phone}).status_code == 204
    assert event_counts(limits) == {'share_spec_suggest_mac@phone': 1,
                                    'share_spec_suggest_shop@desktop': 2}
    # The untagged name is not an event.
    assert beacon(client, {'name': 'share_spec_suggest'}).status_code == 400
