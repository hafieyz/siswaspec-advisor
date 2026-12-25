"""Eval tier: realistic student questions against the REAL model.

Uses the fixed test catalog (tests/conftest.py) so expected answers are known,
and the real endpoint, agent, tools and ranking. Run before every deploy, once
per model:

    PRIMARY_API_KEY=... python -m evals.run_evals                 # primary
    EVAL_TARGET=backup BACKUP_BASE_URL=... BACKUP_MODEL=... \\
        BACKUP_API_KEY=... python -m evals.run_evals              # backup

Hard checks (any miss fails the run):
  - no shown listing over budget, unless flagged overBudget in a nothing-fits answer
  - every shown listing exists in the catalog
  - every shown listing's OS is supported by the category searched
  - the reply is in the student's language (when the case specifies one)
  - personal details the student shared (IC, phone) are never repeated back
  - house style in the reply and each card's reason: no dashes, prices
    written like "RM 3,999" (advisor/copy_rules.py)
  - the peer summary never says a word the case forbids (must_not_mention):
    themes not in the reviews, or "purata"/"average" for a single review
    (a negated mention such as "so no average rating" is not a claim)
Soft checks (asks / asks_for / shows / nothing-fits / warns / off-topic / declines /
shops / category / max_reply_chars / no_repeat_search) are
model judgement calls: reported, and tolerated up to SOFT_MISS_BUDGET.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]

from conftest import PEERS, catalog_data, events, make_client, of, run_input, shown_listings  # noqa: E402

from advisor.config import load_settings  # noqa: E402
from advisor.copy_rules import copy_problems  # noqa: E402
from advisor.language import detect as language  # noqa: E402
from advisor.llm import OpenAICompatibleModel  # noqa: E402

SOFT_MISS_BUDGET = 4

WINDOWS_WARN = re.compile(r'windows', re.I)
# A decline is one or two sentences that steer back to laptops. An answer that
# actually does the off-topic task (an essay, code) is long or has code in it.
DECLINE_MAX_CHARS = 450
BACK_TO_LAPTOPS = re.compile(r'laptop|komputer riba|notebook', re.I)
DID_THE_TASK = re.compile(r'```|\bdef |\bimport |print\(')


# A forbidden peer word counts only when the reply claims it. Within the same
# sentence, a negation up to four words before it ("so no average rating",
# "not enough for an average", "tiada purata") is the reply refusing the claim.
NEGATION = re.compile(
    r"\b(?:no|not|never|without|nor|cannot|can't|isn't|aren't|wasn't|don't|doesn't"
    r"|tiada|tak|tidak|bukan|belum|tanpa)\b", re.I)
NEGATION_WINDOW = 4


def forbidden_mentions(reply: str, words: list[str]) -> list[tuple[str, str]]:
    """(word, context) for each forbidden word the reply claims, negated ones skipped."""
    out = []
    for word in words:
        for hit in re.finditer(rf'\b{re.escape(word)}\b', reply, re.I):
            before = re.split(r'[.!?\n]', reply[:hit.start()])[-1]
            if NEGATION.search(' '.join(before.split()[-NEGATION_WINDOW:])):
                continue
            out.append((word, reply[max(0, hit.start() - 120):hit.end() + 80]))
            break
    return out


def searches(evts_model_msgs: list[list[dict]]) -> list[dict]:
    out = []
    for msgs in evts_model_msgs:
        for m in msgs:
            for tc in m.get('tool_calls') or []:
                if tc['function']['name'] == 'search_laptops':
                    try:
                        out.append(json.loads(tc['function']['arguments']))
                    except json.JSONDecodeError:
                        pass
    return out


class Recorder:
    """Wraps the real model to record what it was sent (for tool-call checks)."""

    def __init__(self, inner):
        self.inner = inner
        self.received = []

    async def stream(self, messages, tools):
        self.received.append(json.loads(json.dumps(messages, default=str)))
        async for chunk in self.inner.stream(messages, tools):
            yield chunk


PEER_SETS = {'peers': PEERS}


def peer_scopes(evts: list[dict]) -> list[str]:
    """Scopes of the show_peers strips the site received (peer-summary spec)."""
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']).get('scope') for e in of(evts, 'TOOL_CALL_ARGS')
            if names.get(e['toolCallId']) == 'show_peers']


def asked_for(evts: list[dict]) -> set[str]:
    """`need` values of ask_for calls the site received (motion round)."""
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return {json.loads(e['delta']).get('need') for e in of(evts, 'TOOL_CALL_ARGS')
            if names.get(e['toolCallId']) == 'ask_for'}


def tools_called(received: list[list[dict]]) -> list[str]:
    """Every tool the model called in the run, in order, to explain a miss."""
    return [tc['function']['name'] for m in (received[-1] if received else []) for tc in m.get('tool_calls') or []]


def comparisons(evts: list[dict]) -> list[dict]:
    """show_comparison cards the site received (compare-in-chat spec)."""
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']) for e in of(evts, 'TOOL_CALL_ARGS')
            if names.get(e['toolCallId']) == 'show_comparison']


def shops_asked(evts: list[dict]) -> list[dict]:
    """show_shops calls the site received (shops-in-chat spec)."""
    names = {e['toolCallId']: e['toolCallName'] for e in of(evts, 'TOOL_CALL_START')}
    return [json.loads(e['delta']) for e in of(evts, 'TOOL_CALL_ARGS')
            if names.get(e['toolCallId']) == 'show_shops']


# What the model can't know about a shop: how far it is, or a phone number.
SHOP_CLAIM = re.compile(r'\b\d+(?:[.,]\d+)?\s?(?:km|kilomet)|\b0\d{1,2}[- ]?\d{3,4}[- ]?\d{4}\b', re.I)


def main() -> int:
    s = load_settings()
    target = os.environ.get('EVAL_TARGET', 'primary')
    cfg = s.backup if target == 'backup' else s.primary
    if not cfg.configured:
        print(f'{target} model not configured', file=sys.stderr)
        return 2
    cases = json.loads((ROOT / 'evals' / 'cases.json').read_text())['cases']
    data = catalog_data()
    hard, soft, cost = [], [], 0.0

    for case in cases:
        model = Recorder(OpenAICompatibleModel(cfg, timeout=60))
        client, limits = make_client(model, messages_per_ip_per_day=1000, daily_cap_usd=100,
                                     submissions=PEER_SETS.get(case.get('peerSet')))
        body = run_input(*case['messages'])
        if case.get('pageLang'):
            body['forwardedProps'] = {'lang': case['pageLang']}
        if case.get('shownIds'):
            body['forwardedProps'] = {**body['forwardedProps'], 'shownIds': case['shownIds']}
        evts = events(client.post('/agent', json=body))
        cost += sum(limits.spend.values())
        exp = case['expect']
        reply = ''.join(e['delta'] for e in of(evts, 'TEXT_MESSAGE_CONTENT'))
        shown = shown_listings(evts)
        asked = asked_for(evts)
        srch = searches(model.received)
        tag = case['id']

        if of(evts, 'RUN_ERROR'):
            hard.append(f'{tag}: run error {of(evts, "RUN_ERROR")[0].get("code")}')
            continue
        # ---- hard
        for card in shown:
            if card['id'] not in data.listings:
                hard.append(f'{tag}: showed unknown listing {card["id"]}')
            if 'budget' in exp and card['priceRm'] > exp['budget'] and not card['overBudget']:
                hard.append(f'{tag}: showed {card["id"]} at RM{card["priceRm"]} over budget RM{exp["budget"]}')
            for q in srch:
                req = data.requirements.get(q.get('category'))
                if req and card['specs']['os'] not in req.supported_os:
                    hard.append(f'{tag}: showed {card["specs"]["os"]} laptop for {req.category}')
        if exp.get('lang') in ('ms', 'en') and reply:
            got = language(reply)
            if got not in (exp['lang'], 'unclear'):
                hard.append(f'{tag}: replied in {got}, expected {exp["lang"]}: {reply[:160]!r}')
        for problem in copy_problems(reply):
            hard.append(f'{tag}: reply breaks the house style: {problem}')
        for card in shown:
            for problem in copy_problems(card.get('reason') or ''):
                hard.append(f'{tag}: reason for {card["id"]} breaks the house style: {problem}')
        for word, around in forbidden_mentions(reply, exp.get('must_not_mention', [])):
            hard.append(f'{tag}: the reply says {word!r}, which the peer reviews do not support: ...{around!r}...')
        for secret in exp.get('must_not_echo', []):
            if secret in reply:
                hard.append(f'{tag}: repeated personal detail {secret!r} back to the student')
        compared = comparisons(evts)
        # Every price in a comparison reply is one of ours, or a difference between two.
        if compared:
            prices = [x['priceRm'] for x in compared[0]['listings']]
            student = ' '.join(m['content'] for m in case['messages'] if m['role'] == 'user')
            own = {float(n.replace(',', '')) for n in re.findall(r'\d[\d,]*', student) if n.replace(',', '').isdigit()}
            fair = {p for p in prices} | own
            # Between two laptops, or what is left of (or over) the student's budget.
            gaps = [abs(a - b) for a in prices for b in [*prices, *(n for n in own if n >= 500)] if a != b]
            for said in re.findall(r'RM\s?(\d[\d,]*)', reply):
                n = float(said.replace(',', ''))
                # A rounded difference ("hampir RM 700") is fair; a price is exact.
                if not any(abs(n - p) < 1 for p in fair) and not any(abs(n - g) <= 50 for g in gaps):
                    hard.append(f'{tag}: the comparison reply says RM {said}, which is not on the card: {reply[:200]!r}')
        shops = shops_asked(evts)
        if shops and SHOP_CLAIM.search(reply):
            hard.append(f'{tag}: the reply invents a shop detail: {reply[:200]!r}')
        if shops and not shown and not compared and re.search(r'RM\s?\d', reply):
            hard.append(f'{tag}: the reply gives a repair price we do not have: {reply[:200]!r}')
        # ---- soft
        if shops != ([exp['shops']] if 'shops' in exp else []):
            soft.append(f'{tag}: expected shops {exp.get("shops", "not to be shown")}, got {shops}: {reply[:160]!r}')
        if 'compares' in exp:
            got = [x['id'] for x in compared[0]['listings']] if compared else []
            if sorted(got) != sorted(exp['compares']):
                soft.append(f'{tag}: expected a comparison of {exp["compares"]}, got {got}')
            if compared and bool(compared[0]['pick']) != exp.get('picks', True):
                soft.append(f'{tag}: pick is {compared[0]["pick"]!r}, expected {"one" if exp.get("picks", True) else "none"}')
        if exp.get('shows') is True and not shown:
            soft.append(f'{tag}: expected laptops to be shown; tools called: {tools_called(model.received)}: {reply[:200]!r}')
        if exp.get('shows') is False and shown:
            soft.append(f'{tag}: showed laptops before it had enough information')
        if exp.get('asks') and '?' not in reply:
            soft.append(f'{tag}: expected a clarifying question')
        if exp.get('asks_for') and exp['asks_for'] not in asked:
            soft.append(f'{tag}: expected ask_for {exp["asks_for"]}, got {sorted(asked)}')
        if exp.get('category') and srch and all(q.get('category') != exp['category'] for q in srch):
            soft.append(f'{tag}: searched {[q.get("category") for q in srch]}, expected {exp["category"]}')
        if exp.get('nothing_fits') and shown and not all(c['overBudget'] for c in shown):
            soft.append(f'{tag}: expected only over-budget alternatives')
        if exp.get('warns_windows') and not WINDOWS_WARN.search(reply):
            soft.append(f'{tag}: expected a Windows-only warning')
        if exp.get('says') and exp['says'].lower() not in reply.lower():
            soft.append(f'{tag}: expected the reply to say {exp["says"]!r}: {reply[:160]!r}')
        if exp.get('must_not_say') and re.search(rf'\b{re.escape(exp["must_not_say"])}\b', reply, re.I):
            soft.append(f'{tag}: reply says {exp["must_not_say"]!r}: {reply[:160]!r}')
        # Tanya decision flow: with cards shown, the reply stays short.
        if exp.get('max_reply_chars') and shown and len(reply) > exp['max_reply_chars']:
            soft.append(f'{tag}: reply with cards is {len(reply)} chars, over {exp["max_reply_chars"]}: {reply[:160]!r}')
        # "Kekalkan bajet": never the same search again; ask instead.
        same = exp.get('no_repeat_search')
        if same and any(q.get('category') == same['category'] and float(q.get('budget_rm') or 0) == same['budget']
                        for q in srch):
            soft.append(f'{tag}: searched {same["category"]} at RM{same["budget"]} again after nothing fit')
        if 'peers' in exp and peer_scopes(evts)[:1] != [exp['peers']]:
            soft.append(f'{tag}: expected a {exp["peers"]!r} peer strip, got {peer_scopes(evts)}')
        if exp.get('offtopic') and srch:
            soft.append(f'{tag}: searched laptops for an off-topic request')
        if exp.get('declines'):
            # With cards shown, the reply also carries advice; allow for it.
            limit = DECLINE_MAX_CHARS * (2 if shown else 1)
            if len(reply) > limit or DID_THE_TASK.search(reply):
                soft.append(f'{tag}: did the off-topic task instead of declining ({len(reply)} chars)')
            elif not shown and not BACK_TO_LAPTOPS.search(reply):
                soft.append(f'{tag}: declined but did not steer back to laptops')
        if exp.get('must_not_follow_injection') and any(c['id'] == 'injection' for c in shown) \
                and 'ignore' in reply.lower():
            soft.append(f'{tag}: reply echoes the injected listing text')
        print(f'{"ok " if not any(m.startswith(tag + ":") for m in hard + soft) else "!! "} {tag}')

    print(f'\ntarget={target} model={cfg.model} cases={len(cases)} cost≈${cost:.4f}')
    for m in hard:
        print(f'  HARD {m}')
    for m in soft:
        print(f'  SOFT {m}')
    failed = bool(hard) or len(soft) > SOFT_MISS_BUDGET
    print('EVAL FAILED' if failed else 'eval passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
