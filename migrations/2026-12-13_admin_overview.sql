-- Admin Overview (admin dashboard v2, Task 1): DeepSeek balance readings, and
-- room in advisor_counters for per-laptop shop taps.
--
--   advisor_balance: one row per balance check (every 30 min), kept 30 days.
--     ok         the check itself worked
--     available  DeepSeek says the account can make calls (null if not ok)
--     amount     total balance in `currency` (null if not ok)
--     daily_cap_usd  the advisor's daily spend cap when the row was written
--   No visitor, IP or message text is stored.
--
--   advisor_counters: the name check also allows 'shop_click' (a tap on a
--   shop link, key '<place>:<shop>:<laptop>'; written from Task 2).
--
-- Creating the table and changing the CHECK constraint need the table owner,
-- so run this as the database owner (the same way as
-- 2026-12-03_advisor_tables.sql):
--   \i 2026-12-13_admin_overview.sql
--
-- Idempotent: safe to re-run.

begin;

create table if not exists advisor_balance (
    checked_at    timestamptz primary key default now(),
    ok            boolean not null,
    available     boolean,
    amount        numeric(12,4),
    currency      text check (currency is null or length(currency) <= 8),
    daily_cap_usd numeric(8,2)
);

grant select, insert, delete on advisor_balance to siswaspec_advisor;

alter table advisor_counters drop constraint if exists advisor_counters_name_check;
alter table advisor_counters add constraint advisor_counters_name_check
    check (name in ('chat_started', 'category', 'recommended', 'limit_hit', 'failover', 'event', 'shop_click'));

commit;

-- Latest readings:
-- select checked_at, ok, available, amount, currency, daily_cap_usd
--   from advisor_balance order by checked_at desc limit 10;
