-- Advisor tables in the shared SiswaSpecs Railway Postgres (spec Q24).
--
-- No message text is stored anywhere. IPs are stored only as salted hashes,
-- and those rows are deleted after a few days (see the cleanup at the end).
--
-- Run once as the database owner:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -v advisor_password='<strong password>' \
--        -f migrations/2026-12-03_advisor_tables.sql
-- Then give the advisor service its own connection string using that role:
--   DATABASE_URL=postgresql://siswaspec_advisor:<password>@<host>:<port>/<db>
--
-- Idempotent: safe to re-run.

begin;

create table if not exists advisor_ip_usage (
    day      date    not null,
    ip_hash  text    not null check (length(ip_hash) between 16 and 64),
    messages integer not null default 0 check (messages >= 0),
    primary key (day, ip_hash)
);

create table if not exists advisor_spend (
    day date primary key,
    usd numeric(12, 6) not null default 0 check (usd >= 0)
);

create table if not exists advisor_counters (
    day   date    not null,
    name  text    not null check (name in ('chat_started', 'category', 'recommended', 'limit_hit', 'failover')),
    key   text    not null default '' check (length(key) <= 80),
    count integer not null default 0 check (count >= 0),
    primary key (day, name, key)
);

-- A dedicated role that can touch ONLY these three tables. If the advisor is
-- ever compromised, it can't read or change submissions, Q&A or anything else.
select format('create role siswaspec_advisor login password %L', :'advisor_password')
where not exists (select 1 from pg_roles where rolname = 'siswaspec_advisor')
\gexec

revoke all on all tables in schema public from siswaspec_advisor;
grant usage on schema public to siswaspec_advisor;
grant select, insert, update on advisor_ip_usage, advisor_spend, advisor_counters to siswaspec_advisor;
grant delete on advisor_ip_usage to siswaspec_advisor;

commit;

-- Housekeeping (safe to run any time, e.g. from a weekly job):
-- delete from advisor_ip_usage where day < current_date - 3;
