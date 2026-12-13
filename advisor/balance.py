"""DeepSeek account balance, read every 30 minutes for the admin Overview.

Only the outcome is kept: whether the check worked, whether the account can
make calls, and the amount. The API key is used for this one request and is
never logged or stored; neither is the response body.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .config import ModelConfig

log = logging.getLogger('advisor.balance')

CHECK_EVERY_SECONDS = 1800
CALL_TIMEOUT_SECONDS = 10
# httpx's timeout is per phase, so a server dripping bytes could hold the call
# open forever. This is the total cap, applied with asyncio.wait_for.
TOTAL_TIMEOUT_SECONDS = CALL_TIMEOUT_SECONDS + 5
BALANCE_HOST = 'api.deepseek.com'


@dataclass(frozen=True)
class Reading:
    ok: bool
    available: bool | None
    amount: float | None
    currency: str | None


FAILED = Reading(False, None, None, None)


def _parse(body) -> Reading:
    infos = body['balance_infos']
    entry = next((i for i in infos if i.get('currency') == 'USD'), infos[0])
    amount = float(entry['total_balance'])
    if amount != amount or amount in (float('inf'), float('-inf')):
        return FAILED
    currency = entry.get('currency')
    if not isinstance(currency, str) or len(currency) > 8:
        return FAILED
    return Reading(True, bool(body['is_available']), amount, currency)


async def fetch_balance(cfg: ModelConfig, client: httpx.AsyncClient) -> Reading | None:
    """None when the check does not apply (other provider, or no key)."""
    if urlparse(cfg.base_url).hostname != BALANCE_HOST or not cfg.api_key:
        return None
    try:
        resp = await asyncio.wait_for(
            client.get(cfg.base_url.rstrip('/') + '/user/balance',
                       headers={'Authorization': f'Bearer {cfg.api_key}'},
                       timeout=CALL_TIMEOUT_SECONDS),
            TOTAL_TIMEOUT_SECONDS)
        if resp.status_code != 200:
            log.warning('balance check: HTTP %s', resp.status_code)
            return FAILED
        return _parse(resp.json())
    except Exception as err:
        log.warning('balance check failed: %s', type(err).__name__)
        return FAILED


class BalanceCheck:
    """Runs fetch_balance when due (first call, then every `every_seconds`),
    from the refresh loop. A failure is logged by type only and never stops
    the loop."""

    def __init__(self, limits, cfg: ModelConfig, daily_cap_usd: float,
                 every_seconds: int = CHECK_EVERY_SECONDS,
                 client_factory=httpx.AsyncClient, clock=time.monotonic, fetch=None):
        self.limits, self.cfg, self.cap = limits, cfg, daily_cap_usd
        self.every, self._factory, self._clock, self._fetch = every_seconds, client_factory, clock, fetch
        self._client = None
        self._last: float | None = None

    async def run_if_due(self) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self.every:
            return
        self._last = now
        try:
            if self._client is None:
                self._client = self._factory()
            fetch = self._fetch or fetch_balance  # looked up late so tests can patch it
            reading = await fetch(self.cfg, self._client)
            if reading is None:
                return
            await asyncio.to_thread(self.limits.add_balance, reading, self.cap)
        except Exception as err:
            log.warning('balance check failed: %s', type(err).__name__)

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and hasattr(client, 'aclose'):
            await client.aclose()
