"""One advisor run: AG-UI input in, AG-UI events out.

Trust boundaries:
  - The client sends the whole conversation every run (AG-UI is stateless), so
    history is untrusted. Only user text and assistant text are kept; system,
    developer and tool messages and client-supplied tool calls are dropped, so
    a client can't forge tool results or override the system prompt.
  - Listing ids the model passes to show_laptops must come from search_laptops
    results in THIS run. Anything else is dropped, which is what stops a
    model (or an injected title) from showing an over-budget or invented laptop.
  - Cards are built here from catalog data, not from model text. The only model
    text on a card is the one-line reason, which the site renders as plain text.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from ag_ui.core import (
    RunAgentInput, RunErrorEvent, RunFinishedEvent, RunStartedEvent,
    TextMessageContentEvent, TextMessageEndEvent, TextMessageStartEvent,
    StepFinishedEvent, StepStartedEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallStartEvent,
)

from . import compare, hardware, peers, ranking
from .catalog import CatalogData, Listing
from .llm import ChatModel, Interrupted, ModelUnavailable, TextDelta, ToolCalls, Usage, parse_args
from .language import REPLY_NOTE, page_language, student_language
from .prompts import CAMPUSES, PREFERENCES, system_prompt, tool_definitions

log = logging.getLogger('advisor.agent')

SHOPEE_IMAGE_HOST = 'https://down-my.img.susercontent.com/file/'
FRONTEND_TOOLS = {'show_laptops', 'show_comparison', 'add_to_compare', 'ask_for', 'show_peers'}
MAX_REASON_CHARS = 200
MAX_ASSISTANT_CHARS = 2000
MIN_BUDGET, MAX_BUDGET = 300, 50000


class RunRejected(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(content) -> str:
    """AG-UI content may be a string or a list of parts; keep text parts only."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            t = getattr(part, 'text', None) if not isinstance(part, dict) else part.get('text')
            if isinstance(t, str):
                out.append(t)
        return ''.join(out)
    return ''


def sanitize_history(input_data: RunAgentInput, window: int, max_user_chars: int) -> list[dict]:
    """Untrusted AG-UI messages -> a clean OpenAI message list ending in a user turn.

    Raises RunRejected when the latest user message is missing, empty or too long.
    """
    kept: list[dict] = []
    for m in input_data.messages or []:
        role = getattr(m, 'role', None)
        if role == 'user':
            kept.append({'role': 'user', 'content': _text(m.content)})
        elif role == 'assistant':
            text = _text(getattr(m, 'content', None) or '')
            if text.strip():
                kept.append({'role': 'assistant', 'content': text[:MAX_ASSISTANT_CHARS]})
    if not kept or kept[-1]['role'] != 'user':
        raise RunRejected('bad_request', 'The last message must be from the user.')
    last = kept[-1]['content'].strip()
    if not last:
        raise RunRejected('bad_request', 'The message is empty.')
    if len(last) > max_user_chars:
        raise RunRejected('too_long', f'Message is longer than {max_user_chars} characters.')
    kept = kept[-window:]
    while kept and kept[0]['role'] != 'user':
        kept.pop(0)
    # Older user turns can't be longer than the live limit either.
    return [{**m, 'content': m['content'][:max_user_chars]} if m['role'] == 'user' else m for m in kept]


@dataclass
class RunState:
    data: CatalogData
    # id -> {'over_budget': bool, 'scored': Scored} from search_laptops in this run
    allowed: dict[str, dict] = field(default_factory=dict)
    last_search: Optional[dict] = None
    last_found: list[str] = field(default_factory=list)  # ids the last search offered
    # id -> {'listing', 'over_budget', 'meets', 'substitute_for'} from
    # find_laptops in this run, and the course and budget it was asked with.
    comparable: dict[str, dict] = field(default_factory=dict)
    compare_for: dict = field(default_factory=dict)
    last_compared: list[str] = field(default_factory=list)  # ids the last find_laptops gave
    shown: list[str] = field(default_factory=list)
    categories_asked: set[str] = field(default_factory=set)
    # The peer group show_peers showed: {'category', 'key', 'label'}; card
    # badges follow it (peer-summary spec, rule 19).
    peer_group: Optional[dict] = None
    cost_usd: float = 0.0
    failover: bool = False


def _specs(x: Listing) -> dict:
    return {'ramGb': x.ram_gb, 'storageGb': x.storage_gb, 'cpu': x.cpu, 'gpu': x.gpu,
            'os': x.os, 'multiVariant': x.multi_variant}


def _review_snippets(reviews, limit=2) -> list[dict]:
    return [{'university': r.university, 'courseCategory': r.course_category, 'rating': r.rating,
             'text': r.review_text[:200]} for r in reviews[:limit]]


def _checks(state: RunState, x: Listing, over_budget: bool) -> Optional[dict]:
    """How the listing meets the category last searched, for the site's check
    chips. The same rules ranking.passes_specs enforces, reported per part."""
    cat = (state.last_search or {}).get('category')
    req = state.data.requirements.get(cat) if cat else None
    if not req:
        return None
    return {
        'category': req.category,
        'minRamGb': req.min_ram_gb, 'ramOk': bool(x.ram_gb and x.ram_gb >= req.min_ram_gb),
        'minStorageGb': req.min_storage_gb,
        'storageOk': bool(x.storage_gb and x.storage_gb >= req.min_storage_gb),
        'needsDiscreteGpu': req.needs_discrete_gpu, 'gpuOk': ranking.meets_gpu(x, req),
        'minCpu': hardware.CPU_LEVEL_NAMES[ranking.cpu_floor(req.category)],
        # The level ranking used: a no-name laptop's claimed CPU is capped.
        'cpuLevel': _level_name(ranking.effective_cpu_level(x), hardware.CPU_LEVEL_NAMES),
        'cpuOk': ranking.meets_cpu(x, req),
        'osOk': bool(x.os and x.os in req.supported_os),
        'withinBudget': not over_budget,
    }


def _level_name(level, names) -> Optional[str]:
    return names[level] if level is not None else None


def _card(state: RunState, x: Listing, scored=None, reason: str = '', over_budget: bool = False) -> dict:
    base = state.data.image_base if state.data.image_base.startswith(SHOPEE_IMAGE_HOST) else SHOPEE_IMAGE_HOST
    return {
        'id': x.id, 'name': x.name, 'displayName': x.display_name, 'priceRm': x.price_rm, 'url': x.url,
        # The price is the cheapest variant's: the site shows "Dari RM X".
        'priceFrom': x.multi_variant, 'priceCheckedAt': x.price_checked_at,
        'shop': x.shop,
        'imageUrl': x.image_url if x.shop == 'lazada' else (base + x.image_hash if x.image_hash else None),
        'ratingStar': x.rating_star, 'sold': x.sold, 'shopName': x.shop_name,
        'specs': _specs(x),
        'score': scored.score if scored else None,
        'scoreParts': scored.parts if scored else None,
        'reviews': _review_snippets(scored.reviews) if scored else [],
        'reason': reason[:MAX_REASON_CHARS],
        'overBudget': over_budget,
        'checks': _checks(state, x, over_budget),
        'peers': _peer_badge(state, scored),
    }


def _peer_badge(state: RunState, scored) -> Optional[dict]:
    cat = (state.last_search or {}).get('category')
    if not scored or not cat:
        return None
    g = state.peer_group if state.peer_group and state.peer_group['category'] == cat else {}
    return peers.badge(scored.reviews, cat, g.get('key'), g.get('label'))


def shown_ids(forwarded_props, data: CatalogData) -> list[str]:
    """forwardedProps.shownIds: the cards the student is looking at, so "compare
    these" means those. Only ids in our own list pass, so no text gets in."""
    ids = forwarded_props.get('shownIds') if isinstance(forwarded_props, dict) else None
    if not isinstance(ids, list):
        return []
    known = [i for i in ids[:10] if isinstance(i, str) and i in data.listings and data.listings[i].usable]
    return list(dict.fromkeys(known))[:compare.MAX_LAPTOPS]


# ----------------------------------------------------------------- tools ----
def tool_get_course_requirements(state: RunState, args: dict) -> dict:
    cat = args.get('category')
    req = state.data.requirements.get(cat)
    if not req:
        return {'error': 'unknown category', 'categories': sorted(state.data.requirements)}
    state.categories_asked.add(cat)
    return {
        'category': req.category, 'minRamGb': req.min_ram_gb,
        'needsDiscreteGpu': req.needs_discrete_gpu, 'minStorageGb': req.min_storage_gb,
        'description': req.description, 'typicalSoftware': list(req.typical_software),
        'supportedOs': list(req.supported_os),
        'appleSiliconCountsAsGpu': req.needs_discrete_gpu and 'macos' in req.supported_os,
        # Enforced by search_laptops; reported so the reply can explain it.
        'minCpu': hardware.CPU_LEVEL_NAMES[ranking.cpu_floor(req.category)],
        'minGpuWhenRequired': (hardware.GPU_LEVEL_NAMES[ranking.GPU_FLOOR_WHEN_REQUIRED]
                               if req.needs_discrete_gpu else None),
        # Who in this course (or category) has shared a laptop; the reply
        # summarises it before the budget question (peer-summary spec).
        'peers': peers.for_course(state.data, cat, str(args.get('course') or '')[:160]),
    }


def tool_search_laptops(state: RunState, args: dict) -> dict:
    cat = args.get('category')
    if cat not in state.data.requirements:
        return {'error': 'unknown category', 'categories': sorted(state.data.requirements)}
    try:
        budget = float(args.get('budget_rm'))
    except (TypeError, ValueError):
        return {'error': 'budget_rm must be a number in RM; ask the student for their budget'}
    if not MIN_BUDGET <= budget <= MAX_BUDGET:
        return {'error': f'budget_rm must be between {MIN_BUDGET} and {MAX_BUDGET}; ask the student to confirm'}
    pref = args.get('preference') if args.get('preference') in PREFERENCES else None
    state.categories_asked.add(cat)

    res = ranking.search(state.data, cat, budget, pref)
    state.last_search = {'category': cat, 'budgetRm': budget}

    def row(s, over_budget=False):
        state.allowed[s.listing.id] = {'over_budget': over_budget, 'scored': s}
        x = s.listing
        return {'id': x.id, 'name': x.name, 'shop': x.shop, 'priceRm': x.price_rm, 'specs': _specs(x),
                'score': s.score, 'scoreParts': s.parts, 'overBudget': over_budget,
                'matchedStudentReviews': _review_snippets(s.reviews)}

    out = {'category': cat, 'budgetRm': budget, 'pricesAsOf': state.data.prices_as_of,
           'pricesAsOfByShop': state.data.prices_as_of_by_shop,
           'results': [row(s) for s in res.results], 'nothingFits': res.nothing_fits}
    state.last_found = [r['id'] for r in out['results']]
    if res.nothing_fits:
        out['cheapestMeetingMinimum'] = row(res.cheapest_meeting_specs, True) if res.cheapest_meeting_specs else None
        state.last_found = [out['cheapestMeetingMinimum']['id']] if out['cheapestMeetingMinimum'] else []
        out['note'] = 'Nothing meets the minimum within budget. Present cheapestMeetingMinimum as ABOVE budget.'
    return out


def frontend_show_laptops(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    ids = args.get('ids') if isinstance(args.get('ids'), list) else []
    reasons = args.get('reasons') if isinstance(args.get('reasons'), dict) else {}
    cards, dropped = [], []
    for lid in ids:
        if not isinstance(lid, str) or lid not in state.allowed or lid in (c['id'] for c in cards):
            dropped.append(str(lid)[:40])
            continue
        a = state.allowed[lid]
        reason = reasons.get(lid) if isinstance(reasons.get(lid), str) else ''
        cards.append(_card(state, a['scored'].listing, a['scored'], reason, a['over_budget']))
        if len(cards) == ranking.TOP_N:
            break
    if dropped:
        log.info('show_laptops dropped %d id(s) not returned by search in this run', len(dropped))
    if not cards:
        return None, {'error': 'none of these ids came from search_laptops in this turn; call search_laptops first',
                      'dropped': dropped}
    state.shown.extend(c['id'] for c in cards)
    payload = {'listings': cards, 'pricesAsOf': state.data.prices_as_of,
               'pricesAsOfByShop': state.data.prices_as_of_by_shop, **(state.last_search or {})}
    return payload, {'shown': [c['id'] for c in cards], 'dropped': dropped}


def tool_find_laptops(state: RunState, args: dict) -> dict:
    """The laptops a student names, or has on screen, looked up in the catalog
    (advisor/compare.py). What comes back is all show_comparison accepts."""
    names, ids = ([v.strip() for v in args.get(k) if isinstance(v, str) and v.strip()][:compare.MAX_LAPTOPS]
                  if isinstance(args.get(k), list) else [] for k in ('names', 'ids'))
    if not names and not ids:
        return {'error': 'give names (as the student said them) or ids (from the laptops on the screen)'}
    req = state.data.requirements.get(args.get('category')) if isinstance(args.get('category'), str) else None
    try:
        budget = float(args.get('budget_rm'))
        budget = budget if MIN_BUDGET <= budget <= MAX_BUDGET else None
    except (TypeError, ValueError):
        budget = None
    state.compare_for = {'category': req.category if req else None, 'budgetRm': budget}

    def row(x: Listing, substitute_for: Optional[str]) -> dict:
        over = budget is not None and x.price_rm > budget
        meets = ranking.passes_specs(x, req) if req else None
        state.comparable[x.id] = {'listing': x, 'over_budget': over, 'meets': meets, 'substitute_for': substitute_for}
        return {'id': x.id, 'name': x.display_name or x.name, 'shop': x.shop, 'priceRm': x.price_rm, 'specs': _specs(x),
                'levels': compare.levels(x), 'meetsCourseMinimum': meets, 'overBudget': over}

    out = []
    for f in compare.find(state.data, names, ids, req, budget):
        if f.listing:
            out.append({'askedFor': f.asked, 'found': True, 'otherVersions': f.others, **row(f.listing, None)})
        else:
            out.append({'askedFor': f.asked, 'found': False, 'listedButSpecsIncomplete': f.incomplete,
                        'substitute': row(f.substitute, f.asked[:compare.MAX_NAME_CHARS]) if f.substitute else None})
    if not out:
        return {'error': 'none of these ids are in the list; use the names instead'}
    found = [r if r['found'] else r['substitute'] for r in out]
    state.last_compared = list(dict.fromkeys(r['id'] for r in found if r))
    return {**state.compare_for, 'laptops': out}


def frontend_show_comparison(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    """The comparison card. Every number on it comes from the catalog; the
    model chooses the laptops (found in this run) and which one it picks."""
    ids = list(dict.fromkeys(i for i in args.get('ids') if isinstance(i, str) and i in state.comparable)) \
        if isinstance(args.get('ids'), list) else []
    ids = ids[:compare.MAX_LAPTOPS]
    if len(ids) < 2:
        return None, {'error': 'needs 2 or 3 different ids that find_laptops returned in this turn; call it first'}
    pick = args.get('pick') if args.get('pick') in ids else None
    result = {'shown': ids}
    if pick and not state.compare_for.get('category'):
        pick = None
        result['note'] = 'No pick is marked because the course is not known. Ask for the course, and say you can then pick one.'
    if pick:
        bad = lambda i: (not state.comparable[i]['meets'], state.comparable[i]['over_budget'])  # noqa: E731
        better = [i for i in ids if bad(i) == (False, False)]
        if better and pick not in better:
            return None, {'error': f'pick is below the course minimum or over budget; pick one of {better} instead'}
    state.shown.extend(ids)
    cards = []
    for i in ids:
        c = state.comparable[i]
        cards.append({**_card(state, c['listing'], over_budget=c['over_budget']),
                      'levels': compare.levels(c['listing']), 'substituteFor': c['substitute_for']})
    return ({'listings': cards, 'pick': pick, 'pricesAsOf': state.data.prices_as_of,
             'pricesAsOfByShop': state.data.prices_as_of_by_shop, **state.compare_for}, result)


MAX_TOWN_CHARS = 40


def frontend_show_shops(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    """Shops near a campus. The model only says which campus; the site holds the
    shops and works out the distances, so neither can be invented here. An
    empty payload asks the student to choose their campus."""
    campus = args.get('campus') if isinstance(args.get('campus'), str) else None
    if campus in CAMPUSES:
        return {'campus': campus}, {'shown': CAMPUSES[campus], 'note':
                'The website shows the nearest shops under your reply. You do not know their names, distance or number, so say none of these.'}
    town = ' '.join(args['town'].split())[:MAX_TOWN_CHARS].strip() if isinstance(args.get('town'), str) else ''
    if town:
        return {'town': town}, {'shown': 'a button to search this place on the Kedai Berdekatan page', 'note':
                'Say you can only look near the listed campuses here, and that they can search the place on that page.'}
    return {}, {'shown': 'a list to choose a campus from', 'note': 'Ask the student to choose their campus.'}


def frontend_add_to_compare(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    lid = args.get('id')
    x = state.data.listings.get(lid) if isinstance(lid, str) else None
    if not x or not x.usable:
        return None, {'error': 'unknown laptop id; call search_laptops to get valid ids'}
    a = state.allowed.get(lid)
    return ({'listing': _card(state, x, a['scored'] if a else None)}, {'added': lid})


def frontend_show_peers(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    """The strip above the reply: how many students in the course group (or
    the category) have shared a laptop. Counted here; the model only picks the
    group, and only a group that exists in the data."""
    cat = args.get('category')
    if cat not in state.data.requirements:
        return None, {'error': 'unknown category', 'categories': sorted(state.data.requirements)}
    key = args.get('course_group') if isinstance(args.get('course_group'), str) and args.get('course_group') else None
    payload = peers.strip(state.data, cat, key)
    if payload is None:
        return None, {'error': 'course_group must be a key from peers.courseGroups for this category; '
                               'omit it to show the category count'}
    state.peer_group = {'category': cat, 'key': key, 'label': payload.get('label')}
    if payload['scope'] == 'none':
        note = ('Nobody in this category has shared a laptop yet. The website says so under the '
                'laptops, with a button to write about theirs; you need not repeat it.')
    else:
        note = 'The website shows this count. Now summarise these students in your reply.'
    # The details of the group shown, whichever it is, so the summary never
    # rests on a bare count (a group the model matched that code didn't flag).
    result = {'shown': payload['scope'], 'students': payload.get('students', 0), 'note': note,
              'peers': peers.summary(peers.group_reviews(state.data, cat, key))}
    return payload, result


ASK_NEEDS = ('course', 'budget', 'both')


def frontend_ask_for(state: RunState, args: dict) -> tuple[Optional[dict], dict]:
    """The model is asking the student for their course and/or budget. The
    site shows quick-reply chips for it (motion round spec, part B); the chip
    text lives in the site, so the model only says what it is asking for."""
    need = args.get('need')
    if need not in ASK_NEEDS:
        return None, {'error': "need must be 'course', 'budget' or 'both'"}
    return {'need': need}, {'ok': True, 'note': 'Now ask the student for it in your reply.'}


def quick_match(data: CatalogData, category: str, budget: float, preference: Optional[str]) -> dict:
    """GET /match: the site's Quick Match, with no model involved.

    The same ranking.search the AI's search_laptops uses, returned as the same
    cards the chat shows, so Quick Match and the AI agree for the same course,
    budget and priority (UI/UX spec, Phase 3a). Callers validate the inputs.
    """
    state = RunState(data=data, last_search={'category': category, 'budgetRm': budget})
    res = ranking.search(data, category, budget, preference)
    out = {'category': category, 'budgetRm': budget, 'preference': preference,
           'pricesAsOf': data.prices_as_of, 'pricesAsOfByShop': data.prices_as_of_by_shop,
           'nothingFits': res.nothing_fits,
           'listings': [_card(state, s.listing, s) for s in res.results]}
    if res.nothing_fits and res.cheapest_meeting_specs:
        c = res.cheapest_meeting_specs
        out['cheapestMeetingMinimum'] = _card(state, c.listing, c, over_budget=True)
    else:
        out['cheapestMeetingMinimum'] = None
    return out


SERVER_TOOLS = {'get_course_requirements': tool_get_course_requirements,
                'search_laptops': tool_search_laptops, 'find_laptops': tool_find_laptops}
CLIENT_TOOLS = {'show_laptops': frontend_show_laptops, 'show_comparison': frontend_show_comparison,
                'show_shops': frontend_show_shops, 'add_to_compare': frontend_add_to_compare,
                'ask_for': frontend_ask_for, 'show_peers': frontend_show_peers}
# Step names the site may show while it waits (motion round spec, part B).
# Only the name is streamed, never a tool's arguments or result.
STEP_NAMES = {'get_course_requirements': 'course_requirements', 'search_laptops': 'search_laptops',
              'find_laptops': 'search_laptops'}


# ------------------------------------------------------------------- run ----
async def run_agent(input_data: RunAgentInput, data: CatalogData, model: ChatModel,
                    history: list[dict], max_rounds: int, result: RunState | None = None,
                    ) -> AsyncIterator:
    """Yields AG-UI events. `result` (if given) collects cost and counters."""
    state = result or RunState(data=data)
    state.data = data
    tid, rid = input_data.thread_id, input_data.run_id
    yield RunStartedEvent(thread_id=tid, run_id=rid)

    messages = [{'role': 'system', 'content': system_prompt(data)}] + history
    on_screen = shown_ids(input_data.forwarded_props, data)
    if on_screen:
        messages.append({'role': 'system', 'content':
                         'Laptops on the student\'s screen now, in this order (ids for find_laptops): ' + json.dumps(on_screen)})
    # The language rule lives in code, not only in the prompt: told just "reply
    # in the student's language", the model drifts into Malay because the
    # course notes and reviews it reads are Malay. A note placed after the
    # conversation is the instruction it sees last.
    # When the student's words don't say ("4k CS"), the page they are on does.
    lang = student_language([m['content'] for m in history if m['role'] == 'user'])
    if lang == 'unclear':
        lang = page_language(input_data.forwarded_props) or lang
    if lang in REPLY_NOTE:
        messages.append({'role': 'system', 'content': REPLY_NOTE[lang]})
    tools = tool_definitions(data)
    try:
        searched_last_round = False
        msg_id: Optional[str] = None
        for _ in range(max_rounds):
            msg_id = None
            text_parts: list[str] = []
            calls: list[dict] = []
            # After a search, the next model call writes the recommendation.
            composing = searched_last_round
            searched_last_round = False
            if composing:
                yield StepStartedEvent(step_name='compose')
            async for chunk in model.stream(messages, tools):
                if isinstance(chunk, TextDelta) and chunk.text:
                    if msg_id is None:
                        msg_id = str(uuid.uuid4())
                        yield TextMessageStartEvent(message_id=msg_id, role='assistant')
                    text_parts.append(chunk.text)
                    yield TextMessageContentEvent(message_id=msg_id, delta=chunk.text)
                elif isinstance(chunk, ToolCalls):
                    calls = chunk.calls
                elif isinstance(chunk, Usage):
                    state.cost_usd += chunk.cost_usd
                    state.failover = state.failover or chunk.failover
            if msg_id:
                yield TextMessageEndEvent(message_id=msg_id)
            if composing:
                yield StepFinishedEvent(step_name='compose')
            if not calls:
                break

            calls = [{**c, 'id': c.get('id') or f'call_{uuid.uuid4().hex[:12]}'} for c in calls]
            messages.append({'role': 'assistant', 'content': ''.join(text_parts) or None,
                             'tool_calls': [{'id': c['id'], 'type': 'function',
                                             'function': {'name': c['name'], 'arguments': c['arguments'] or '{}'}}
                                            for c in calls]})
            for c in calls:
                args = parse_args(c['arguments'])
                if c['name'] in SERVER_TOOLS:
                    step = STEP_NAMES[c['name']]
                    yield StepStartedEvent(step_name=step)
                    tool_result = SERVER_TOOLS[c['name']](state, args)
                    yield StepFinishedEvent(step_name=step)
                    searched_last_round = searched_last_round or step == 'search_laptops'
                elif c['name'] in CLIENT_TOOLS:
                    payload, tool_result = CLIENT_TOOLS[c['name']](state, args)
                    if payload is not None:
                        yield ToolCallStartEvent(tool_call_id=c['id'], tool_call_name=c['name'],
                                                 parent_message_id=msg_id)
                        yield ToolCallArgsEvent(tool_call_id=c['id'], delta=json.dumps(payload, ensure_ascii=False))
                        yield ToolCallEndEvent(tool_call_id=c['id'])
                else:
                    tool_result = {'error': f'unknown tool {c["name"]!r}'}
                messages.append({'role': 'tool', 'tool_call_id': c['id'],
                                 'content': json.dumps(tool_result, ensure_ascii=False)})
        # The model looked laptops up and wrote about them but never showed them:
        # the student still gets the comparison or the cards, straight from that
        # lookup. No pick is marked, since the model did not send one.
        missed = None
        if not state.shown and len(state.last_compared) >= 2:
            missed = 'show_comparison', {'ids': state.last_compared}
        elif not state.shown and state.last_found:
            missed = 'show_laptops', {'ids': state.last_found}
        if missed:
            name, args = missed
            log.info('%s: showing what the model left out', name)
            payload, _ = CLIENT_TOOLS[name](state, args)
            cid = f'call_{uuid.uuid4().hex[:12]}'
            yield ToolCallStartEvent(tool_call_id=cid, tool_call_name=name, parent_message_id=msg_id)
            yield ToolCallArgsEvent(tool_call_id=cid, delta=json.dumps(payload, ensure_ascii=False))
            yield ToolCallEndEvent(tool_call_id=cid)
        yield RunFinishedEvent(thread_id=tid, run_id=rid)
    except ModelUnavailable:
        yield RunErrorEvent(code='unavailable', message='The advisor is resting. Try Quick Match.')
    except Interrupted:
        yield RunErrorEvent(code='interrupted', message='The reply was cut off. Please try again.')
    except Exception:
        # A bug must end the run cleanly with an error the site understands,
        # never as a half-open stream. Details go to the log, not the client.
        log.exception('run failed')
        yield RunErrorEvent(code='error', message='Something went wrong. Please try again.')
