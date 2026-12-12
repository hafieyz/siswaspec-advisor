"""Visitor codes (salted IP hashes kept for the daily message limit) are
deleted after 30 days, as the site's privacy notice says (audit 2026-12-12).
Daily totals with no visitor in them (spend, counters) are kept."""
import asyncio
from datetime import date, timedelta

from advisor.limits import MemoryLimits, PostgresLimits, VISITOR_CODE_KEEP_DAYS, DailyPurge


TODAY = date(2026, 12, 12)


def day(n_ago: int) -> str:
    return (TODAY - timedelta(days=n_ago)).isoformat()


def test_codes_are_kept_for_30_days():
    assert VISITOR_CODE_KEEP_DAYS == 30


def test_memory_purge_drops_codes_older_than_30_days():
    limits = MemoryLimits(day_fn=lambda: TODAY.isoformat())
    for n in (0, 29, 30, 31, 90):
        limits.messages[(day(n), f'hash-{n}')] = 3
    limits.spend[day(90)] = 1.5
    limits.counters[(day(90), 'chat_started', '')] = 4

    removed = limits.purge_visitor_codes(30)

    assert removed == 2
    assert sorted(h for (_, h) in limits.messages) == ['hash-0', 'hash-29', 'hash-30']
    assert limits.spend[day(90)] == 1.5, 'daily spend has no visitor in it and stays'
    assert limits.counters[(day(90), 'chat_started', '')] == 4, 'counters stay'


def test_postgres_purge_deletes_only_old_visitor_rows():
    limits = PostgresLimits.__new__(PostgresLimits)  # skip the real pool
    calls = []

    def fake_exec(sql, params):
        calls.append((' '.join(sql.split()), params))
        return (7,)
    limits._exec = fake_exec

    removed = limits.purge_visitor_codes(30, today=TODAY.isoformat())

    assert removed == 7
    assert len(calls) == 1
    sql, params = calls[0]
    assert sql.startswith('with gone as (delete from advisor_ip_usage where day < %s')
    assert params == (day(30),)
    assert 'advisor_spend' not in sql and 'advisor_counters' not in sql


class CountingLimits(MemoryLimits):
    def __init__(self, fail=False):
        super().__init__()
        self.runs, self.fail = [], fail

    def purge_visitor_codes(self, keep_days, today=None):
        self.runs.append(keep_days)
        if self.fail:
            raise RuntimeError('database down')
        return 0


def test_the_purge_runs_once_a_day():
    today = {'d': '2026-12-12'}
    limits = CountingLimits()
    purge = DailyPurge(limits, day_fn=lambda: today['d'])

    asyncio.run(purge.run_if_due())
    asyncio.run(purge.run_if_due())
    assert limits.runs == [30], 'twice in one day runs once'

    today['d'] = '2026-12-13'
    asyncio.run(purge.run_if_due())
    assert limits.runs == [30, 30], 'the next day it runs again'


def test_a_failed_purge_is_logged_and_tried_again_later(caplog):
    limits = CountingLimits(fail=True)
    purge = DailyPurge(limits, day_fn=lambda: '2026-12-12')

    asyncio.run(purge.run_if_due())  # must not raise: it runs inside the refresh loop
    assert 'visitor code purge failed' in caplog.text

    limits.fail = False
    asyncio.run(purge.run_if_due())
    assert limits.runs == [30, 30], 'a failure does not count as done for the day'
