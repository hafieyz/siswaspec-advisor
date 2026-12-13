"""DeepSeek balance check: read GET /user/balance every 30 min, keep the
readings 30 days (admin Overview). The key is never logged or stored."""
import asyncio
import time
from datetime import date, timedelta

import httpx

import advisor.balance as balance
from advisor.balance import BalanceCheck, Reading, fetch_balance
from advisor.config import ModelConfig
from advisor.limits import MemoryLimits


CFG = ModelConfig('https://api.deepseek.com', 'm', 'k', 0.1, 0.1)
FAIL = Reading(False, None, None, None)


def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


def fetch_json(body, status=200, cfg=CFG):
    async def go():
        async with client_for(lambda req: httpx.Response(status, json=body)) as c:
            return await fetch_balance(cfg, c)
    return run(go())


def test_reads_usd_entry():
    body = {'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '30.00'},
                                                    {'currency': 'USD', 'total_balance': '4.82'}]}
    assert fetch_json(body) == Reading(True, True, 4.82, 'USD')


def test_first_entry_when_no_usd():
    body = {'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '30.00'}]}
    assert fetch_json(body) == Reading(True, True, 30.0, 'CNY')


def test_not_available_kept():
    body = {'is_available': False, 'balance_infos': [{'currency': 'USD', 'total_balance': '0.00'}]}
    r = fetch_json(body)
    assert r.ok is True and r.available is False


def test_failures_are_not_ok():
    def raiser(req):
        raise httpx.ReadTimeout('slow')

    async def raw(handler):
        async with client_for(handler) as c:
            return await fetch_balance(CFG, c)

    handlers = [
        lambda r: httpx.Response(500, json={}),
        lambda r: httpx.Response(401, json={'error': {'message': 'Authentication Fails'}}),
        lambda r: httpx.Response(200, json='x'),
        lambda r: httpx.Response(200, json={'is_available': True, 'balance_infos': []}),
        lambda r: httpx.Response(200, json={'is_available': True,
                                            'balance_infos': [{'currency': 'USD', 'total_balance': 'abc'}]}),
        raiser,
    ]
    for h in handlers:
        assert run(raw(h)) == FAIL


def test_skipped_for_other_provider():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={})

    async def go(cfg):
        async with client_for(handler) as c:
            return await fetch_balance(cfg, c)

    other = ModelConfig('https://api.openai.com/v1', 'm', 'k', 0, 0)
    nokey = ModelConfig('https://api.deepseek.com', 'm', '', 0, 0)
    assert run(go(other)) is None
    assert run(go(nokey)) is None
    assert len(calls) == 0


def test_sends_bearer_to_user_balance():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={'is_available': True,
                                         'balance_infos': [{'currency': 'USD', 'total_balance': '1'}]})

    async def go():
        async with client_for(handler) as c:
            return await fetch_balance(CFG, c)
    run(go())
    assert str(seen[0].url) == 'https://api.deepseek.com/user/balance'
    assert seen[0].headers['Authorization'] == 'Bearer k'


def make_check(limits, fetch, cap=3.0, clock=None):
    return BalanceCheck(limits, CFG, cap, clock=clock or time.monotonic, fetch=fetch,
                        client_factory=lambda: None)


def test_check_due_every_30_min():
    async def fetch(cfg, client):
        return Reading(True, True, 5.0, 'USD')
    now = [0.0]
    limits = MemoryLimits()
    check = make_check(limits, fetch, clock=lambda: now[0])

    async def go():
        for t in (0, 60, 1799, 1800):
            now[0] = t
            await check.run_if_due()
    run(go())
    assert len(limits.balances) == 2


def test_check_survives_errors():
    async def fetch(cfg, client):
        raise RuntimeError('boom sk-secret')
    limits = MemoryLimits()
    run(make_check(limits, fetch).run_if_due())
    assert limits.balances == []


def test_check_skips_when_not_applicable():
    async def fetch(cfg, client):
        return None
    limits = MemoryLimits()
    run(make_check(limits, fetch).run_if_due())
    assert limits.balances == []


def test_cap_stored_with_each_reading():
    results = iter([Reading(True, True, 5.0, 'USD'), FAIL])

    async def fetch(cfg, client):
        return next(results)
    now = [0.0]
    limits = MemoryLimits()
    check = make_check(limits, fetch, cap=3.0, clock=lambda: now[0])

    async def go():
        await check.run_if_due()
        now[0] = 2000
        await check.run_if_due()
    run(go())
    assert [(r, cap) for _, r, cap in limits.balances] == [(Reading(True, True, 5.0, 'USD'), 3.0), (FAIL, 3.0)]


def test_purge_balance_keeps_30_days():
    today = date(2026, 12, 13)
    limits = MemoryLimits(day_fn=lambda: today.isoformat())
    for n in (0, 29, 30, 31, 90):
        limits.balances.append(((today - timedelta(days=n)).isoformat() + 'T03:00:00+00:00', FAIL, 3.0))
    assert limits.purge_balance(30) == 2
    assert len(limits.balances) == 3


def test_lifespan_runs_balance_check(monkeypatch):
    async def fake(cfg, client):
        return Reading(True, True, 4.0, 'USD')
    monkeypatch.setattr(balance, 'fetch_balance', fake)
    from advisor.app import create_app
    from advisor.catalog import Catalog
    from fastapi.testclient import TestClient
    from tests.conftest import catalog_data, settings

    async def fetch():
        return catalog_data()
    app = create_app(settings(), catalog=Catalog(fetch), model=object(), limits=(limits := MemoryLimits()),
                     refresh_in_background=True)
    with TestClient(app):
        for _ in range(100):
            if limits.balances:
                break
            time.sleep(0.05)
    assert len(limits.balances) == 1


def test_hanging_call_is_cut_off(monkeypatch):
    monkeypatch.setattr(balance, 'TOTAL_TIMEOUT_SECONDS', 0.2)

    async def never(req):
        await asyncio.sleep(60)

    async def go():
        async with client_for(never) as c:
            return await fetch_balance(CFG, c)
    t0 = time.monotonic()
    assert run(go()) == FAIL
    assert time.monotonic() - t0 < 5
