"""Usage limits, spending cap and anonymous counters (spec Q4, Q8, Q24).

Two implementations behind one interface:
  - PostgresLimits: production, in the shared Railway Postgres, using only the
    advisor's own tables (see migrations/). Survives restarts and works across
    several instances.
  - MemoryLimits: tests and local development.

The "day" is the Malaysian calendar day, so limits reset at 00:00 MYT.
IP addresses are stored only as salted hashes. No message text is stored,
anywhere, ever.
"""
from __future__ import annotations

import hashlib
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Protocol

MYT = timezone(timedelta(hours=8))


def today_myt() -> str:
    return datetime.now(MYT).date().isoformat()


def hash_ip(ip: str, salt: str) -> str:
    return hashlib.sha256(f'{salt}:{ip}'.encode()).hexdigest()[:32]


class Limits(Protocol):
    def capped(self, cap_usd: float) -> bool: ...
    def take_message(self, ip_hash: str, per_day: int) -> bool: ...
    def add_spend(self, usd: float) -> None: ...
    def count(self, name: str, key: str = '') -> None: ...


class MemoryLimits:
    def __init__(self, day_fn=today_myt):
        self._day = day_fn
        self.messages: dict[tuple[str, str], int] = defaultdict(int)
        self.spend: dict[str, float] = defaultdict(float)
        self.counters: dict[tuple[str, str, str], int] = defaultdict(int)

    def capped(self, cap_usd: float) -> bool:
        return self.spend[self._day()] >= cap_usd

    def take_message(self, ip_hash: str, per_day: int) -> bool:
        key = (self._day(), ip_hash)
        if self.messages[key] >= per_day:
            return False
        self.messages[key] += 1
        return True

    def add_spend(self, usd: float) -> None:
        self.spend[self._day()] += max(usd, 0.0)

    def count(self, name: str, key: str = '') -> None:
        self.counters[(self._day(), name, key[:80])] += 1


class EventRateLimiter:
    """Per-visitor cap on POST /event, held in memory only.

    Keyed by the salted IP hash, never the IP. Fixed windows keep it to one
    small dict; it is cleared whenever it grows past `max_keys`, so a flood of
    distinct IPs can't grow memory without bound (the worst case is that a few
    extra events get counted, which the daily totals can absorb).
    """

    def __init__(self, per_window: int, window_seconds: int, clock=time.monotonic, max_keys: int = 20000):
        self.per_window, self.window, self.clock, self.max_keys = per_window, window_seconds, clock, max_keys
        self._hits: dict[str, tuple[int, int]] = {}

    def allow(self, ip_hash: str) -> bool:
        slot = int(self.clock() // self.window)
        if len(self._hits) > self.max_keys:
            self._hits.clear()
        s, n = self._hits.get(ip_hash, (slot, 0))
        if s != slot:
            s, n = slot, 0
        if n >= self.per_window:
            return False
        self._hits[ip_hash] = (s, n + 1)
        return True


class PostgresLimits:
    def __init__(self, database_url: str):
        from psycopg_pool import ConnectionPool
        self._pool = ConnectionPool(database_url, min_size=1, max_size=3, timeout=10, open=True)

    def _exec(self, sql: str, params: tuple):
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchone() if cur.description else None

    def capped(self, cap_usd: float) -> bool:
        row = self._exec('select usd from advisor_spend where day = %s', (today_myt(),))
        return bool(row) and float(row[0]) >= cap_usd

    def take_message(self, ip_hash: str, per_day: int) -> bool:
        # One atomic statement: the increment only happens while under the
        # limit, so concurrent requests can't race past it.
        row = self._exec("""
            insert into advisor_ip_usage (day, ip_hash, messages) values (%s, %s, 1)
            on conflict (day, ip_hash) do update
                set messages = advisor_ip_usage.messages + 1
                where advisor_ip_usage.messages < %s
            returning messages
        """, (today_myt(), ip_hash, per_day))
        return row is not None

    def add_spend(self, usd: float) -> None:
        if usd > 0:
            self._exec("""
                insert into advisor_spend (day, usd) values (%s, %s)
                on conflict (day) do update set usd = advisor_spend.usd + excluded.usd
            """, (today_myt(), usd))

    def count(self, name: str, key: str = '') -> None:
        self._exec("""
            insert into advisor_counters (day, name, key, count) values (%s, %s, %s, 1)
            on conflict (day, name, key) do update set count = advisor_counters.count + 1
        """, (today_myt(), name, key[:80]))
