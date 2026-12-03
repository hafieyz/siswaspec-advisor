-- Allow the 'event' counter name in advisor_counters (UI/UX redesign spec,
-- Phase 2, "Measurement"). POST /event stores one daily count per allowlisted
-- event (hero_prompt, card_shopee_click, quickmatch_completed) as
--   name = 'event', key = '<event name>'.
-- Nothing else is stored: no IP, user agent, session or id.
--
-- No new table and no new permissions: the advisor role can already insert and
-- update advisor_counters. Only the CHECK constraint on `name` changes, which
-- needs the table owner, so run this as the database owner (the same way as
-- 2026-12-03_advisor_tables.sql):
--   \i 2026-12-04_advisor_event_counts.sql
--
-- Idempotent: safe to re-run.

begin;

alter table advisor_counters drop constraint if exists advisor_counters_name_check;
alter table advisor_counters add constraint advisor_counters_name_check
    check (name in ('chat_started', 'category', 'recommended', 'limit_hit', 'failover', 'event'));

commit;

-- Read the counts, e.g. the last 14 days. Since the mobile round, keys carry a
-- device suffix: '<event>@phone', '<event>@desktop', or '<event>' (unknown, or
-- any day before that deploy). See README "Phone or desktop".
-- select day, split_part(key, '@', 1) as event,
--        coalesce(nullif(split_part(key, '@', 2), ''), 'unknown') as device, count
--   from advisor_counters
--  where name = 'event' and day > current_date - 14 order by day desc, event, device;
-- Chats started (counted by /agent on each chat's first message; key is
-- 'phone', 'desktop' or '' for unknown):
-- select day, coalesce(nullif(key, ''), 'unknown') as device, count
--   from advisor_counters where name = 'chat_started' order by day desc, device;
