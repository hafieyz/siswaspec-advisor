"""Runs the advisor's SQL against a real (throwaway) Postgres. Skipped unless
ADVISOR_TEST_DSN is set; dev/test-pg.sh starts a temp server and sets it.
Never point this at a real database: it inserts and deletes rows."""
import os
from datetime import date, timedelta

import pytest

from advisor.balance import Reading
from advisor.limits import PostgresLimits

DSN = os.environ.get('ADVISOR_TEST_DSN')
# The advisor role may not delete counters, so the owner cleans up between tests.
OWNER_DSN = os.environ.get('ADVISOR_TEST_OWNER_DSN')
pytestmark = pytest.mark.skipif(not (DSN and OWNER_DSN),
                                reason='ADVISOR_TEST_DSN and ADVISOR_TEST_OWNER_DSN must both be set')

TODAY = date(2026, 12, 13)


@pytest.fixture
def limits():
    import psycopg
    # Only a local unix-socket server (as dev/test-pg.sh builds), never a remote one.
    assert 'host=/' in DSN and 'host=/' in OWNER_DSN, 'test DSNs must use a unix socket path (host=/...)'
    with psycopg.connect(OWNER_DSN, autocommit=True) as conn:
        conn.execute('delete from advisor_balance')
        conn.execute('delete from advisor_counters')
    lim = PostgresLimits(DSN)
    yield lim
    lim._pool.close()


def rows(lim, sql):
    with lim._pool.connection() as conn:
        return conn.execute(sql).fetchall()


def test_shop_click_counter_allowed(limits):
    limits.count('shop_click', 'shopee:shop1:laptop-a')
    limits.count('shop_click', 'shopee:shop1:laptop-a')
    assert rows(limits, "select key, count from advisor_counters where name='shop_click'") == [
        ('shopee:shop1:laptop-a', 2)]


def test_add_balance_ok_and_failed(limits):
    limits.add_balance(Reading(True, True, 4.82, 'USD'), 3.0)
    limits.add_balance(Reading(False, None, None, None), 3.0)
    got = rows(limits, 'select ok, available, amount::float8, currency, daily_cap_usd::float8 '
                       'from advisor_balance order by ok desc')
    assert got == [(True, True, 4.82, 'USD', 3.0), (False, None, None, None, 3.0)]


def test_purge_balance_cutoff(limits):
    for n in (0, 29, 30, 31):
        limits._exec('insert into advisor_balance (checked_at, ok) values (%s, true)',
                     ((TODAY - timedelta(days=n)).isoformat() + 'T12:00:00+00',))
    removed = limits.purge_balance(30, TODAY.isoformat())
    assert removed == 1  # only the 31-day-old row is before 2026-11-13
    assert len(rows(limits, 'select 1 from advisor_balance')) == 3
